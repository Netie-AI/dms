"""Insight evidence pack: the hand-off from DMS answers to the generators.

One JSON document per Space and question list. For each question it carries
the SQL that ran, the full result rows read back from the result store (no
row cap), a display preview marked as a preview, the figures the answer
states with their unit and the cell that backs each one, and a verification
block: exact row count, checksums and a verdict. Saved modelling-studio runs
can be attached as prediction outputs.

The deck-engine and app-engine lanes read ``docs/INSIGHT_EVIDENCE_PACK.md``,
never this module. ``PACK_SCHEMA`` is the contract; ``schema_errors`` checks a
pack against it before anything returns one.

Generic by construction: nothing here reads a column name, table name or
question wording to decide anything. Units come only from what the answer
envelope states. Masking is ``dms_core.pii.mask_payload`` (the same rules the
ask envelope uses), plus every column the served envelope already masked.
Every string passes ``redact_secrets``.

Swap: the result store is a local directory today (``result_store``); a pack
reads it only through ``result_store.get`` and the Parquet file it names.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from cortex_client.insights import redact_secrets
from dms_core.ids import mint_id
from dms_core.pii import Masker, fail_closed_mask_payload, is_mask_token, mask_unknown_keys

from dms_executor import result_store

SCHEMA_NAME = "dms.insight_evidence_pack"
SCHEMA_VERSION = "1.0.0"
#: Rows shown in ``display_preview``. Display only; ``full`` keeps every row.
PREVIEW_ROWS = result_store.PREVIEW_ROWS

VERDICT_VERIFIED = "verified"
VERDICT_UNVERIFIED = "unverified"
VERDICT_ABSTAINED = "abstained"
VERDICT_ERROR = "error"

_RESULT_ID = re.compile(r"^res[A-Za-z]+$")
_ML_FIELDS = (
    "task",
    "proven_solution",
    "winner",
    "baseline",
    "result_metric",
    "baseline_metric",
    "row_count",
    "forward",
    "backtest",
    "insights",
    "reason",
)


@dataclass(frozen=True)
class AskedQuestion:
    """One question and what the ask path returned for it.

    ``envelope`` is the served DMS envelope, or None when the ask failed;
    ``error_code`` then names the failure (a stable code, never exception text).
    """

    question: str
    envelope: Mapping[str, Any] | None
    error_code: str | None = None


# --------------------------------------------------------------------------
# checksums
# --------------------------------------------------------------------------


def rows_sha256(columns: Sequence[str], rows: Sequence[Mapping[str, Any]]) -> str:
    """Canonical sha256 of a result set: the same bytes as ``result_store``.

    ``sha256( json(columns) + for each row: "\\n" + json([cell, ...]) )`` with
    compact separators, UTF-8, ``ensure_ascii=False``; a non-JSON cell is its
    ``str``. Row order is the result order. A consumer recomputes this from
    ``result.columns`` and ``result.full.rows``.
    """
    return result_store.canonical_sha256(list(columns), list(rows))


def content_sha256(pack: Mapping[str, Any]) -> str:
    """sha256 of the pack's evidence, independent of when or as what id it was built.

    Covers ``schema_version``, ``space``, ``questions``, ``answers`` and
    ``predictions`` as canonical JSON (sorted keys, compact separators).
    ``pack_id``, ``generated_at`` and ``content_sha256`` itself are excluded.
    """
    body = {
        "schema_version": pack.get("schema_version"),
        "space": pack.get("space"),
        "questions": pack.get("questions"),
        "answers": pack.get("answers"),
        "predictions": pack.get("predictions"),
    }
    blob = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------


def _clean(text: Any) -> str:
    return redact_secrets(str(text or ""))


def _json_cell(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _num(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, Decimal)):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value)) if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text or len(text) > 40:
            return None
        try:
            got = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
        return got if got.is_finite() else None
    return None


def _norm_sql(sql: str | None) -> str:
    return " ".join(str(sql or "").split()).rstrip(";").strip().casefold()


def _env_rows(env: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = env.get("rows")
    return [dict(r) for r in raw if isinstance(r, Mapping)] if isinstance(raw, list) else []


def _result_ref(env: Mapping[str, Any]) -> str | None:
    ref = env.get("result")
    rid = ref.get("id") if isinstance(ref, Mapping) else None
    return rid if isinstance(rid, str) and _RESULT_ID.match(rid) else None


def _file_sha256(path: Any) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_full(stored: result_store.StoredResult) -> list[dict[str, Any]]:
    """Every stored row, in result order. No LIMIT below the stored count."""
    if stored.row_count <= 0:
        return []
    return result_store._read_slice(stored.parquet_path, stored.columns, 0, stored.row_count)


# --------------------------------------------------------------------------
# masking
# --------------------------------------------------------------------------


def _mask(
    *,
    columns: list[str],
    rows: list[dict[str, Any]],
    text: str,
    values: list[dict[str, Any]],
    sql: str,
    forced: set[str],
) -> tuple[list[dict[str, Any]], str, list[dict[str, Any]], str, list[str]]:
    """PII masking per ``dms_core.pii`` plus columns the served envelope masked.

    Returns ``(rows, text, values, sql, masked_columns)``. Fails closed through
    ``fail_closed_mask_payload``.
    """
    got = fail_closed_mask_payload(text=text, rows=rows, values=values, sql_used=sql)
    out_rows = [dict(r) for r in (got.get("rows") or [])]
    if forced:
        masker = Masker()
        for row in out_rows:
            for col in forced:
                cell = row.get(col)
                if cell is not None and not is_mask_token(cell):
                    row[col] = masker.token("unknown", cell)
    masked_cols = sorted(
        {col for row in out_rows for col in columns if is_mask_token(row.get(col))}
        | {c for c in forced if c in columns}
    )
    return (
        out_rows,
        str(got.get("text") or ""),
        [dict(v) for v in (got.get("values") or []) if isinstance(v, Mapping)],
        str(got.get("sql_used") or ""),
        masked_cols,
    )


# --------------------------------------------------------------------------
# figures
# --------------------------------------------------------------------------


def _decimals(value: Decimal) -> int:
    exp = value.as_tuple().exponent
    return -exp if isinstance(exp, int) and exp < 0 else 0


def _trace(
    value: Decimal,
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    row_count: int | None,
) -> tuple[str | None, int | None, str | None]:
    """(column, row_index, match) of the first cell that backs ``value``."""
    places = _decimals(value)
    rounded: tuple[str, int] | None = None
    for i, row in enumerate(rows):
        for col in columns:
            cell = _num(row.get(col))
            if cell is None:
                continue
            if cell == value:
                return col, i, "exact"
            if rounded is None and places > 0:
                try:
                    if cell.quantize(Decimal(1).scaleb(-places)) == value:
                        rounded = (col, i)
                except InvalidOperation:
                    continue
    if rounded is not None:
        return rounded[0], rounded[1], "rounded"
    if row_count is not None and value == Decimal(row_count):
        return None, None, "row_count"
    return None, None, None


def _figures(
    values: list[dict[str, Any]],
    columns: list[str],
    dtypes: list[str],
    rows: list[dict[str, Any]],
    row_count: int | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    types = dict(zip(columns, dtypes, strict=False))
    for i, raw in enumerate(values):
        number = _num(raw.get("value"))
        label = _clean(raw.get("label") or "")
        stated_unit = raw.get("unit")
        unit = _clean(stated_unit) if isinstance(stated_unit, str) and stated_unit.strip() else None
        column: str | None = None
        index: int | None = None
        match: str | None = None
        if number is not None and raw.get("label") == "row_count":
            # The envelope's own row-count figure (``v_count``) is backed by the
            # count, not by whichever cell happens to hold the same number.
            if row_count is not None and number == Decimal(row_count):
                match = "row_count"
        elif number is not None:
            column, index, match = _trace(number, columns, rows, row_count)
        unit_source = "envelope" if unit else None
        if unit is None and match == "row_count":
            unit, unit_source = "rows", "row_count"
        out.append(
            {
                "id": _clean(raw.get("id") or f"v{i}"),
                "label": label,
                "value": _json_cell(raw.get("value")),
                "unit": unit,
                "unit_source": unit_source,
                "column": column,
                "dtype": types.get(column) if column else None,
                "row_index": index,
                "match": match,
                "traced": match is not None,
            }
        )
    return out


# --------------------------------------------------------------------------
# one answer
# --------------------------------------------------------------------------


def _error_item(index: int, question: str, code: str) -> dict[str, Any]:
    return {
        "index": index,
        "question": _clean(question),
        "status": "error",
        "error_code": _clean(code)[:120] or "ask_failed",
        "answer_id": None,
        "audit_id": None,
        "badge": None,
        "answer_text": "",
        "sql": None,
        "served_sql": None,
        "result": None,
        "figures": [],
        "verification": {
            "row_count": None,
            "row_count_verified": False,
            "stored_sha256": None,
            "file_sha256": None,
            "file_sha256_verified": False,
            "pack_rows_sha256": None,
            "full_result_inline": False,
            "figures_total": 0,
            "figures_traced": 0,
            "judge": {
                "verdict": VERDICT_ERROR,
                "reasons": [_clean(code)[:120] or "ask_failed"],
                "badge": None,
                "abstained": None,
                "abstain_reason": None,
            },
        },
    }


def answer_item(
    index: int,
    asked: AskedQuestion,
    *,
    inline_full_rows: bool = True,
) -> dict[str, Any]:
    """The evidence for one question. Pure apart from reading the result store."""
    env = asked.envelope
    if env is None:
        return _error_item(index, asked.question, asked.error_code or "ask_failed")

    abstained = env.get("abstained") is True
    badge = env.get("badge") if isinstance(env.get("badge"), str) else None
    served_sql = env.get("sql_used") if isinstance(env.get("sql_used"), str) else None
    env_rows = _env_rows(env)
    reasons: list[str] = []

    stored: result_store.StoredResult | None = None
    rid = _result_ref(env)
    if rid is not None:
        try:
            stored = result_store.get(rid)
        except (result_store.ResultNotFound, OSError, ValueError):
            stored = None
            reasons.append("stored_result_missing")

    file_ok = False
    count_ok = False
    if stored is not None:
        full_raw = _read_full(stored)
        columns = list(stored.columns)
        dtypes = list(stored.dtypes) + [""] * (len(columns) - len(stored.dtypes))
        try:
            file_ok = (
                bool(stored.file_sha256) and _file_sha256(stored.parquet_path) == stored.file_sha256
            )
        except OSError:
            file_ok = False
        count_ok = len(full_raw) == stored.row_count
        source = "result_store"
        complete = count_ok
        executed_sql = stored.sql or None
        if not file_ok:
            reasons.append("file_checksum_mismatch")
        if not count_ok:
            reasons.append("row_count_mismatch")
        if len(env_rows) > stored.row_count:
            reasons.append("served_rows_exceed_stored")
        if served_sql and executed_sql and _norm_sql(served_sql) != _norm_sql(executed_sql):
            reasons.append("sql_differs_from_served")
    else:
        full_raw = env_rows
        columns = list(env_rows[0].keys()) if env_rows else []
        dtypes = [""] * len(columns)
        source = "envelope" if env_rows else "none"
        # Envelope rows are what was served; nothing proves they are every row.
        complete = False
        executed_sql = None
        if not abstained and "stored_result_missing" not in reasons:
            reasons.append("no_stored_result")

    # Columns the served envelope already masked stay masked here.
    forced = {str(k) for row in env_rows for k, v in row.items() if is_mask_token(v)}
    raw_values = env.get("values")
    values = (
        [dict(v) for v in (raw_values or []) if isinstance(v, Mapping)]
        if isinstance(raw_values, list)
        else []
    )
    rows_json = [{c: _json_cell(r.get(c)) for c in columns} for r in full_raw]
    # By reference, only the preview leaves DMS, so only the preview is masked.
    shown = rows_json if inline_full_rows else rows_json[:PREVIEW_ROWS]
    masked_rows, text, masked_values, sql_masked, masked_cols = _mask(
        columns=columns,
        rows=shown,
        text=str(env.get("text") or ""),
        values=values,
        sql=executed_sql or served_sql or "",
        forced=forced,
    )
    row_count = stored.row_count if stored is not None else (len(env_rows) if env_rows else 0)
    figures = _figures([] if abstained else masked_values, columns, dtypes, rows_json, row_count)
    untraced = [f["id"] for f in figures if not f["traced"]]
    if untraced:
        reasons.append("figure_not_traced:" + ",".join(untraced[:8]))
    if env.get("ask_mode") == "demo" or env.get("demo_fallback_banner"):
        reasons.append("demo_fallback")

    if abstained:
        verdict = VERDICT_ABSTAINED
        status = "abstained"
    else:
        status = "answered"
        verdict = VERDICT_VERIFIED if not reasons and complete else VERDICT_UNVERIFIED

    pack_sha = rows_sha256(columns, masked_rows) if inline_full_rows else None
    full_block: dict[str, Any] = {
        "complete": complete,
        "source": source,
        "inline": bool(inline_full_rows),
        "rows": masked_rows if inline_full_rows else None,
        "download": (
            f"/v1/results/{stored.result_id}/download?format=parquet"
            if stored is not None
            else None
        ),
    }
    preview = masked_rows[:PREVIEW_ROWS]
    abstain_reason = env.get("abstain_reason")
    return {
        "index": index,
        "question": _clean(asked.question),
        "status": status,
        "error_code": None,
        "answer_id": _clean(env.get("answer_id")) or None,
        "audit_id": _clean(env.get("audit_id")) or None,
        "badge": _clean(badge) if badge else None,
        "answer_text": _clean(text),
        "sql": _clean(sql_masked) or None,
        "served_sql": _clean(served_sql) if served_sql else None,
        "result": {
            "result_id": stored.result_id if stored is not None else None,
            "columns": [_clean(c) for c in columns],
            "dtypes": [_clean(t) for t in dtypes],
            "row_count": row_count,
            "masked_columns": [_clean(c) for c in masked_cols],
            "full": full_block,
            "display_preview": {
                "is_preview": True,
                "rows": preview,
                "rows_shown": len(preview),
                "of_row_count": row_count,
            },
        },
        "figures": figures,
        "verification": {
            "row_count": row_count,
            "row_count_verified": count_ok,
            "stored_sha256": stored.sha256 if stored is not None else None,
            "file_sha256": stored.file_sha256 if stored is not None else None,
            "file_sha256_verified": file_ok,
            "pack_rows_sha256": pack_sha,
            "full_result_inline": bool(inline_full_rows) and complete,
            "figures_total": len(figures),
            "figures_traced": len(figures) - len(untraced),
            "judge": {
                "verdict": verdict,
                "reasons": [_clean(r) for r in reasons],
                "badge": _clean(badge) if badge else None,
                "abstained": abstained,
                "abstain_reason": _clean(abstain_reason) if abstain_reason else None,
            },
        },
    }


# --------------------------------------------------------------------------
# predictions
# --------------------------------------------------------------------------


def prediction_item(doc: Mapping[str, Any]) -> dict[str, Any]:
    """A saved modelling-studio run as a prediction output. Metrics, no rows."""
    raw_card = doc.get("card")
    card: Mapping[str, Any] = raw_card if isinstance(raw_card, Mapping) else {}
    models = [
        {"name": _json_cell(m.get("name")), "held_out": _json_cell(m.get("held_out"))}
        for m in (card.get("models") or [])
        if isinstance(m, Mapping)
    ]
    raw_audit = card.get("audit")
    audit: Mapping[str, Any] = raw_audit if isinstance(raw_audit, Mapping) else {}
    body: dict[str, Any] = {
        "run_id": _clean(doc.get("run_id")),
        "status": _clean(doc.get("status")),
        "question": _clean(doc.get("question")),
        "models": models,
        "sql_sha256": _clean(audit.get("sql_sha256")) or None,
    }
    for key in _ML_FIELDS:
        body[key] = card.get(key)
    masked = mask_unknown_keys(json.loads(json.dumps(body, default=str)))
    return json.loads(redact_secrets(json.dumps(masked, ensure_ascii=False)))


# --------------------------------------------------------------------------
# the pack
# --------------------------------------------------------------------------


def build_pack(
    *,
    space_id: str,
    asked: Sequence[AskedQuestion],
    space_name: str | None = None,
    ml_runs: Sequence[Mapping[str, Any]] = (),
    inline_full_rows: bool = True,
    now: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Assemble and self-check the pack. Raises ``ValueError`` if it breaks ``PACK_SCHEMA``."""
    answers = [answer_item(i, a, inline_full_rows=inline_full_rows) for i, a in enumerate(asked)]
    predictions = [prediction_item(d) for d in ml_runs]
    verdicts = [a["verification"]["judge"]["verdict"] for a in answers]
    pack: dict[str, Any] = {
        "schema": SCHEMA_NAME,
        "schema_version": SCHEMA_VERSION,
        "pack_id": mint_id("iep"),
        "generated_at": (now or (lambda: datetime.now(UTC)))().isoformat(),
        "space": {"id": _clean(space_id), "name": _clean(space_name) or None},
        "questions": [_clean(a.question) for a in asked],
        "answers": answers,
        "predictions": predictions,
        "summary": {
            "questions": len(answers),
            "verified": verdicts.count(VERDICT_VERIFIED),
            "unverified": verdicts.count(VERDICT_UNVERIFIED),
            "abstained": verdicts.count(VERDICT_ABSTAINED),
            "errors": verdicts.count(VERDICT_ERROR),
            "predictions": len(predictions),
        },
    }
    pack["content_sha256"] = content_sha256(pack)
    errors = schema_errors(pack)
    if errors:
        raise ValueError("insight_evidence_schema:" + "; ".join(errors[:5]))
    return pack


