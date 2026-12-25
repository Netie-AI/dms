# ruff: noqa: E501 - the SQL shapes read best one per line
"""TOTAL-GUARD-01 (dms#531) against PR #451's fan-out cases: what the guard refuses.

PR #451 (branch ``claude/supersede-434-checker-fanout``, CHECKER-FANOUT-01)
targets the same class from the other side: a join that repeats a parent's
rows under an aggregate. Its 37 fan-out cases (``_GATE_FANOUT``,
``_VALUE_TERM_FANOUT``, ``_FLAG_FANOUT`` in ``tests/test_checker_fanout_01.py``
there) are copied here as SQL only. #451's ``served_gate`` is not built here.

Each case is posted through ``POST /v1/chat/ask`` in a demo Space, on the
first generate door and the contract ask's ``sql_used`` door, and the envelope
is asserted (``assert_envelope_valid``). ``SERVED_RESIDUE`` pins, by name, the
cases this guard does not refuse: they are still served with the figure the
join multiplied. That residue belongs to #451 (rule 16 / the grain check), not
to this ticket, and is pinned so it cannot grow or shrink silently.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import test_onto_derive_01 as od
from cortex_client.models import AskResponse
from dms_executor.manifest import ManifestMinter
from dms_executor.total_guard import repeated_input_reason
from test_onto_derive_01 import minter  # noqa: F401 - fixture
from test_total_guard_01 import DEMO_FINANCE, _app, _flags, _gen, _Rig  # noqa: F401

Q = "What is the total inventory quantity?"

_GATE_FANOUT = {
    "aggregate_cte": (
        "WITH g AS (SELECT i.category AS category, SUM(i.quantity_kg) AS kg FROM inventory i "
        "JOIN transactions t ON t.sku = i.sku GROUP BY i.category) SELECT category, kg FROM g"
    ),
    "aggregate_derived": (
        "SELECT category, kg FROM (SELECT i.category AS category, SUM(i.quantity_kg) AS kg "
        "FROM inventory i JOIN transactions t ON t.sku = i.sku GROUP BY i.category) x"
    ),
    "limit_body": (
        "WITH j AS (SELECT i.sku, i.quantity_kg AS q FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku ORDER BY i.sku LIMIT 100) SELECT SUM(q) FROM j"
    ),
    "union_body": (
        "WITH j AS (SELECT i.quantity_kg AS q FROM inventory i JOIN locations l ON TRUE "
        "UNION ALL SELECT 1.0) SELECT SUM(q) FROM j"
    ),
    "count_of_the_repeated_table": (
        "SELECT i.category, COUNT(i.sku) FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku GROUP BY i.category"
    ),
    "top_level_union_arm": (
        "SELECT SUM(i.quantity_kg) FROM inventory i JOIN transactions t ON t.sku = i.sku "
        "UNION ALL SELECT SUM(quantity_kg) FROM inventory"
    ),
    "scalar_subquery": (
        "SELECT sku, (SELECT SUM(i.quantity_kg) FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku) AS tot FROM inventory"
    ),
    "count_over_a_cross_join": (
        "SELECT f.sku AS sku, COUNT(*) AS n FROM inventory f JOIN locations l ON TRUE "
        "GROUP BY f.sku"
    ),
    "count_over_a_comma_join": (
        "SELECT f.sku, COUNT(*) FROM inventory f, locations l GROUP BY f.sku"
    ),
    "having_over_fanout": (
        "SELECT i.category FROM inventory i JOIN transactions t ON t.sku = i.sku "
        "GROUP BY i.category HAVING SUM(i.quantity_kg) > 3000"
    ),
    "order_by_over_fanout": (
        "SELECT i.category FROM inventory i JOIN transactions t ON t.sku = i.sku "
        "GROUP BY i.category ORDER BY SUM(i.unit_cost_myr) DESC LIMIT 1"
    ),
    "aggregate_cte_repeated_by_a_join": (
        "WITH ct AS (SELECT category, SUM(quantity_kg) AS tot FROM inventory GROUP BY category) "
        "SELECT i.category, SUM(c.tot) FROM inventory i JOIN ct c ON c.category = i.category "
        "GROUP BY i.category"
    ),
    "aggregate_derived_repeated_by_a_join": (
        "SELECT i.category, SUM(c.tot) FROM inventory i JOIN (SELECT category, "
        "SUM(quantity_kg) AS tot FROM inventory GROUP BY category) c "
        "ON c.category = i.category GROUP BY i.category"
    ),
    "sum_distinct_over_fanout": (
        "SELECT i.category, SUM(DISTINCT i.quantity_kg) FROM inventory i "
        "JOIN transactions t ON t.sku = i.sku GROUP BY i.category"
    ),
    "distinct_body_finer_than_the_measure": (
        "WITH j AS (SELECT DISTINCT i.sku, i.quantity_kg q, t.txn_type FROM inventory i "
        "JOIN transactions t ON t.sku = i.sku) SELECT SUM(q) FROM j"
    ),
    "qualify_body_finer_than_the_measure": (
        "WITH j AS (SELECT i.sku, i.quantity_kg q FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku QUALIFY ROW_NUMBER() OVER (PARTITION BY i.sku, t.txn_type "
        "ORDER BY t.ts) = 1) SELECT SUM(q) FROM j"
    ),
    "natural_join_of_two_derived_tables": (
        "SELECT SUM(x.q) FROM (SELECT sku, quantity_kg q FROM inventory) x "
        "NATURAL JOIN (SELECT sku FROM transactions) y"
    ),
    "median_over_fanout": (
        "SELECT i.category, MEDIAN(i.unit_cost_myr) FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku GROUP BY i.category"
    ),
    "string_agg_over_fanout": (
        "SELECT i.category, STRING_AGG(i.sku, ',') FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku GROUP BY i.category"
    ),
    "list_over_fanout": (
        "SELECT i.category, LIST(i.sku) FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku GROUP BY i.category"
    ),
    "mode_over_fanout": (
        "SELECT i.category, MODE(i.unit_cost_myr) FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku GROUP BY i.category"
    ),
    "rank_in_the_body_of_a_fanout": (
        "WITH ranked AS (SELECT i.category AS category, i.quantity_kg AS kg, RANK() OVER "
        "(PARTITION BY i.category ORDER BY i.quantity_kg DESC) AS rk FROM inventory i "
        "JOIN transactions t ON t.sku = i.sku) SELECT category, SUM(kg) FROM ranked "
        "WHERE rk <= 2 GROUP BY category"
    ),
    "windowed_sum_in_the_body_of_a_fanout": (
        "WITH w AS (SELECT i.category, i.quantity_kg AS kg, SUM(t.quantity_kg) OVER "
        "(PARTITION BY i.sku) AS moved FROM inventory i JOIN transactions t ON t.sku = i.sku) "
        "SELECT category, SUM(kg) FROM w GROUP BY category"
    ),
    "mean_over_fanout": (
        "SELECT i.category, MEAN(i.quantity_kg) FROM inventory i JOIN transactions t "
        "ON t.sku = i.sku GROUP BY i.category"
    ),
    "three_cte_chain": (
        "WITH a AS (SELECT sku, quantity_kg FROM inventory), b AS (SELECT a.quantity_kg "
        "FROM a JOIN transactions t ON t.sku = a.sku), c AS (SELECT * FROM b) "
        "SELECT SUM(quantity_kg) FROM c"
    ),
}

_JOIN = "FROM inventory i JOIN transactions t ON t.sku = i.sku GROUP BY i.category"

_VALUE_TERM_FANOUT = {
    "case_branch": (
        "SELECT i.category, SUM(CASE WHEN t.txn_type = 'outbound' THEN i.quantity_kg "
        f"ELSE 0 END) {_JOIN}"
    ),
    "if_branch": (f"SELECT i.category, SUM(IF(t.txn_type = 'outbound', i.quantity_kg, 0)) {_JOIN}"),
    "flag_multiplier": (
        "SELECT i.category, SUM(i.quantity_kg * CASE WHEN t.txn_type = 'outbound' "
        f"THEN 1 ELSE 0 END) {_JOIN}"
    ),
    "difference": f"SELECT i.category, SUM(i.quantity_kg - t.quantity_kg) {_JOIN}",
    "rounded_difference": (
        f"SELECT i.category, SUM(ROUND(i.quantity_kg - t.quantity_kg, 2)) {_JOIN}"
    ),
    "avg_case": (
        "SELECT i.category, AVG(CASE WHEN t.txn_type = 'outbound' THEN i.unit_cost_myr END) "
        f"{_JOIN}"
    ),
    "cte_case": (
        "WITH j AS (SELECT i.category, CASE WHEN t.txn_type = 'outbound' THEN i.quantity_kg "
        "ELSE 0 END AS kg FROM inventory i JOIN transactions t ON t.sku = i.sku) "
        "SELECT category, SUM(kg) FROM j GROUP BY category"
    ),
    "conditional_count_of_parent_rows": (
        "SELECT i.category, SUM(CASE WHEN i.quantity_kg < i.reorder_level_kg THEN 1 "
        f"ELSE 0 END) {_JOIN}"
    ),
}

_FLAG_FANOUT = {
    "bool_cast": (
        "SELECT i.category, SUM(i.quantity_kg * (t.txn_type = 'outbound')::INTEGER) "
        f"{_JOIN}"
    ),
    "cast_fn": (
        "SELECT i.category, SUM(i.quantity_kg * CAST(t.txn_type = 'outbound' AS INTEGER)) "
        f"{_JOIN}"
    ),
    "avg_bool": f"SELECT i.category, AVG(i.unit_cost_myr * (t.quantity_kg > 0)::INTEGER) {_JOIN}",
    "sign": f"SELECT i.category, SUM(i.quantity_kg * SIGN(t.quantity_kg)) {_JOIN}",
}

CASES: dict[str, str] = {
    **{f"gate:{k}": v for k, v in _GATE_FANOUT.items()},
    **{f"value_term:{k}": v for k, v in _VALUE_TERM_FANOUT.items()},
    **{f"flag:{k}": v for k, v in _FLAG_FANOUT.items()},
}

#: Served on main before the guard, all four (door, space) runs: these five and
#: natural_join_of_two_derived_tables, qualify_body_finer_than_the_measure,
#: top_level_union_arm and union_body (9 of 37; main's other gates already
#: abstain the other 28). The guard closes those four. Still served, with the
#: figure the join multiplied (sum(q) 23490 for 7890 and the like): a join under
#: ON whose body the proof reads as single reads. #451's grain check, not this.
_RESIDUE = {
    "gate:distinct_body_finer_than_the_measure",
    "gate:limit_body",
    "gate:order_by_over_fanout",
    "gate:scalar_subquery",
    "gate:three_cte_chain",
}
#: (door, space) -> names still served after TOTAL-GUARD-01. Pinned from CI.
#: DEMO-JOIN-RULE-01: on the Finance demo Space rule 16 now runs with the demo
#: links and refuses all five. With no Space id ("demo" here) it is not gated.
SERVED_RESIDUE: dict[tuple[str, str], set[str]] = {
    ("generate", "demo"): _RESIDUE,
    ("generate", "finance"): set(),
    ("contract", "demo"): _RESIDUE,
    ("contract", "finance"): set(),
}


def _outcome(env: dict[str, Any]) -> str:
    if env["badge"] == "ABSTAIN":
        assert env["abstained"] is True
        assert env["rows"] == [] and env["values"] == []
        gap = re.search(r"gap: (\S+)", str(env.get("text") or ""))
        codes = [
            str(a)[:80]
            for a in env.get("assumptions") or []
            if re.match(r"^[a-z_]+:[a-z_]", str(a))
        ]
        return f"ABSTAIN gap={gap.group(1) if gap else '-'} codes={codes[:3]}"
    return f"{env['badge']} rows={env.get('rows')!r}"[:160]


def test_the_case_count_is_451s() -> None:
    assert len(CASES) == 37


@pytest.mark.parametrize("space", ["demo", "finance"])
@pytest.mark.parametrize("door", ["generate", "contract"])
def test_fanout_cases_451_served_residue(
    door: str,
    space: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,  # noqa: F811
) -> None:
    """Every case through one door: the served ones are exactly the pinned residue."""
    client, cortex, _application, lake = _app(tmp_path, monkeypatch, minter)
    rig = _Rig(client, cortex, DEMO_FINANCE if space == "finance" else None, lake)
    current: dict[str, Any] = {}

    def _contract(req: Any) -> AskResponse:
        rows = current["rows"]
        return AskResponse(
            answer=f"The answer is {rows[0] if rows else 'empty'}.",
            abstained=False,
            badge="generated",
            route="generated",
            sql_used=current["sql"],
            rows=rows,
        )

    if door == "contract":
        monkeypatch.setattr(cortex, "ask", _contract)
    outcomes: dict[str, str] = {}
    for i, (name, sql) in enumerate(sorted(CASES.items())):
        current["sql"], current["rows"] = sql, od._oracle(lake, sql)
        env = rig.ask(Q, {} if door == "contract" else _gen(sql), session=f"ses_fan_{i}")
        guard = repeated_input_reason(sql) or "-"
        outcomes[name] = f"{_outcome(env)} | guard={guard}"
    served = {n for n, o in outcomes.items() if not o.startswith("ABSTAIN")}
    table = "\n".join(f"{n}: {o}" for n, o in sorted(outcomes.items()))
    print(f"\n#451 fan-out cases, door={door} space={space}, served {len(served)}/37:\n{table}")
    assert served == SERVED_RESIDUE[(door, space)], (
        f"served {len(served)}/37 ({door}, {space}); unexpected served: "
        f"{sorted(served - SERVED_RESIDUE[(door, space)])}; newly refused: "
        f"{sorted(SERVED_RESIDUE[(door, space)] - served)}\n{table}"
    )
