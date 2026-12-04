"""JOIN-PROBE-01 phase 1 (F-TBD-114, dms#879): the floor measures a join's keys.

F-TBD-104 check 4 (option A) served every join on a customer Space with no
stored ontology, capped amber. A fan trap was served too: summing a customer's
credit limit over its orders counted each customer once per order, and the
fanned figure reached the customer under ``L2_ANOMALOUS``.

The floor now measures the join first (``dms_executor.join_probe``): each
side's ``COUNT(*)`` against ``COUNT(DISTINCT key)`` builds a per-statement
ontology, ``verify()`` runs, then the same rule 16. A refusal goes back to the
writer once; an unrepaired one ends ``unverified_join`` with the reconfirm
offer. A pass stays amber with ``join_probe=passed``.

Every case posts ``POST /v1/chat/ask`` and asserts the envelope (CLAUDE.md
rules 10 and 10a): ``assert_envelope_valid``, badge, text, rows, values and
``sql_used``. No live model: a stubbed writer returns fixed SQL.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_onto_derive_01 as od
from dms_executor import join_probe
from dms_executor.ai_floor import UNLINKED_BADGE, UNLINKED_JOIN_LINE
from dms_executor.demo_grants import is_demo_space
from dms_executor.manifest import ManifestMinter
from dms_executor.space_ontology import load_space_ontology
from test_floor_join_rule_01 import _blob, _refused, minter, store  # noqa: F401
from test_floor_stated_values_01 import _floor
from test_total_guard_01 import _app, _flags, _Rig  # noqa: F401

CUSTOMERS = "bronze.customers"
ORDERS = "bronze.orders"
PAYMENTS = "bronze.payments"
# customer_id, region, credit_limit: one row per customer.
CUSTOMER_ROWS = [(10, "North", 1000), (11, "South", 500), (12, "North", 200)]
# order_id, customer_id, amount, rep_id: customer 10 has two orders. rep_id is a
# sales rep whose values happen to equal customer ids.
ORDER_ROWS = [(1, 10, 100, 11), (2, 10, 50, 11), (3, 11, 70, 12), (4, 12, 30, 10)]
# payment_id, customer_id, paid.
PAYMENT_ROWS = [(10, 10, 1), (11, 10, 2), (12, 11, 4)]

CREDIT_Q = "What is the total credit limit of customers who have orders?"
CREDIT_TRUE = 1000 + 500 + 200
CREDIT_FANNED = 1000 * 2 + 500 + 200
CREDIT_FAN_TRAP = (
    f"SELECT SUM(CAST(c.credit_limit AS INTEGER)) AS total FROM {ORDERS} o "
    f"JOIN {CUSTOMERS} c ON o.customer_id = c.customer_id"
)
BUYERS_Q = "How many customers have placed orders?"
BUYERS_FAN_TRAP = (
    f"SELECT COUNT(c.customer_id) AS buyers FROM {ORDERS} o "
    f"JOIN {CUSTOMERS} c ON o.customer_id = c.customer_id"
)
BUYERS_REPAIRED = BUYERS_FAN_TRAP.replace("COUNT(c.customer_id)", "COUNT(DISTINCT c.customer_id)")
CHASM = (
    f"SELECT c.region, SUM(CAST(o.amount AS INTEGER)) AS ordered, "
    f"SUM(CAST(p.paid AS INTEGER)) AS paid FROM {CUSTOMERS} c "
    f"JOIN {ORDERS} o ON o.customer_id = c.customer_id "
    f"JOIN {PAYMENTS} p ON p.customer_id = c.customer_id GROUP BY c.region"
)
NO_UNIQUE_SIDE = (
    f"SELECT SUM(CAST(o.amount AS INTEGER)) AS total FROM {ORDERS} o "
    f"JOIN {PAYMENTS} p ON o.customer_id = p.customer_id"
)
CTE_FAN_OUT = (
    f"WITH j AS (SELECT c.credit_limit FROM {ORDERS} o "
    f"JOIN {CUSTOMERS} c ON o.customer_id = c.customer_id) "
    "SELECT SUM(CAST(credit_limit AS INTEGER)) AS total FROM j"
)
BY_REGION_Q = "Order amount by region"
BY_REGION_WRONG_KEY = (
    f"SELECT c.region, SUM(CAST(o.amount AS INTEGER)) AS total FROM {ORDERS} o "
    f"JOIN {CUSTOMERS} c ON o.rep_id = c.customer_id GROUP BY c.region ORDER BY c.region"
)
BY_REGION_TRUE = [("North", 180), ("South", 70)]


def _csv(header: str, rows: list[tuple[Any, ...]]) -> bytes:
    return (header + "\n" + "".join(",".join(str(v) for v in r) + "\n" for r in rows)).encode()


@pytest.fixture()
def rig(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter  # noqa: F811
) -> _Rig:
    """A non-demo Space of three uploaded tables, no ontology, the floor on."""
    _floor(monkeypatch)
    join_probe._reset_cache()
    client, cortex, app, lake = _app(tmp_path, monkeypatch, minter)
    space = app.state.space_store.create("Three uploads")
    r = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space.id},
        files=[
            ("files", (name, _csv(header, rows), "text/csv"))
            for name, header, rows in (
                ("customers.csv", "customer_id,region,credit_limit", CUSTOMER_ROWS),
                ("orders.csv", "order_id,customer_id,amount,rep_id", ORDER_ROWS),
                ("payments.csv", "payment_id,customer_id,paid", PAYMENT_ROWS),
            )
        ],
    )
    assert r.status_code == 200, r.text
    assert [f["table"] for f in r.json()["files"]] == [CUSTOMERS, ORDERS, PAYMENTS], r.text
    assert not is_demo_space(space.id)
    assert load_space_ontology(space.id) is None, "the fixture Space must have no ontology"
    return _Rig(client, cortex, space.id, lake)


def _writer(rig: _Rig, monkeypatch: pytest.MonkeyPatch, *sqls: str) -> None:
    """The stub writer returns each SQL in turn, then repeats the last."""
    queue = list(sqls)

    def _insights(question: str, **kw: Any) -> dict[str, Any]:
        rig.cortex.insights.append({"question": question, **kw})
        return {"query_sql": queue.pop(0) if len(queue) > 1 else queue[0]}

    monkeypatch.setattr(rig.cortex, "compute_insights", _insights)


def _ask(rig: _Rig, monkeypatch: pytest.MonkeyPatch, question: str, *sqls: str) -> dict[str, Any]:
    _writer(rig, monkeypatch, *sqls)
    return rig.ask(question, {"query_sql": sqls[0]})


def _told(rig: _Rig, word: str) -> bool:
    """The writer's later calls carried the refusal."""
    return any(word in str(call) for call in rig.cortex.insights[1:])


