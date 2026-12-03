"""L2 demo ask router — computes from demo warehouse. Never claims certified.

Intents: total revenue, scale/divide, top SKUs, capacity. Unknown → ABSTAIN.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from dms_executor.abstain import build_abstain
from dms_executor.demo_grants import is_demo_space
from dms_executor.demo_warehouse import (
    DEMO_TABLES,
    DEMO_WAREHOUSE_ORIGIN,
    execute_sql,
    stamp_engine_clock,
    total_outbound_revenue,
)
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope

SUGGESTIONS = [
    "What was total revenue?",
    "Divide the revenue by 5",
    "Top 5 selling SKUs by revenue",
    "Show warehouse capacity utilisation",
    "Which SKUs are below reorder level?",
    "List active alerts across the warehouse network",
]

_SOURCES = [
    {
        "ref_id": "ref_txn",
        "container": "transactions",
        "kind": "sql",
        "row_count": 10,
        "contribution": 1.0,
        "origin_uri": f"{DEMO_WAREHOUSE_ORIGIN}transactions",
    },
    {
        "ref_id": "ref_loc",
        "container": "locations",
        "kind": "sql",
        "row_count": 3,
        "contribution": 0.0,
        "origin_uri": f"{DEMO_WAREHOUSE_ORIGIN}locations",
    },
]


def _as_of() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pack(**kwargs: Any) -> dict[str, Any]:
    """Demo envelopes — only via build_answer_envelope (Phase 0 single constructor)."""
    kwargs.setdefault("ask_mode", "demo")
    kwargs.setdefault("as_of", _as_of())
    kwargs.setdefault("suggestions", SUGGESTIONS)
    env = build_answer_envelope(**kwargs)
    stamp_engine_clock(env)
    assert_envelope_valid(env)
    return env


def _money(n: float) -> str:
    return f"RM {n:,.2f}"


# Predictive intent — the demo warehouse has history only and no forecast model.
# Deliberately excludes a bare "next" so rank phrasings ("the next 5 SKUs") stay
# answerable; only future *periods* count.
_PREDICTIVE = re.compile(
    r"\b(?:"
    r"will|won'?t|"  # "what will revenue be", "will we run out"
    r"forecast(?:s|ed|ing)?|"
    r"predict(?:s|ed|ing|ion|ions|ive)?|"
    r"project(?:s|ed|ing|ion|ions)?|"
    r"extrapolat\w*|"
    r"estimat\w*|"
    r"expect(?:s|ed|ing|ation|ations)?|"
    r"anticipat\w*|"
    r"outlook|likely|"
    r"future|"
    r"forward\s+look\w*"
    r")\b"
    r"|\bwhat\s+if\b"
    r"|\bhypothetical\w*\b"
    r"|\bgoing\s+to\s+be\b"
    r"|\bnext\s+(?:fiscal\s+|financial\s+)?(?:quarter|qtr|month|year|week|fy|q[1-4])\b"
    r"|\b(?:coming|upcoming|following)\s+(?:quarter|qtr|month|year|week)\b"
    r"|\byear[\s-]end\s+(?:number|numbers|revenue|sales|figure|figures)\b",
    re.I,
)


def _rules_off() -> bool:
    """Digit 1 only. Unset, ``0``, and ``true`` leave the regex router in place."""
    return __import__("dms_executor.rules_legacy", fromlist=["rules_off_lane"]).rules_off_lane()


RULES_OFF_CODE = "rules_off"


def is_rules_off_envelope(env: dict[str, Any] | None) -> bool:
    """True when this envelope is the router hold, not a served answer."""
    if not isinstance(env, dict):
        return False
    if env.get("reason_code") == RULES_OFF_CODE:
        return True
    block = env.get("reconfirm")
    return isinstance(block, dict) and block.get("reason_code") == RULES_OFF_CODE


def rules_off_envelope(question: str, *, space_id: str | None) -> dict[str, Any]:
    """The question-word router did not decide. Ask back. Do not serve a number.

    A caller that still has a model client takes the AI path instead of
    serving this card.
    """
    text = (
        "I am not answering that from the question-word router. "
        "Ask again so the model can write the query."
    )
    env = build_abstain(
        reason=RULES_OFF_CODE,
        question=question,
        stage="demo",
        abstain_reason=RULES_OFF_CODE,
        answer_id="ans_rules_off",
        text=text,
        values=[],
        assumptions=["rules_off: the question-word router did not decide"],
        space_id=space_id,
        contributing_sources=[],
        rows=[],
        ask_mode="live",
        as_of=_as_of(),
        route="abstain",
    )
    env["reason_code"] = RULES_OFF_CODE
    env["reconfirm"] = {
        "reason_code": RULES_OFF_CODE,
        "why": RULES_OFF_CODE,
        "suggested_question": question,
        "closest_question": question,
    }
    stamp_engine_clock(env)
    assert_envelope_valid(env)
    return env


#: FORECAST-WORD-COLUMN-01: stems that are also common column words
#: (``expected_arrival``, ``estimated_cost``). Such a word decides nothing when
#: the asker's own columns use the same word. Every other hit still decides.
_SOFT_PREDICTIVE = re.compile(r"^(?:expect|estimat|project)", re.I)
_WORD = re.compile(r"[a-z]+")


def column_words(columns: Any) -> frozenset[str]:
    """Lower-case word parts of column names: ``expected_arrival`` -> expected, arrival."""
    words: set[str] = set()
    for name in columns or ():
        words.update(_WORD.findall(str(name or "").lower()))
    return frozenset(words)


def _soft_hit_is_a_column(hit: str, words: frozenset[str]) -> bool:
    """The same word, not the same stem: ``projected`` is not excused by ``project_id``."""
    return _SOFT_PREDICTIVE.match(hit) is not None and hit.lower() in words


def _is_predictive(question: str, *, columns: frozenset[str] = frozenset()) -> bool:
    """A forecast word decides, unless it is only a word of the asker's columns.

    ``columns`` is ``column_words`` of the granted tables. Empty keeps the old
    rule: any hit decides.
    """
    verdict = __import__("dms_executor.ask_intent", fromlist=["x"]).model_forward(question)
    if verdict is not None or _rules_off():  # model verdict, or rules off: no regex
        return bool(verdict)
    hits = [m.group(0) for m in _PREDICTIVE.finditer(question or "")]
    if not hits:
        return False
    return not all(_soft_hit_is_a_column(hit, columns) for hit in hits)


def _scale_factor(question: str) -> float | None:
    q = question.lower().strip()
    m = re.search(r"\bdivid(?:e|ed|ing)\b.*?\bby\s+(\d+(?:\.\d+)?)", q)
    if m:
        return float(m.group(1))
    m = re.search(r"(?:/|÷)\s*(\d+(?:\.\d+)?)", q)
    if m:
        return float(m.group(1))
    m = re.search(r"\bone\s+fifth\b", q)
    if m:
        return 5.0
    m = re.search(r"\b(?:scale|split)\b.*?\b(?:by|/)\s*(\d+(?:\.\d+)?)", q)
    if m:
        return float(m.group(1))
    return None


def _top_n(question: str, default: int = 5) -> int:
    m = re.search(r"\btop\s+(\d+)\b", question.lower())
    if m:
        return max(1, min(20, int(m.group(1))))
    return default


_EXCLUSION_STOP = re.compile(
    r"\b(?:what|show|list|give|find|get|top|bottom|best|worst|highest|lowest|"
    r"ranked?|numbers?|ranks?|selling|sold)\b",
    re.I,
)
_EXCLUSION_SKIP = frozenset(
    {
        "THE",
        "A",
        "AN",
        "SKU",
        "AND",
        "OR",
        "FROM",
        "BY",
        "OF",
        "ALL",
        "ANY",
        "EXCLUDING",
        "EXCLUDE",
        "EXCLUDED",
        "EXCLUSION",
    }
)
_WITHOUT_EXCLUSION_DECLINE = re.compile(
    r"\bwithout\s+exclud(?:e|ing|ed|sion)\b",
    re.I,
)
_NO_EXCLUSION_CHIP = re.compile(
    r"^(?:No\s*[—-]\s*)?(?:Show\s+)?(?:top\s+(\d+)\b|.*?\btop\s+(\d+)\b).*"
    r"\bwithout\s+exclud",
    re.I,
)


def with_grounded_scope(question: str, tables: list[str] | None) -> str:
    """Name ticked files in the only field Cortex ask accepts (question).

    AskRequest is question/session_id/space_id. Manifest bind refuses the wrong
    SQL after generation. Live 2026-08-28: bronze ground still emitted
    ``FROM transactions`` (PathNotAllowed) because the NL layer never saw the
    table. This is the user's explicit scope, not intent inference (F28).
    """
    q = question.strip()
    missing = [
        t
        for t in (tables or [])
        if t and t.lower() not in q.lower() and t.split(".", 1)[-1].lower() not in q.lower()
    ]
    if not missing:
        return q
    return f"Using only {', '.join(missing)}: {q}"


def normalize_ask_question(question: str) -> str:
    """Map decline chips ('…without excluding') to a plain rank question."""
    q = question.strip()
    m = _NO_EXCLUSION_CHIP.search(q)
    if m:
        n = m.group(1) or m.group(2) or "5"
        return f"Top {n} selling SKUs by revenue"
    if _WITHOUT_EXCLUSION_DECLINE.search(q):
        cleaned = _WITHOUT_EXCLUSION_DECLINE.sub("", q)
        cleaned = " ".join(cleaned.split()).strip(" ,;")
        if cleaned:
            return cleaned
    return q


def _excluded_skus(question: str) -> list[str]:
    """Parse all named SKUs in an exclusion clause (comma / and / or lists)."""
    question = _WITHOUT_EXCLUSION_DECLINE.sub("", question)
    out: list[str] = []
    for m in re.finditer(
        r"\b(?:ignor(?:e|ing)|exclud(?:e|ing)|remov(?:e|ing)|drop(?:ping)?|without|except)\s+(?:the\s+)?(.+)",
        question,
        flags=re.I,
    ):
        clause = m.group(1)
        stop = _EXCLUSION_STOP.search(clause)
        if stop:
            clause = clause[: stop.start()]
        for token in re.split(r"\s*(?:,|/|\band\b|\bor\b)\s*", clause, flags=re.I):
            t = token.strip().strip("'\"")
            tm = re.match(r"^([A-Za-z0-9][\w-]*)$", t)
            if not tm:
                continue
            t = tm.group(1).upper()
            if t in _EXCLUSION_SKIP or len(t) < 2:
                continue
            if t not in out:
                out.append(t)
    return out


def _resolve_exclude_skus(tokens: list[str]) -> list[str]:
    """Map bare tokens like BETA → SKU-BETA against live distinct SKUs."""
    if not tokens:
        return []
    rows = execute_sql(
        "SELECT DISTINCT sku FROM transactions WHERE sku IS NOT NULL",
        answer_clock=True,
    )
    known = [str(r["sku"]) for r in rows if r.get("sku") is not None]
    by_lower = {k.lower(): k for k in known}

    def norm(s: str) -> str:
        return re.sub(r"[\s_\-]+", "", s.lower())

    by_norm = {norm(k): k for k in known}
    resolved: list[str] = []
    for token in tokens:
        lower = token.lower()
        if lower in by_lower:
            val = by_lower[lower]
        elif norm(token) in by_norm:
            val = by_norm[norm(token)]
        else:
            contained = [k for k in known if lower in k.lower() or k.lower() in lower]
            if len(contained) != 1:
                # Honest: do not claim an exclusion that cannot resolve.
                continue
            val = contained[0]
        up = val.upper()
        if up not in resolved:
            resolved.append(up)
    return resolved


def _rank_window(question: str) -> tuple[int, int] | None:
    q = question.lower()
    m = (
        re.search(
            r"\b(?:number|numbers|nos?|ranks?|positions?)\s*"
            r"(\d{1,3})(?:st|nd|rd|th)?\s*(?:to|-|–|—|through)\s*(\d{1,3})(?:st|nd|rd|th)?\b",
            q,
        )
        or re.search(
            r"\b(\d{1,3})(?:st|nd|rd|th)?\s*(?:to|-|–|—|through)\s*(\d{1,3})(?:st|nd|rd|th)?\b"
            r".*\b(?:sku|skus|rank|revenue|sales)\b",
            q,
        )
        or re.search(
            r"\b(?:sku|skus|rank|revenue|sales)\b.*\b"
            r"(\d{1,3})(?:st|nd|rd|th)?\s*(?:to|-|–|—|through)\s*(\d{1,3})(?:st|nd|rd|th)?\b",
            q,
        )
    )
    if not m:
        return None
    start, end = int(m.group(1)), int(m.group(2))
    if start > end:
        start, end = end, start
    if start < 1 or end > 1000:
        return None
    return start, end


def answer_demo_question(
    question: str, *, space_id: str | None = None
) -> dict[str, Any] | None:
    """Return a UI answer envelope from DuckDB. Badge is L2 or ABSTAIN.

    ``DMS_RULES_OFF=1`` on a demo Space returns the rules_off ask-back. The
    regex router does not decide. A caller with a model client takes the AI
    path instead of serving that card.

    A customer Space returns None. Demo SQL is not its data. The caller
    continues on that Space's own granted sources, and asks back only when
    nothing is granted.
    """
    if not is_demo_space(space_id):
        return None
    if _rules_off():
        return rules_off_envelope(question, space_id=space_id)
    q = question.lower().strip()

    # Mirror Cortex live path, ahead of every keyword match: a predictive ask must
    # never be served a historical number under an L2 badge.
    if _is_predictive(question):
        return _abstain_predictive(space_id=space_id)

    factor = _scale_factor(q)

    if factor is not None and factor != 0 and (
        "revenue" in q or "sales" in q or "total" in q or "divid" in q
    ):
        return _scale_revenue(factor, space_id=space_id)

    window = _rank_window(question)
    # Bare "top 10" / "what about top 10" counts as sales rank (demo has no anaphora).
    # Accept common typos: revnue, revanue.
    sales_kw = re.search(r"\b(sell|sold|revenue|sales|sku|skus|revnue|revanue)\b", q)
    wants_rank = bool(
        (re.search(r"\b(top|best|highest|most)\b", q) and sales_kw)
        or re.search(r"\btop\s+\d+\b", q)
        or (window and sales_kw)
    )
    if wants_rank:
        n = _top_n(q)
        offset = 0
        if window:
            start, end = window
            offset = start - 1
            n = end - start + 1
        return _top_skus(
            n,
            offset=offset,
            exclude=_resolve_exclude_skus(_excluded_skus(question)),
            space_id=space_id,
        )

    if "capacity" in q or "utilisation" in q or "utilization" in q:
        return _capacity(space_id=space_id)

    if re.search(r"\b(revenue|sales)\b", q) or re.search(
        r"\btotal\b.*\b(revenue|sales)\b", q
    ):
        return _total_revenue(space_id=space_id)

    if "sku" in q and ("below" in q or "reorder" in q):
        return _below_reorder(space_id=space_id)

    if "alert" in q:
        return _active_alerts(space_id=space_id)

    return _abstain(space_id=space_id)


def _total_revenue(*, space_id: str | None) -> dict[str, Any]:
    sql = (
        "SELECT COALESCE(SUM(quantity_kg * unit_cost_myr), 0)::DOUBLE AS revenue_myr "
        "FROM transactions WHERE txn_type = 'outbound'"
    )
    total = total_outbound_revenue(answer_clock=True)
    return _pack(
        answer_id="ans_demo_revenue",
        text=f"Total outbound revenue was {_money(total)}.",
        values=[
            {"id": "v_rev", "value": round(total, 2), "unit": "MYR", "label": "Total revenue"}
        ],
        badge="L2_VALIDATED",
        sql_used=sql,
        assumptions=[
            "outbound transactions only",
            "revenue = quantity_kg × unit_cost_myr",
            "demo warehouse — not a live Cortex answer",
        ],
        space_id=space_id,
        contributing_sources=_SOURCES,
        rows=[{"metric": "total_revenue", "revenue_myr": round(total, 2)}],
        chart={
            "kind": "bar",
            "x": "metric",
            "y": "revenue_myr",
            "title": "Total outbound revenue",
        },
    )


def _scale_revenue(factor: float, *, space_id: str | None) -> dict[str, Any]:
    total = total_outbound_revenue(answer_clock=True)
    scaled = total / factor
    sql = (
        "SELECT COALESCE(SUM(quantity_kg * unit_cost_myr), 0)::DOUBLE AS revenue_myr "
        "FROM transactions WHERE txn_type = 'outbound'"
    )
    return _pack(
        answer_id="ans_demo_scale",
        text=(
            f"Total outbound revenue was {_money(total)}. "
            f"Divided by {factor:g} that is {_money(scaled)}."
        ),
        values=[
            {"id": "v_rev", "value": round(total, 2), "unit": "MYR", "label": "Total revenue"},
            {
                "id": "v_scaled",
                "value": round(scaled, 2),
                "unit": "MYR",
                "label": f"Revenue ÷ {factor:g}",
            },
        ],
        badge="L2_VALIDATED",
        sql_used=sql,
        assumptions=[
            "outbound transactions only",
            f"scale factor = {factor:g} applied in DMS demo router (L2)",
            "demo warehouse — not a certified Cortex metric",
        ],
        space_id=space_id,
        contributing_sources=_SOURCES,
        rows=[
            {"label": "Total", "revenue_myr": round(total, 2)},
            {"label": f"÷ {factor:g}", "revenue_myr": round(scaled, 2)},
        ],
        chart={
            "kind": "bar",
            "x": "label",
            "y": "revenue_myr",
            "title": f"Revenue vs ÷ {factor:g}",
        },
    )


def _top_skus(
    n: int,
    *,
    offset: int = 0,
    exclude: list[str] | None = None,
    space_id: str | None,
) -> dict[str, Any]:
    exclude = [s.upper() for s in (exclude or []) if s]
    where_extra = ""
    if exclude:
        quoted = ", ".join("'" + s.replace("'", "''") + "'" for s in exclude)
        where_extra = f" AND UPPER(sku) NOT IN ({quoted})"
    sql = f"""
        SELECT sku,
               SUM(quantity_kg * unit_cost_myr)::DOUBLE AS revenue_myr
        FROM transactions
        WHERE txn_type = 'outbound'{where_extra}
        GROUP BY sku
        ORDER BY revenue_myr DESC, sku ASC
        LIMIT {int(n)} OFFSET {int(max(0, offset))}
    """
    rows = execute_sql(sql, answer_clock=True)
    if not rows:
        return _abstain(space_id=space_id)
    top = rows[0]
    rank_start = int(max(0, offset)) + 1
    text = (
        f"SKUs by outbound revenue ranks {rank_start}–{rank_start + len(rows) - 1} — "
        f"#{rank_start} {top['sku']} at {_money(float(top['revenue_myr']))}."
    )
    assumptions = ["outbound only", "demo warehouse"]
    if exclude:
        assumptions.append("excluded: " + ", ".join(exclude))
    if offset:
        assumptions.append(f"rank window offset={offset}")
    return _pack(
        answer_id="ans_demo_top_sku",
        text=text,
        values=[
            {
                "id": "v_top",
                "value": round(float(top["revenue_myr"]), 2),
                "unit": "MYR",
                "label": f"{top['sku']} revenue",
            }
        ],
        badge="L2_VALIDATED",
        sql_used=" ".join(sql.split()),
        assumptions=assumptions,
        space_id=space_id,
        contributing_sources=_SOURCES,
        rows=[
            {"sku": r["sku"], "revenue_myr": round(float(r["revenue_myr"]), 2)} for r in rows
        ],
        chart={
            "kind": "hbar",
            "x": "sku",
            "y": "revenue_myr",
            "title": f"SKU revenue ranks {rank_start}–{rank_start + len(rows) - 1}",
        },
    )


def _capacity(*, space_id: str | None) -> dict[str, Any]:
    sql = """
        SELECT name AS location,
               ROUND(100.0 * current_load_kg / NULLIF(capacity_kg, 0), 1)::DOUBLE AS util_pct
        FROM locations
        ORDER BY util_pct DESC
    """
    rows = execute_sql(sql, answer_clock=True)
    peak = rows[0] if rows else {"location": "?", "util_pct": 0.0}
    raw_util = peak.get("util_pct", 0.0)
    util_pct = float(raw_util) if isinstance(raw_util, (int, float, str)) else 0.0
    return _pack(
        answer_id="ans_demo_capacity",
        text=(
            f"Warehouse capacity utilisation peaks at {peak['location']} "
            f"({util_pct:.1f}%)."
        ),
        values=[
            {
                "id": "v_util",
                "value": util_pct,
                "unit": "%",
                "label": f"{peak['location']} utilisation",
            }
        ],
        badge="L2_VALIDATED",
        sql_used=" ".join(sql.split()),
        assumptions=["demo warehouse locations table"],
        space_id=space_id,
        contributing_sources=[
            {
                "ref_id": "ref_loc",
                "container": "locations",
                "kind": "sql",
                "row_count": len(rows),
                "contribution": 1.0,
                "origin_uri": f"{DEMO_WAREHOUSE_ORIGIN}locations",
            }
        ],
        rows=[
            {"location": r["location"], "util_pct": float(r["util_pct"])} for r in rows
        ],
        chart={
            "kind": "hbar",
            "x": "location",
            "y": "util_pct",
            "title": "Capacity utilisation %",
        },
    )


def _below_reorder(*, space_id: str | None) -> dict[str, Any]:
    sql = """
        SELECT sku, location_id, quantity_kg, reorder_level_kg
        FROM inventory
        WHERE quantity_kg < reorder_level_kg
        ORDER BY sku
    """
    rows = execute_sql(sql, answer_clock=True)
    if not rows:
        return _pack(
            answer_id="ans_demo_reorder_ok",
            text="No SKUs are below reorder level in the demo warehouse.",
            values=[],
            badge="L2_VALIDATED",
            sql_used=" ".join(sql.split()),
            assumptions=["demo inventory"],
            space_id=space_id,
            contributing_sources=_SOURCES,
            rows=[],
        )
    names = ", ".join(r["sku"] for r in rows)
    return _pack(
        answer_id="ans_demo_reorder",
        text=f"SKUs below reorder level: {names}.",
        values=[],
        badge="L2_VALIDATED",
        sql_used=" ".join(sql.split()),
        assumptions=["demo inventory"],
        space_id=space_id,
        contributing_sources=_SOURCES,
        rows=[
            {
                "sku": r["sku"],
                "location_id": r["location_id"],
                "quantity_kg": float(r["quantity_kg"]),
                "reorder_level_kg": float(r["reorder_level_kg"]),
            }
            for r in rows
        ],
    )


def _active_alerts(*, space_id: str | None) -> dict[str, Any]:
    sql = """
        SELECT alert_id, severity, location_id, message
        FROM alerts
        WHERE resolved = FALSE
        ORDER BY CASE severity WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                 alert_id
    """
    rows = execute_sql(sql, answer_clock=True)
    if not rows:
        return _pack(
            answer_id="ans_demo_alerts_none",
            text="No active alerts in the demo warehouse network.",
            values=[],
            badge="L2_VALIDATED",
            sql_used=" ".join(sql.split()),
            assumptions=["demo alerts"],
            space_id=space_id,
            contributing_sources=[],
            rows=[],
        )
    high = sum(1 for r in rows if r["severity"] == "high")
    return _pack(
        answer_id="ans_demo_alerts",
        text=(
            f"{len(rows)} active alerts across the network "
            f"({high} high severity)."
        ),
        values=[
            {
                "id": "v_alerts",
                "value": float(len(rows)),
                "label": "Active alerts",
            }
        ],
        badge="L2_VALIDATED",
        sql_used=" ".join(sql.split()),
        assumptions=["unresolved alerts only", "demo warehouse"],
        space_id=space_id,
        contributing_sources=[
            {
                "ref_id": "ref_alerts",
                "container": "alerts",
                "kind": "sql",
                "row_count": len(rows),
                "contribution": 1.0,
                "origin_uri": f"{DEMO_WAREHOUSE_ORIGIN}alerts",
            }
        ],
        rows=[
            {
                "alert_id": r["alert_id"],
                "severity": r["severity"],
                "location_id": r["location_id"],
                "message": r["message"],
            }
            for r in rows
        ],
    )


def _abstain(
    *,
    space_id: str | None,
    answer_id: str = "ans_demo_abstain",
    text: str | None = None,
    assumptions: list[str] | None = None,
) -> dict[str, Any]:
    env = build_abstain(
        reason="abstain",
        stage="demo",
        answer_id=answer_id,
        text=text
        or (
            "I cannot answer that from the demo warehouse without inventing a number. "
            "Try one of the suggested questions."
        ),
        values=[],
        assumptions=assumptions or ["demo router abstained — 0 confidently wrong"],
        space_id=space_id,
        contributing_sources=[],
        rows=[],
        ask_mode="demo",
        as_of=_as_of(),
        suggestions=SUGGESTIONS,
    )
    stamp_engine_clock(env)
    assert_envelope_valid(env)
    return env


def customer_scope_askback(
    question: str,
    *,
    space_id: str | None,
    missing: str,
) -> dict[str, Any]:
    """Ask back when a customer Space has no granted source that can answer.

    The demo lanes already did not run. This names the missing grant. It does
    not read the question for a table, and it does not serve a demo figure.
    """
    gap = missing.strip() or "a granted table"
    text = (
        f"This Space cannot answer from its own data yet: {gap}. "
        "Grant that source, then ask again."
    )
    env = build_abstain(
        reason="demo_scope",
        question=question,
        stage="demo_scope",
        abstain_reason="demo_scope",
        answer_id="ans_demo_scope",
        text=text,
        values=[],
        assumptions=[f"demo_scope: {gap}"],
        space_id=space_id,
        contributing_sources=[],
        rows=[],
        ask_mode="live",
        as_of=_as_of(),
        route="abstain",
    )
    env["reconfirm"] = {
        "reason_code": "demo_scope",
        "reason_text": gap,
        "suggested_question": question,
        "closest_question": question,
        "missing": gap,
    }
    stamp_engine_clock(env)
    assert_envelope_valid(env)
    return env


def _abstain_predictive(*, space_id: str | None) -> dict[str, Any]:
    """Same envelope shape as the out-of-scope abstain, forecast-specific prose."""
    return _abstain(
        space_id=space_id,
        answer_id="ans_demo_abstain_predictive",
        text=(
            "I cannot answer that from the demo warehouse without inventing a number. "
            "The demo warehouse holds historical transactions only — it has no forecast "
            "model, so any figure I gave you for a future period would be a guess. "
            "Try one of the suggested questions."
        ),
        assumptions=[
            "predictive intent detected — demo router abstained",
            "demo warehouse is historical only — no forecast model",
        ],
    )


def demo_session_acl(*, session_id: str, space_id: str | None = None) -> dict[str, Any]:
    """Facts for live bind: allowlist all demo tables."""
    return {
        "session_id": session_id,
        "org_id": "tenant_demo",
        "space_id": space_id,
        "row_predicates": {t: "TRUE" for t in DEMO_TABLES},
        "allowed_paths": [],
        "pool_id": "default",
        "ttl_seconds": 900,
    }
