"""Pay is withheld on a connected database exactly as on an uploaded file.

A verifier read a named person's pay through the in-place path, which masked
rows without their table or lineage. Asserted on the answer and on what the
model was sent (rules 10, 10a).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from fixtures.trading_company import build_trading_company_space
from test_inplace_peek_01 import _call
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

PEOPLE = [
    ("E1", "Aina Lee", "FIN", 4111),
    ("E2", "Boon Goh", "FIN", 5222),
    ("E3", "Devi Raj", "FIN", 6333),
    ("E4", "Ivy Ng", "ADMIN", 7407),
]


def _ask(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sql: str,
    said: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "src"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "hr.sqlite")
    con.execute(
        "create table payroll (emp_no text primary key, emp_nm text, dept_cd text, gross_pay int)"
    )
    con.executemany("insert into payroll values (?,?,?,?)", PEOPLE)
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_hr",
            "alias": "hr_db",
            "name": "HR",
            "kind": "sqlite",
            "database": "hr.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    seen: list[dict[str, Any]] = []
    script = [_call("run_sql", {"sql": sql})]

    def chat(messages: list[dict[str, Any]], **_kw: Any) -> dict[str, Any]:
        seen[:] = messages
        if script:
            return script.pop(0)
        return _call("return_answer", said or {"direct_answer": "See the rows.", "figures": []})

    out = run_inplace_ask(
        "what is the pay",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=chat,
    )
    env = out.get("envelope") or out
    assert_envelope_valid(env)
    return env, json.dumps(seen, default=str)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT emp_nm, gross_pay FROM hr_db.payroll WHERE emp_no = 'E4'",
        "SELECT gross_pay AS x FROM hr_db.payroll WHERE emp_no = 'E4'",
        "SELECT dept_cd, SUM(gross_pay) AS total FROM hr_db.payroll "
        "WHERE dept_cd = 'ADMIN' GROUP BY dept_cd",
    ],
)
def test_one_persons_pay_is_not_served_or_sent_to_the_model(
    rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str  # noqa: F811
) -> None:
    env, sent = _ask(rig, tmp_path, monkeypatch, sql)

    shown = json.dumps([env["text"], env["rows"], env.get("chart"), env.get("values")], default=str)
    assert "7407" not in shown.replace(",", ""), shown
    assert "7407" not in sent
    assert "DMSMASK_pay_" in shown or env["abstained"] is True
    if env["abstained"] is False:
        named = {str(k).replace("_", " ") for r in env["rows"] for k, v in r.items()
                 if str(v).startswith("DMSMASK_pay_")}
        assert f"Not shown because pay is private: {', '.join(sorted(named))}." in env["text"]


def test_a_total_over_three_people_is_still_answered(
    rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    sql = "SELECT SUM(gross_pay) AS total FROM hr_db.payroll"
    env, _sent = _ask(rig, tmp_path, monkeypatch, sql)

    assert env["abstained"] is False, env["text"]
    assert env["rows"] == [{"total": 23073}]
    assert "pay is private" not in env["text"]


def test_a_refused_answer_about_pay_says_that_pay_is_private(
    rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """It said the answer named a figure that is not in the result. The reader had asked for one."""
    sql = "SELECT gross_pay FROM hr_db.payroll WHERE emp_nm = 'Ivy Ng'"
    said = {"direct_answer": "Her pay is 9999.", "figures": []}
    env, _sent = _ask(rig, tmp_path, monkeypatch, sql, said)

    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["text"].startswith("Not shown because pay is private: gross pay.")
    assert "9999" not in env["text"] and "7407" not in env["text"]