# --------------------------------------------------------------------------
# schema (JSON Schema 2020-12; docs/INSIGHT_EVIDENCE_PACK.md is generated from this)
# --------------------------------------------------------------------------

_STR = {"type": "string"}
_NSTR = {"type": ["string", "null"]}
_NINT = {"type": ["integer", "null"], "minimum": 0}
_HEX = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
_NHEX = {"type": ["string", "null"], "pattern": "^[0-9a-f]{64}$"}
_ROW = {"type": "object"}

_JUDGE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "reasons", "badge", "abstained", "abstain_reason"],
    "properties": {
        "verdict": {
            "enum": [VERDICT_VERIFIED, VERDICT_UNVERIFIED, VERDICT_ABSTAINED, VERDICT_ERROR]
        },
        "reasons": {"type": "array", "items": _STR},
        "badge": _NSTR,
        "abstained": {"type": ["boolean", "null"]},
        "abstain_reason": _NSTR,
    },
}

_VERIFICATION = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "row_count",
        "row_count_verified",
        "stored_sha256",
        "file_sha256",
        "file_sha256_verified",
        "pack_rows_sha256",
        "full_result_inline",
        "figures_total",
        "figures_traced",
        "judge",
    ],
    "properties": {
        "row_count": _NINT,
        "row_count_verified": {"type": "boolean"},
        "stored_sha256": _NHEX,
        "file_sha256": _NHEX,
        "file_sha256_verified": {"type": "boolean"},
        "pack_rows_sha256": _NHEX,
        "full_result_inline": {"type": "boolean"},
        "figures_total": {"type": "integer", "minimum": 0},
        "figures_traced": {"type": "integer", "minimum": 0},
        "judge": _JUDGE,
    },
}

