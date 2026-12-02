"""VQ replay on a demo Space meets the demo join rule (DEMO-JOIN-RULE-01 follow-up, F-TBD-74).

#750 made a replayed verified query meet rule 16, but it skipped demo Spaces,
because the generate door skipped them too (F2). #779 (DEMO-JOIN-RULE-01) now
runs ``generative_ask.demo_join_reason`` on the generate door for demo Spaces.
The replay still returned None for them, so a stored fan-out join served its
wrong total at ``L0_CERTIFIED``, the strongest badge, where the generate door
abstains on the same SQL.

On the Ops demo Space, "What is the total warehouse capacity?" registered as
``SUM(l.capacity_kg) FROM locations l JOIN inventory i ...`` replayed 630,000.
The truth is 450,000: each location is counted once per stock lot it holds.

Now the replay runs the same ``demo_join_reason`` for a demo Space with no
data ontology. A fan-out join abstains ``unverified_join:<why>`` with no rows
and no figure, and the stored statement never reaches Cortex submit. A
child-to-parent join along a declared demo link and a one-table total still
serve L0. Every assertion is on the envelope from ``POST /v1/chat/ask``
(rules 10/10a).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_demo_join_rule_01 as dj


def _registered(space_id: str, question: str, sql: str) -> Any:
    def prepare(db: Path) -> None:
        from dms_executor.demo_warehouse import SERVING_DIALECT
        from dms_executor.verified_queries import register_verified_query

        register_verified_query(
            space_id=space_id, question=question, sql=sql, path=db, dialect=SERVING_DIALECT
        )

    return prepare


@pytest.mark.parametrize("space_id", [dj.OPS, dj.FINANCE])
@pytest.mark.parametrize("form", sorted(dj.FAN_OUT))
def test_a_replayed_fan_out_join_on_a_demo_space_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, form: str, space_id: str
) -> None:
    sql = dj.FAN_OUT[form]
    # The generate door would answer the truth; only the replay could serve the fan-out.
    env, db, executed = dj._ask(
        monkeypatch,
        tmp_path,
        asked=dj.CAPACITY_Q,
        planted=dj.CAPACITY_TRUE,
        space_id=space_id,
        prepare=_registered(space_id, dj.CAPACITY_Q, sql),
    )
    wrong = dj._rows(db, sql)[0]["total"]
    true = dj._rows(db, dj.CAPACITY_TRUE)[0]["total"]
    assert wrong > true, (wrong, true)
    dj._no_figure(env, float(wrong))
    assert env.get("route") != "verified_query", env.get("route")
    assert not env.get("drillthrough_token")
    assert sql not in executed, executed
    said = str(env.get("abstain_reason") or "") + " " + str(env.get("text") or "")
    assert "unverified_join" in said, said


def test_a_replayed_child_to_parent_join_on_a_declared_link_still_serves_l0(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed = dj._ask(
        monkeypatch,
        tmp_path,
        asked=dj.STOCK_Q,
        planted=dj.CAPACITY_TRUE,
        space_id=dj.OPS,
        prepare=_registered(dj.OPS, dj.STOCK_Q, dj.STOCK_BY_NAME),
    )
    truth = dj._rows(db, dj.STOCK_BY_NAME)
    assert len(truth) >= 2
    assert env["badge"] == "L0_CERTIFIED", (env["badge"], env.get("text"))
    assert env["abstained"] is False
    assert env["rows"] == truth
    assert env.get("sql_used") == dj.STOCK_BY_NAME
    assert executed == [dj.STOCK_BY_NAME]
    text = str(env.get("text") or "")
    for row in truth:
        assert str(row["name"]) in text, text


def test_a_replayed_one_table_total_still_serves_l0(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env, db, executed = dj._ask(
        monkeypatch,
        tmp_path,
        asked=dj.CAPACITY_Q,
        planted=dj.STOCK_BY_NAME,
        space_id=dj.OPS,
        prepare=_registered(dj.OPS, dj.CAPACITY_Q, dj.CAPACITY_TRUE),
    )
    truth = dj._rows(db, dj.CAPACITY_TRUE)
    assert env["badge"] == "L0_CERTIFIED", (env["badge"], env.get("text"))
    assert env["abstained"] is False
    assert env["rows"] == truth
    assert executed == [dj.CAPACITY_TRUE]
    assert "450000" in str(env.get("text") or "").replace(",", ""), env.get("text")
