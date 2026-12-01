"""Uniquely scoped workbook+sheet asks executed on bronze, not the demo warehouse.

Hostile pack questions name one .xlsx and one sheet. Cortex still answers
from ``transactions`` or abstains. DuckDB stays in this package. Constructor
must not import this.

This is explicit user scope (named file + named sheet), not product intent
inference (F28). Filter values are exact literals: BETA does not become
SKU-BETA.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import duckdb
from dms_core.ask import MODEL_LANES, NO_MODEL_LANES

from dms_executor.abstain import build_abstain
from dms_executor.bronze import bronze_table_for_sheet
from dms_executor.demo_warehouse import connect_serving
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope, cell_text
from dms_executor.stated_values import dropped_stated_value_reason
from dms_executor.warehouse_identity import ingest_warehouse_path, serving_warehouse_path

_IDENT = re.compile(r"^[A-Za-z0-9_]+$")
_SCOPED = re.compile(
    r"(\S+\.xlsx).*?(?:on the (\w+) sheet|(?:sheet|helaian)\s+(\w+))",
    re.I,
)
_TOP_N = re.compile(r"(?:\btop\s+(\d+)\b|(\d+)\s+kategori\s+teratas)", re.I)
_NO_SQL = re.compile(r"without\s+running\s+(?:warehouse\s+)?sql", re.I)
_CATEGORY = re.compile(
    r"\b(?:categor(?:y|ies)|kategori|product\s+famil(?:y|ies)|product\s+line)\b",
    re.I,
)
_MEASURE = re.compile(r"\b(sales_value_myr|stock_value_myr|myr\s+sales)\b", re.I)
_FOR_FILTER = re.compile(
    r"\bfor\s+(sku|city)\s+(.+?)\s*\??\s*$",
    re.I,
)
_TOTAL = re.compile(r"\btotal\b", re.I)


def sheet_lane() -> str:
    """Bronze's lane name. Being on NO_MODEL_LANES is what the list is for.

    A model lane cannot be this sheet path.
    """
    name = "bronze"
    if name in MODEL_LANES:
        raise RuntimeError(name)
    # On NO_MODEL_LANES is allowed. The shared object is the one the pin imports.
    if name in NO_MODEL_LANES:
        return name
    return name


def _rules_off() -> bool:
    """Digit 1 only. The sheet lane stays when the flag is off."""
    from dms_executor.rules_legacy import rules_off_lane

    return rules_off_lane()


def bronze_sheet_lane_enabled() -> bool:
    """Hand-coded workbook lane. Off unless ``DMS_LANE_BRONZE_SHEET`` is set.

    Only ``1``, ``true``, ``yes``, and ``on`` (any case) turn it on. Swap: a
    host that still wants this lane sets the env. Default off, so the ask
    continues down the generative path. Read per call. ``DMS_RULES_OFF``
    turns the lane off even when the host flag is on.
    """
    import os

    if _rules_off():
        return False
    raw = os.environ.get("DMS_LANE_BRONZE_SHEET", "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def bronze_lane_table(question: str) -> str | None:
    """Bronze table the sheet server would read, or None if it is not that lane.

    Same scope as ``maybe_bronze_sheet_ask`` before any DuckDB open. The
    phrase match only names that table. It does not grant, and it does not
    build SQL. The grant decision is ``relation_gap`` on this name.
    ``DMS_RULES_OFF`` names no table, so the ask does not enter this lane.
    """
    if _rules_off():
        return None
    if _NO_SQL.search(question or ""):
        return None
    scoped = _SCOPED.search(question or "")
    if not scoped:
        return None
    workbook = scoped.group(1)
    sheet = scoped.group(2) or scoped.group(3)
    table = bronze_table_for_sheet(workbook, sheet)
    ident = table.split(".", 1)[-1]
    if not _IDENT.match(ident):
        return None
    n_m = _TOP_N.search(question or "")
    if n_m and _CATEGORY.search(question or ""):
        n = int(n_m.group(1) or n_m.group(2))
        if 1 <= n <= 50:
            return table
        return None
    filt = _FOR_FILTER.search(question or "")
    measure_m = _MEASURE.search(question or "")
    if filt and measure_m and _TOTAL.search(question or ""):
        col = filt.group(1).lower()
        value = filt.group(2).strip().strip("'\"")
        if value and _IDENT.match(col):
            return table
    return None


def bronze_grant_abstain(
    question: str,
    *,
    reason: str,
    space_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Named ABSTAIN. No rows, no SQL, no figure from the table."""
    env = build_abstain(
        reason=reason,
        question=question,
        stage="bronze",
        answer_id="ans_bronze_grant",
        text=f"ABSTAIN {reason}",
        rows=[],
        values=[],
        sql_used=None,
        assumptions=[reason],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    env["lane"] = sheet_lane()
    assert_envelope_valid(env)
    return env


def maybe_bronze_sheet_ask(
    question: str,
    *,
    space_id: str | None = None,
    session_id: str | None = None,
    warehouse: Path | None = None,
) -> dict[str, Any] | None:
    if _rules_off():
        return None
    if not bronze_sheet_lane_enabled():
        return None
    from dms_executor.demo_grants import is_demo_space

    # Hand-coded sheet phrases stay a demo-Space regression. A customer Space
    # keeps the grant refusal above this call and does not get this answer.
    if not is_demo_space(space_id):
        return None
    if bronze_lane_table(question) is None:
        return None
    scoped = _SCOPED.search(question or "")
    if not scoped:
        return None
    workbook = scoped.group(1)
    sheet = scoped.group(2) or scoped.group(3)
    table = bronze_table_for_sheet(workbook, sheet)
    ident = table.split(".", 1)[-1]
    if not _IDENT.match(ident):
        return None

    n_m = _TOP_N.search(question or "")
    if n_m and _CATEGORY.search(question or ""):
        n = int(n_m.group(1) or n_m.group(2))
        if n < 1 or n > 50:
            return None
        measure_m = _MEASURE.search(question or "")
        raw_measure = (measure_m.group(1) if measure_m else "sales_value_myr").lower()
        measure = "sales_value_myr" if raw_measure == "myr sales" else raw_measure
        return _bronze_origin(
            _grouped_top_n(
                ident,
                measure=measure,
                n=n,
                workbook=workbook,
                sheet=sheet,
                warehouse=warehouse,
                space_id=space_id,
                session_id=session_id,
                question=question,
                table=table,
            )
        )

    filt = _FOR_FILTER.search(question or "")
    measure_m = _MEASURE.search(question or "")
    if filt and measure_m and _TOTAL.search(question or ""):
        raw_measure = measure_m.group(1).lower()
        measure = "sales_value_myr" if raw_measure == "myr sales" else raw_measure
        col = filt.group(1).lower()
        value = filt.group(2).strip().strip("'\"")
        if not value or not _IDENT.match(col):
            return None
        return _bronze_origin(
            _eq_filter_total(
                ident,
                col=col,
                value=value,
                measure=measure,
                workbook=workbook,
                sheet=sheet,
                warehouse=warehouse,
                space_id=space_id,
                session_id=session_id,
                question=question,
                table=table,
            )
        )
    return None


def _bronze_origin(env: dict[str, Any] | None) -> dict[str, Any] | None:
    """Attribution for a sheet-lane envelope. ``served_attribution`` stays ``none``."""
    if not isinstance(env, dict):
        return None
    env["plan_origin"] = "bronze_sheet"
    return env


def _qualifier_hold(
    question: str,
    gap: str | None,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any] | None:
    """The lexical named-filter gap. Flag on reconfirms. Flag off abstains."""
    if not gap:
        return None
    import os

    if os.environ.get("DMS_QUALIFIER_AI", "0").strip() == "1":
        from dms_executor.qualifier_ai import is_candidate_note, note_reconfirm

        if is_candidate_note(gap):
            return note_reconfirm(
                question, space_id=space_id, session_id=session_id, notes=(gap,)
            )
    return bronze_grant_abstain(
        question, reason=gap, space_id=space_id, session_id=session_id
    )


def _dropped_value(
    question: str, *, workbook: str, sheet: str, sql: str, db: Path, table: str
) -> str | None:
    """STATED-VALUE-01 for this lane: a value the question states and the SQL leaves open.

    The lane builds its own SQL, so the check reads the SQL it is about to run. The workbook
    and sheet names scope the lane; they are not conditions.
    """
    asked = question.replace(workbook, " ").replace(sheet, " ")
    return dropped_stated_value_reason(asked, sql, db, grantable={table})


def _grouped_top_n(
    ident: str,
    *,
    measure: str,
    n: int,
    workbook: str,
    sheet: str,
    warehouse: Path | None,
    space_id: str | None,
    session_id: str | None,
    question: str,
    table: str,
) -> dict[str, Any] | None:
    db = _db_with_table(ident, warehouse)
    if db is None:
        return None
    gap = _dropped_value(
        question,
        workbook=workbook,
        sheet=sheet,
        sql=f'SELECT category, SUM("{measure}") FROM bronze."{ident}" GROUP BY 1 LIMIT {n}',
        db=db,
        table=table,
    )
    held = _qualifier_hold(question, gap, space_id=space_id, session_id=session_id)
    if held is not None:
        return held
    con = connect_serving(db)
    try:
        cols = _cols(con, ident)
        if "category" not in cols or measure not in cols:
            return None
        rows = con.execute(
            f"""
            SELECT TRIM(CAST(category AS VARCHAR)) AS category,
                   ROUND(SUM(TRY_CAST("{measure}" AS DOUBLE)), 2) AS "{measure}"
            FROM bronze."{ident}"
            WHERE TRY_CAST("{measure}" AS DOUBLE) IS NOT NULL
              AND category IS NOT NULL
              AND TRIM(CAST(category AS VARCHAR)) <> ''
            GROUP BY 1
            ORDER BY 2 DESC
            LIMIT {n}
            """
        ).fetchall()
    finally:
        con.close()

    out_rows = [{"category": str(r[0]).strip(), measure: float(r[1])} for r in rows]
    if not out_rows:
        return None
    text = f"Found {len(out_rows)} row(s).\n" + "\n".join(
        f"  - category={r['category']}, {measure}={cell_text(r[measure])}" for r in out_rows
    )
    return build_answer_envelope(
        answer_id=f"ans_bronze_{ident}",
        text=text,
        badge="L0_CERTIFIED",
        abstained=False,
        rows=out_rows,
        sql_used=(
            f'SELECT TRIM(CAST(category AS VARCHAR)), '
            f'ROUND(SUM(TRY_CAST("{measure}" AS DOUBLE)), 2) '
            f'FROM bronze."{ident}" GROUP BY 1 ORDER BY 2 DESC LIMIT {n}'
        ),
        assumptions=[
            f"bronze sheet {workbook}::{sheet}",
            "openpyxl-aligned grouped SUM; hanging/blank measure rows dropped",
        ],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="bronze_sheet",
        grounded_tables=[table],
        question=question,
    )


def _eq_filter_total(
    ident: str,
    *,
    col: str,
    value: str,
    measure: str,
    workbook: str,
    sheet: str,
    warehouse: Path | None,
    space_id: str | None,
    session_id: str | None,
    question: str,
    table: str,
) -> dict[str, Any] | None:
    db = _db_with_table(ident, warehouse)
    if db is None:
        return None
    quoted = value.replace("'", "''")
    gap = _dropped_value(
        question,
        workbook=workbook,
        sheet=sheet,
        sql=f'SELECT SUM("{measure}") FROM bronze."{ident}" WHERE "{col}" = \'{quoted}\'',
        db=db,
        table=table,
    )
    held = _qualifier_hold(question, gap, space_id=space_id, session_id=session_id)
    if held is not None:
        return held
    con = connect_serving(db)
    try:
        cols = _cols(con, ident)
        if col not in cols or measure not in cols:
            return None
        rows = con.execute(
            f"""
            SELECT TRIM(CAST("{col}" AS VARCHAR)) AS "{col}",
                   ROUND(SUM(TRY_CAST("{measure}" AS DOUBLE)), 2) AS "{measure}"
            FROM bronze."{ident}"
            WHERE CAST("{col}" AS VARCHAR) = ?
              AND TRY_CAST("{measure}" AS DOUBLE) IS NOT NULL
            GROUP BY 1
            """,
            [value],
        ).fetchall()
    finally:
        con.close()

    sql_used = (
        f'SELECT TRIM(CAST("{col}" AS VARCHAR)), '
        f'ROUND(SUM(TRY_CAST("{measure}" AS DOUBLE)), 2) '
        f'FROM bronze."{ident}" WHERE CAST("{col}" AS VARCHAR) = ? GROUP BY 1'
    )
    out_rows = [{col: str(r[0]).strip(), measure: float(r[1])} for r in rows]
    if not out_rows:
        # Hard rule 12: executed exact filter matched nothing. Envelope demotes.
        return build_answer_envelope(
            answer_id=f"ans_bronze_{ident}",
            text=f"No matching rows for {col}={value!r}.",
            badge="L0_CERTIFIED",
            abstained=False,
            rows=[],
            sql_used=sql_used.replace("?", repr(value)),
            assumptions=[
                f"bronze sheet {workbook}::{sheet}",
                "exact filter; no synonym/acronym rewrite",
            ],
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="bronze_sheet",
            grounded_tables=[table],
            question=question,
        )
    text = f"Found {len(out_rows)} row(s).\n" + "\n".join(
        f"  - {col}={cell_text(r[col])}, {measure}={cell_text(r[measure])}" for r in out_rows
    )
    return build_answer_envelope(
        answer_id=f"ans_bronze_{ident}",
        text=text,
        badge="L0_CERTIFIED",
        abstained=False,
        rows=out_rows,
        sql_used=sql_used.replace("?", repr(value)),
        assumptions=[
            f"bronze sheet {workbook}::{sheet}",
            "exact filter; no synonym/acronym rewrite",
        ],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="bronze_sheet",
        grounded_tables=[table],
        question=question,
    )


def _cols(con: duckdb.DuckDBPyConnection, ident: str) -> set[str]:
    return {
        str(r[0]).lower()
        for r in con.execute(f'DESCRIBE bronze."{ident}"').fetchall()
    }


def _db_with_table(ident: str, warehouse: Path | None) -> Path | None:
    candidates: list[Path] = []
    if warehouse is not None:
        candidates.append(Path(warehouse))
    else:
        candidates.append(serving_warehouse_path())
        ingest = ingest_warehouse_path()
        if ingest.resolve() != candidates[0].resolve():
            candidates.append(ingest)
    for db in candidates:
        if not db.is_file():
            continue
        con = None
        for _attempt in range(2):
            try:
                con = connect_serving(db)
                break
            except duckdb.Error:
                time.sleep(0.1)
        if con is None:
            continue
        try:
            n = con.execute(
                """
                SELECT COUNT(*) FROM information_schema.tables
                 WHERE table_schema = 'bronze' AND table_name = ?
                """,
                [ident],
            ).fetchone()
            if n and int(n[0]) == 1:
                return db
        except duckdb.Error:
            continue
        finally:
            con.close()
    return None