_FIGURE = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "id",
        "label",
        "value",
        "unit",
        "unit_source",
        "column",
        "dtype",
        "row_index",
        "match",
        "traced",
    ],
    "properties": {
        "id": _STR,
        "label": _STR,
        "value": {"type": ["number", "string", "null"]},
        "unit": _NSTR,
        "unit_source": {"enum": ["envelope", "row_count", None]},
        "column": _NSTR,
        "dtype": _NSTR,
        "row_index": _NINT,
        "match": {"enum": ["exact", "rounded", "row_count", None]},
        "traced": {"type": "boolean"},
    },
}

_RESULT = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": [
        "result_id",
        "columns",
        "dtypes",
        "row_count",
        "masked_columns",
        "full",
        "display_preview",
    ],
    "properties": {
        "result_id": _NSTR,
        "columns": {"type": "array", "items": _STR},
        "dtypes": {"type": "array", "items": _STR},
        "row_count": {"type": "integer", "minimum": 0},
        "masked_columns": {"type": "array", "items": _STR},
        "full": {
            "type": "object",
            "additionalProperties": False,
            "required": ["complete", "source", "inline", "rows", "download"],
            "properties": {
                "complete": {"type": "boolean"},
                "source": {"enum": ["result_store", "envelope", "none"]},
                "inline": {"type": "boolean"},
                "rows": {"type": ["array", "null"], "items": _ROW},
                "download": _NSTR,
            },
        },
        "display_preview": {
            "type": "object",
            "additionalProperties": False,
            "required": ["is_preview", "rows", "rows_shown", "of_row_count"],
            "properties": {
                "is_preview": {"const": True},
                "rows": {"type": "array", "items": _ROW},
                "rows_shown": {"type": "integer", "minimum": 0},
                "of_row_count": {"type": "integer", "minimum": 0},
            },
        },
    },
}

