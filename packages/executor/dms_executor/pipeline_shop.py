"""One prompt, five jobs, on rows you already ingested.

Clean, label, classify, source, and forecast. Each result says what it did.
A model label is not a certified metric, so the chat badge stays ABSTAIN and
values stay empty. Governed SQL is the insight lane and is not handled here.

ponytail: classifier is token overlap, forecast is one-step linear, source is
an exact key match. Upgrade path is a fitted model stored next to the table
once labels are a real column. Read cap is 2000 rows.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dms_executor.envelope import assert_envelope_valid, build_answer_envelope

_PART = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NUM = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)$")
_ROW_CAP = 2000
_SKIP_MEASURE = {"id", "key", "row_id", "sku", "code", "name"}
_PREFER_MEASURE = (
    "amount",
    "qty",
    "quantity",
    "value",
    "total",
    "sales",
    "revenue",
    "count",
)
_MATCH_KEYS = ("id", "sku", "key", "code", "name")


def shop_lane(question: str) -> str:
    """insight stays on governed SQL. Explicit job words pick a shop lane."""
    q = (question or "").lower()
    if re.search(r"\b(classify|classification|classifier)\b", q):
        return "classify"
    if re.search(r"\b(sourcing|source match)\b", q) or "source these" in q:
        return "source"
    if re.search(r"\bforecast\b", q):
        return "forecast"
    if re.search(r"\b(clean|dedupe|deduplicate|standardize)\b", q):
        return "clean"
    if re.search(r"\blabel\b", q):
        return "label"
    return "insight"


def clean_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    kept: list[dict[str, Any]] = []
    quarantined: list[dict[str, Any]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    for row in rows:
        out: dict[str, Any] = {}
        blank = True
        for key, val in row.items():
            if isinstance(val, str):
                val = val.strip()
                raw = val.replace(",", "")
                if key.lower() not in _SKIP_MEASURE and key.lower() not in _MATCH_KEYS:
                    if _NUM.fullmatch(raw):
                        num = float(raw)
                        val = int(num) if num.is_integer() else num
            if val not in (None, ""):
                blank = False
            out[key] = val
        if blank:
            quarantined.append({**row, "_reason": "blank"})
            continue
        ident = tuple(sorted((str(k), str(v)) for k, v in out.items()))
        if ident in seen:
            quarantined.append({**out, "_reason": "duplicate"})
            continue
        seen.add(ident)
        kept.append(out)
    return kept, quarantined


def labels_from_prompt(question: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (question or "").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            out[parts[0]] = parts[1]
    return out


def label_rows(
    rows: list[dict[str, Any]],
    labels: dict[str, str],
    *,
    key: str = "id",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    labeled: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for row in rows:
        rid = str(row.get(key, "")).strip()
        lab = labels.get(rid)
        if not lab:
            missing.append(row)
            labeled.append({**row, "label": ""})
            continue
        labeled.append({**row, "label": lab})
    return labeled, missing


def _tokens(row: dict[str, Any]) -> list[str]:
    bag: list[str] = []
    for key, val in row.items():
        if key in {"label", "source_id", "split", "_reason"}:
            continue
        bag.extend(re.findall(r"[a-z0-9]+", str(val).lower()))
    return bag


def classify_rows(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]], str]:
    train = [r for r in rows if str(r.get("label") or "").strip()]
    if not train:
        return None, [], "classify: no labeled rows to train on"
    bags: dict[str, dict[str, int]] = {}
    for row in train:
        cls = str(row["label"]).strip()
        bag = bags.setdefault(cls, {})
        for tok in _tokens(row):
            bag[tok] = bag.get(tok, 0) + 1
    predicted: list[dict[str, Any]] = []
    unsure: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("label") or "").strip():
            predicted.append({**row, "split": "train"})
            continue
        toks: dict[str, int] = {}
        for tok in _tokens(row):
            toks[tok] = toks.get(tok, 0) + 1
        scores: list[tuple[int, str]] = []
        for cls, bag in bags.items():
            score = sum(min(toks.get(tok, 0), n) for tok, n in bag.items())
            scores.append((score, cls))
        scores.sort(key=lambda item: (-item[0], item[1]))
        if not scores or scores[0][0] <= 0 or (
            len(scores) > 1 and scores[0][0] == scores[1][0]
        ):
            unsure.append(row)
            continue
        predicted.append({**row, "label": scores[0][1], "split": "predict"})
    return predicted, unsure, ""


def source_rows(
    rows: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]], str]:
    index: dict[tuple[str, str], str] = {}
    for cat in catalog:
        sid = str(cat.get("source_id") or "").strip()
        if not sid:
            continue
        for key in _MATCH_KEYS:
            val = str(cat.get(key) or "").strip().lower()
            if val:
                index.setdefault((key, val), sid)
    if not index:
        return None, [], "source: catalog has no source_id keys"
    matched: list[dict[str, Any]] = []
    unsure: list[dict[str, Any]] = []
    for row in rows:
        found = ""
        for key in _MATCH_KEYS:
            val = str(row.get(key) or "").strip().lower()
            if val and (key, val) in index:
                found = index[(key, val)]
                break
        if found:
            matched.append({**row, "source_id": found})
        else:
            unsure.append(row)
    return matched, unsure, ""


def _as_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        raw = val.strip().replace(",", "")
        if _NUM.fullmatch(raw):
            return float(raw)
    return None


def _measure_column(question: str, rows: list[dict[str, Any]]) -> str | None:
    if not rows:
        return None
    columns = [c for c in rows[0].keys() if c not in {"label", "source_id", "split", "_reason"}]
    named = (question or "").lower()
    for col in columns:
        if col.lower() in named and col.lower() not in _SKIP_MEASURE:
            return col
    for col in _PREFER_MEASURE:
        if col in columns:
            return col
    for col in columns:
        if col.lower() in _SKIP_MEASURE:
            continue
        if all(_as_float(r.get(col)) is not None for r in rows):
            return col
    return None


def forecast_series(
    rows: list[dict[str, Any]],
    question: str = "",
) -> tuple[dict[str, Any] | None, str]:
    col = _measure_column(question, rows)
    if not col:
        return None, "forecast: name a numeric measure column"
    series = [_as_float(r.get(col)) for r in rows]
    if any(v is None for v in series) or len(series) < 3:
        return None, "forecast: need at least 3 numeric points"
    vals = [float(v) for v in series if v is not None]
    n = len(vals)
    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(vals) / n
    var = sum((x - mean_x) ** 2 for x in xs)
    if var == 0:
        return None, "forecast: series has no slope domain"
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, vals)) / var
    intercept = mean_y - slope * mean_x
    nxt = intercept + slope * n
    return {
        "column": col,
        "method": "linear",
        "history": vals,
        "forecast": round(nxt, 4),
        "split": "forecast",
    }, ""


def _quote_table(name: str) -> str | None:
    parts = [p for p in (name or "").split(".") if p]
    if not parts or any(_PART.match(p) is None for p in parts):
        return None
    return ".".join(f'"{p}"' for p in parts)


def read_table_rows(warehouse: Path | str, table: str, *, limit: int = _ROW_CAP) -> list[dict[str, Any]] | None:
    """Read up to `limit` rows. None when the file or the name cannot be read."""
    quoted = _quote_table(table)
    path = Path(warehouse)
    if quoted is None or not path.is_file():
        return None
    import duckdb

    cap = max(1, min(int(limit), _ROW_CAP))
    con = duckdb.connect(str(path), read_only=True)
    try:
        cur = con.execute(f"SELECT * FROM {quoted} LIMIT {cap}")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception:
        return None
    finally:
        con.close()


def _lines(rows: list[dict[str, Any]], keys: tuple[str, ...], cap: int = 12) -> str:
    shown = []
    for row in rows[:cap]:
        bits = [f"{k}={row.get(k)}" for k in keys if k in row]
        if bits:
            shown.append(", ".join(bits))
    return "; ".join(shown)


def _envelope(
    question: str,
    text: str,
    assumptions: list[str],
    *,
    rows: list[dict[str, Any]] | None,
    space_id: str | None,
    session_id: str | None,
    lane: str,
) -> dict[str, Any]:
    env = build_answer_envelope(
        answer_id=f"ans_shop_{lane}",
        text=text,
        badge="ABSTAIN",
        abstained=True,
        rows=list(rows or []),
        sql_used=None,
        assumptions=[f"shop:{lane}", *assumptions, "not a governed metric"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="generated",
        question=question,
    )
    assert_envelope_valid(env)
    return env


def maybe_shop_envelope(
    question: str,
    *,
    rows: list[dict[str, Any]] | None = None,
    catalog: list[dict[str, Any]] | None = None,
    table_selected: bool = False,
    space_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """None when the question is an insight ask. Otherwise a shop envelope."""
    lane = shop_lane(question)
    if lane == "insight":
        return None
    if not table_selected or rows is None:
        return _envelope(
            question,
            "Select one granted table for that job.",
            ["no table"],
            rows=[],
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )
    if rows == []:
        return _envelope(
            question,
            "That table has no rows for this job.",
            ["empty table"],
            rows=[],
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )

    if lane == "clean":
        kept, bad = clean_rows(rows)
        text = "Cleaned rows. " + _lines(kept, tuple(kept[0].keys()) if kept else ())
        if bad:
            text += ". Quarantine holds blanks and duplicates."
        return _envelope(
            question,
            text or "Cleaned rows.",
            [f"kept {len(kept)}", f"quarantine {len(bad)}"],
            rows=kept,
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )

    if lane == "label":
        mapped = labels_from_prompt(question)
        if not mapped:
            return _envelope(
                question,
                "Add one label line per id under the question.",
                ["no label map"],
                rows=[],
                space_id=space_id,
                session_id=session_id,
                lane=lane,
            )
        labeled, missing = label_rows(rows, mapped)
        text = "Labels applied. " + _lines(labeled, ("id", "label"))
        return _envelope(
            question,
            text,
            [f"unlabeled {len(missing)}"],
            rows=labeled,
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )

    if lane == "classify":
        predicted, unsure, why = classify_rows(rows)
        if predicted is None:
            return _envelope(
                question,
                "No labeled rows to train a classifier.",
                [why],
                rows=[],
                space_id=space_id,
                session_id=session_id,
                lane=lane,
            )
        text = "Classifier (token overlap). " + _lines(predicted, ("id", "label", "split"))
        if unsure:
            text += ". Some rows were left unlabeled because the classes tied or missed."
        return _envelope(
            question,
            text,
            ["method token-overlap", f"unlabeled {len(unsure)}"],
            rows=predicted,
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )

    if lane == "source":
        matched, unsure, why = source_rows(rows, list(catalog or []))
        if matched is None:
            return _envelope(
                question,
                "Provide a catalog table with source_id and a shared key.",
                [why or "no catalog"],
                rows=[],
                space_id=space_id,
                session_id=session_id,
                lane=lane,
            )
        text = "Sourced by exact key. " + _lines(matched, ("id", "sku", "source_id"))
        if unsure:
            text += ". Unmatched rows were not assigned a source."
        return _envelope(
            question,
            text,
            ["method exact-key", f"unsourced {len(unsure)}"],
            rows=matched,
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )

    fitted, why = forecast_series(rows, question)
    if fitted is None:
        return _envelope(
            question,
            "Need at least 3 points on a named measure to forecast.",
            [why],
            rows=[],
            space_id=space_id,
            session_id=session_id,
            lane=lane,
        )
    nxt = fitted["forecast"]
    text = (
        f"Next point on {fitted['column']} by a linear fit is {nxt}. "
        "History was not reused as the forecast."
    )
    return _envelope(
        question,
        text,
        ["method linear", f"column {fitted['column']}"],
        rows=[{"column": fitted["column"], "forecast": nxt, "split": "forecast"}],
        space_id=space_id,
        session_id=session_id,
        lane=lane,
    )