def _probe_refused(env: dict[str, Any], why: str, wrong: str) -> None:
    _refused(env, wrong)
    assert why in _blob(env) + str(env.get("ai_floor")), env


def test_fan_trap_as_served_is_refused_and_the_writer_is_told(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert od._oracle(rig.lake, CREDIT_FAN_TRAP) == [{"total": CREDIT_FANNED}]

    env = _ask(rig, monkeypatch, CREDIT_Q, CREDIT_FAN_TRAP)

    assert rig.cortex.executed == []  # the stub lake never ran it
    _probe_refused(env, "unverified_join:fan_trap", str(CREDIT_FANNED))
    assert _told(rig, "fan_trap"), rig.cortex.insights


def test_fan_trap_repaired_is_served_amber_with_the_probe_on_the_receipt(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert od._oracle(rig.lake, BUYERS_FAN_TRAP) == [{"buyers": 4}]  # truth is 3

    env = _ask(rig, monkeypatch, BUYERS_Q, BUYERS_FAN_TRAP, BUYERS_REPAIRED)

    assert _told(rig, "fan_trap"), rig.cortex.insights
    assert rig.cortex.executed == [BUYERS_REPAIRED]
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["sql_used"] == BUYERS_REPAIRED
    assert env["rows"] == [{"buyers": 3}]
    assert "3" in str(env["text"])
    assert "4 " not in str(env["text"])
    assert env["badge"] == UNLINKED_BADGE  # never L2_VALIDATED on an unlinked Space
    assert UNLINKED_JOIN_LINE in str(env["text"])
    assert env["ai_floor"]["join_rule"] == "unlinked"
    assert env["ai_floor"]["join_probe"] == "passed"
    assert isinstance(env["ai_floor"]["join_probe_ms"], int)
    assert "ai_floor: join_probe=passed" in _blob(env)


def test_no_unique_side_is_refused_with_the_measured_counts(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong = od._oracle(rig.lake, NO_UNIQUE_SIDE)[0]["total"]

    env = _ask(rig, monkeypatch, "What is the total order amount?", NO_UNIQUE_SIDE)

    assert rig.cortex.executed == []
    _probe_refused(env, "unverified_join:no_unique_side", str(wrong))
    assert _told(rig, "no_unique_side"), rig.cortex.insights


def test_chasm_trap_is_refused(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _ask(rig, monkeypatch, "Orders and payments by region", CHASM)

    assert rig.cortex.executed == []
    _probe_refused(env, "unverified_join:", "paid=")
    assert "chasm" in _blob(env) + str(env.get("ai_floor")), env


def test_cte_fan_out_is_refused(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """JOIN-HOLE-01's shape: a fan trap inside a CTE never passes as amber."""
    assert od._oracle(rig.lake, CTE_FAN_OUT) == [{"total": CREDIT_FANNED}]

    env = _ask(rig, monkeypatch, CREDIT_Q, CTE_FAN_OUT)

    assert rig.cortex.executed == []
    _probe_refused(env, "unverified_join:", str(CREDIT_FANNED))


def test_a_probe_that_cannot_finish_serves_nothing(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _down(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("lake unreadable during the probe")

    monkeypatch.setattr(join_probe, "connect_serving", _down)

    env = _ask(rig, monkeypatch, BUYERS_Q, BUYERS_REPAIRED)

    assert rig.cortex.executed == []
    _probe_refused(env, "unverified_join:check_unavailable", "buyers=3")


@pytest.mark.xfail(
    strict=True,
    reason=(
        "JOIN-PROBE-01 Q2 residual (dms#879): orders.rep_id values coincide with "
        "customer_id, the customer side is unique and every key matches, so the "
        "probe passes a many-to-one link and the wrong attribution is served amber. "
        "Flips when the NEEDS-YOU on the intake is answered."
    ),
)
def test_wrong_key_with_coincident_values_is_not_served(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    served = od._oracle(rig.lake, BY_REGION_WRONG_KEY)
    assert [(r["region"], int(r["total"])) for r in served] != BY_REGION_TRUE

    env = _ask(rig, monkeypatch, BY_REGION_Q, BY_REGION_WRONG_KEY)

    assert env["abstained"] is True, (env["badge"], env["rows"])


def test_one_table_read_keeps_its_badge(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    sql = f"SELECT SUM(CAST(credit_limit AS INTEGER)) AS total FROM {CUSTOMERS}"

    env = _ask(rig, monkeypatch, "What is the total credit limit?", sql)

    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["badge"] == "L2_VALIDATED"
    assert env["rows"] == [{"total": CREDIT_TRUE}]
    assert UNLINKED_JOIN_LINE not in str(env["text"])
    assert "join_probe" not in env["ai_floor"]