_ANSWER = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "index",
        "question",
        "status",
        "error_code",
        "answer_id",
        "audit_id",
        "badge",
        "answer_text",
        "sql",
        "served_sql",
        "result",
        "figures",
        "verification",
    ],
    "properties": {
        "index": {"type": "integer", "minimum": 0},
        "question": _STR,
        "status": {"enum": ["answered", "abstained", "error"]},
        "error_code": _NSTR,
        "answer_id": _NSTR,
        "audit_id": _NSTR,
        "badge": _NSTR,
        "answer_text": _STR,
        "sql": _NSTR,
        "served_sql": _NSTR,
        "result": _RESULT,
        "figures": {"type": "array", "items": _FIGURE},
        "verification": _VERIFICATION,
    },
}

_PREDICTION = {
    "type": "object",
    "required": ["run_id", "status", "question", "models", "sql_sha256", *_ML_FIELDS],
    "properties": {
        "run_id": _STR,
        "status": _STR,
        "question": _STR,
        "models": {"type": "array", "items": {"type": "object"}},
        "sql_sha256": _NSTR,
        "task": _NSTR,
        "proven_solution": {"type": ["boolean", "null"]},
        "winner": _NSTR,
        "baseline": _NSTR,
        "result_metric": {"type": ["object", "null"]},
        "baseline_metric": {"type": ["object", "null"]},
        "row_count": _NINT,
        "forward": {"type": ["object", "null"]},
        "backtest": {"type": ["object", "null"]},
        "insights": {"type": ["object", "array", "string", "null"]},
        "reason": _NSTR,
    },
}

PACK_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://netie.ai/schemas/dms/insight_evidence_pack/1.0.0",
    "title": "DMS insight evidence pack",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "schema",
        "schema_version",
        "pack_id",
        "generated_at",
        "space",
        "questions",
        "answers",
        "predictions",
        "summary",
        "content_sha256",
    ],
    "properties": {
        "schema": {"const": SCHEMA_NAME},
        "schema_version": {"const": SCHEMA_VERSION},
        "pack_id": _STR,
        "generated_at": _STR,
        "space": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "name"],
            "properties": {"id": _STR, "name": _NSTR},
        },
        "questions": {"type": "array", "items": _STR},
        "answers": {"type": "array", "items": _ANSWER},
        "predictions": {"type": "array", "items": _PREDICTION},
        "summary": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "questions",
                "verified",
                "unverified",
                "abstained",
                "errors",
                "predictions",
            ],
            "properties": {
                k: {"type": "integer", "minimum": 0}
                for k in (
                    "questions",
                    "verified",
                    "unverified",
                    "abstained",
                    "errors",
                    "predictions",
                )
            },
        },
        "content_sha256": _HEX,
    },
}


_TYPES: dict[str, Callable[[Any], bool]] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "boolean": lambda v: isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "null": lambda v: v is None,
}


def schema_errors(
    value: Any, schema: Mapping[str, Any] | None = None, path: str = "$"
) -> list[str]:
    """The JSON Schema keywords ``PACK_SCHEMA`` uses, checked without a new dependency.

    Covers type, const, enum, required, properties, additionalProperties false,
    items, minimum and pattern. An empty list means the pack conforms.
    """
    sch = PACK_SCHEMA if schema is None else schema
    errs: list[str] = []
    kinds = sch.get("type")
    if kinds is not None:
        names = [kinds] if isinstance(kinds, str) else list(kinds)
        if not any(_TYPES[n](value) for n in names):
            return [f"{path}: type"]
    if "const" in sch and value != sch["const"]:
        errs.append(f"{path}: const")
    if "enum" in sch and value not in sch["enum"]:
        errs.append(f"{path}: enum")
    if "minimum" in sch and _TYPES["number"](value) and value < sch["minimum"]:
        errs.append(f"{path}: minimum")
    if "pattern" in sch and isinstance(value, str) and not re.search(sch["pattern"], value):
        errs.append(f"{path}: pattern")
    if isinstance(value, dict):
        props = sch.get("properties") or {}
        for key in sch.get("required") or ():
            if key not in value:
                errs.append(f"{path}.{key}: required")
        for key, item in value.items():
            if key in props:
                errs.extend(schema_errors(item, props[key], f"{path}.{key}"))
            elif sch.get("additionalProperties") is False:
                errs.append(f"{path}.{key}: additional")
    if isinstance(value, list) and isinstance(sch.get("items"), Mapping):
        for i, item in enumerate(value):
            errs.extend(schema_errors(item, sch["items"], f"{path}[{i}]"))
    return errs


__all__ = [
    "PACK_SCHEMA",
    "SCHEMA_NAME",
    "SCHEMA_VERSION",
    "AskedQuestion",
    "answer_item",
    "build_pack",
    "content_sha256",
    "prediction_item",
    "rows_sha256",
    "schema_errors",
]
