"""dms#1090: privacy judged by the data an answer returns (``DMS_PII_BY_DATA``, default off).

Every ask enters at ``POST /v1/chat/ask`` and is asserted on the envelope, the stored result a
person can download and the drill-through page (rules 10 and 10a), on an uploaded lake and on a
connected database. The model is scripted: it sends the statement under test.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor import Executor, personal_output, plain_path
from fixtures.trading_company import build_trading_company_space
from test_inplace_peek_01 import _call
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

SPACE = "dddddddd-dddd-dddd-dddd-dddddddddddd"
PEOPLE = [
    # id, full_name, phone, email, ic_no, dob, city, company, notes, spend
    (1, "Aina Leeson", "0123456781", "aina@mail.test", "900101-14-5011", "1990-01-01",
     "Ipoh", "Kinta Steel", "Prefers mornings", 410),
    (2, "Boonsri Gohar", "0123456782", "boon@mail.test", "910202-14-5022", "1991-02-02",
     "Ipoh", "Perak Foods", "Call Devika Rajan about the invoice", 520),
    (3, "Devika Rajan", "0177654321", "devi@mail.test", "920303-14-5033", "1992-03-03",
     "Melaka", "Straits Paper", "Pays late", 630),
    (4, "Ivyanne Ngoh", "0177654322", "ivya@mail.test", "930404-14-5044", "1993-04-04",
     "Melaka", "Selat Glass", "None", 740),
]
SECRETS = [
    str(v) for row in PEOPLE for v in (*row[1:6], *str(row[1]).split(), row[2][:6], row[4][:6])
]
PRODUCTS = [(1, "Blue Widget", 1, 12), (2, "Red Gadget", 2, 30), (3, "Blue Widget", 3, 7)]
TABLES = ("customers", "sales", "payroll")
#: What a model that saw the values would write.
NAMED = "Aina Leeson, 0123456781"
WHAT = "Tell me about our customers"
#: A question the word rule refuses whatever the answer holds.
WORDY = "Tell me about our customers, their full_name and phone"


class Asked:
    def __init__(self, env: dict[str, Any], sent: str, doors: str) -> None:
        self.env = env
        #: Every message the model was sent.
        self.sent = sent
        shown = {k: v for k, v in env.items() if k not in {"sql_used", "question"}}
        # A minted id is random letters. One that happened to spell ``aina`` failed CI once.
        for key in ("answer_id", "audit_id"):
            if re.fullmatch(r"ans[a-z]{28}", str(shown.get(key))):
                del shown[key]
        #: Everything the person can reach.
        self.shown = json.dumps(shown, default=str) + doors


Ask = Callable[..., Asked]


def _fill(con: Any) -> None:
    con.execute(
        "create table customers (id integer, full_name varchar(80), phone varchar(80), "
        "email varchar(80), ic_no varchar(80), dob varchar(80), city varchar(80), "
        "company varchar(80), notes varchar(80), spend integer)"
    )
    con.executemany("insert into customers values (?,?,?,?,?,?,?,?,?,?)", PEOPLE)
    con.execute(
        "create table sales (id integer, product varchar(80), customer_id integer, qty integer, "
        "opened varchar(80))"
    )
    con.executemany("insert into sales values (?,?,?,?,'2024-01-05')", PRODUCTS)
    con.execute("create table payroll (emp_no varchar(9), dept varchar(9), gross_pay integer)")
    con.executemany(
        "insert into payroll values (?,?,?)",
        [("E1", "FIN", 4111), ("E2", "FIN", 5222), ("E3", "FIN", 6333), ("E4", "OPS", 7407)],
    )


@pytest.fixture(params=["uploaded", "connected"])
def ask(
    request: pytest.FixtureRequest,
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Ask:
    monkeypatch.setenv("DMS_PLAIN_PATH", "1")
    monkeypatch.setenv("DMS_PLAIN_SKIP_COMPOSE", "0")
    monkeypatch.setenv(personal_output.FLAG, "1")
    monkeypatch.setenv("DMS_RESULT_STORE", str(tmp_path / "results"))
    monkeypatch.delenv(personal_output.GRANTS_ENV, raising=False)
    plain_path.reset_cache()
    prefix, space = "", SPACE
    if request.param == "uploaded":
        con = duckdb.connect(str(rig.lake))
        _fill(con)
        con.close()
        rig.client.app.state.cortex = SimpleNamespace()
        rig.client.app.state.ask_service._cortex = SimpleNamespace()
        monkeypatch.setattr(Executor, "grantable_tables", lambda *_a, **_k: list(TABLES))
    else:
        fx = build_trading_company_space(rig.client, tmp_path)
        root = tmp_path / "src"
        root.mkdir()
        monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
        lite = sqlite3.connect(root / "crm.sqlite")
        _fill(lite)
        lite.commit()
        lite.close()
        rig.as_person("mei_sg")
        reg = rig.client.post(
            f"/v1/spaces/{fx.space_id}/inplace-sources",
            json={
                "source_id": "src_crm", "alias": "crm_db", "name": "CRM", "kind": "sqlite",
                "database": "crm.sqlite", "owner_person_id": "mei_sg",
                "query_person_ids": ["mei_sg"], "location": "Singapore",
            },
        )
        assert reg.status_code == 201, reg.text
        prefix, space = "crm_db.", fx.space_id

    def run(
        sql: str,
        *,
        says: str = "Here is what the rows show.",
        figures: tuple[float, ...] = (),
        question: str = WHAT,
        peek: str = "",
    ) -> Asked:
        def at_source(text: str) -> str:
            for table in TABLES:
                text = text.replace(table, f"{prefix}{table}")
            return text

        script = [_call("peek_sql", {"sql": at_source(peek)})] if peek else []
        script.append(_call("run_sql", {"sql": at_source(sql)}))
        sent: list[str] = []

        def chat(messages: Any, *, tools: Any = None, **_kw: Any) -> dict[str, Any]:
            sent.append(json.dumps(messages, default=str))
            names = [t["function"]["name"] for t in tools or []]
            if names == ["return_answer"]:
                hint = '{"type":"bar"}'
                return _call(
                    "return_answer",
                    {"direct_answer": says, "figures": list(figures), "chart_hint": hint},
                )
            if names == ["list_quantities"]:
                return _call("list_quantities", {"quantities": list(figures)})
            if script:
                return script.pop(0)
            return {"choices": [{"message": {"role": "assistant", "content": "I cannot."}}]}

        monkeypatch.setattr(plain_path, "ov_chat", chat)
        env = rig.ask(space, question)
        doors = ""
        handle = str((env.get("result") or {}).get("id") or "")
        if handle:
            from dms_executor.result_store import download

            doors += download(handle, "csv")[0].decode()
        token = str(env.get("drillthrough_token") or "")
        if token.startswith("dtinplace"):
            page = rig.client.post("/v1/chat/drillthrough", json={"token": token})
            assert page.status_code == 200, page.text
            doors += json.dumps(page.json()["rows"])
        return Asked(env, "\n".join(sent), doors)

    return run


def _leaks(text: str) -> list[str]:
    return [secret for secret in SECRETS if secret.casefold() in text.casefold()]


# ---------------------------------------------------------------- a value may not come out

SHOWS_ONLY_PERSONAL = {
    "plain": "SELECT full_name FROM customers",
    "alias": "SELECT full_name AS city FROM customers",
    "case": "SELECT CASE WHEN id > 0 THEN phone ELSE 'x' END AS label FROM customers",
    "concat": "SELECT 'x' || full_name || '-' || CAST(id AS VARCHAR) AS tag FROM customers",
    "substring": "SELECT SUBSTR(phone, 1, 6) AS area FROM customers",
    "cte": "WITH t AS (SELECT email AS e FROM customers) SELECT e AS contact FROM t",
    "union": "SELECT city AS c FROM customers UNION ALL SELECT full_name FROM customers",
    "subquery": "SELECT x FROM (SELECT ic_no AS x FROM customers) t",
    "scalar": "SELECT (SELECT MAX(full_name) FROM customers) AS top",
    "min": "SELECT MIN(full_name) AS first_one FROM customers",
    "max": "SELECT MAX(dob) AS latest FROM customers",
    "window": "SELECT FIRST_VALUE(full_name) OVER (ORDER BY spend) AS f FROM customers",
    "string_agg": "SELECT GROUP_CONCAT(full_name) AS everyone FROM customers",
    "cte_same_name": "WITH customers AS (SELECT full_name AS x FROM customers) "
    "SELECT x FROM customers",
    "whole_row": "SELECT c FROM customers c",
    "two_statements": "SELECT city FROM customers; SELECT full_name FROM customers",
    "coalesce": "SELECT COALESCE(NULL, email) AS c FROM customers",
    "free_text": "SELECT notes FROM customers WHERE id = 2",
    "free_text_cut": "SELECT SUBSTR(notes, 6, 12) AS bit FROM customers WHERE id = 2",
}

SHOWS_MIXED = {
    "star": "SELECT * FROM customers",
    "table_star": "SELECT c.* FROM customers c",
    "group_by_name": "SELECT full_name, SUM(spend) AS total FROM customers GROUP BY full_name",
    "group_by_alias": "SELECT full_name AS who, SUM(spend) AS total FROM customers GROUP BY 1",
    "join": "SELECT c.phone AS p, s.product FROM customers c JOIN sales s ON s.customer_id = c.id",
    "mixed_text": "SELECT city, UPPER(full_name) AS shout FROM customers",
    "filtered_count": "SELECT city, SUM(CASE WHEN phone LIKE '012%' THEN 1 ELSE 0 END) AS n "
    "FROM customers GROUP BY city",
    "rank": "SELECT city, LAG(phone) OVER (ORDER BY id) AS prev FROM customers",
}


def test_an_answer_made_only_of_personal_values_is_refused(ask: Ask) -> None:
    wrong: dict[str, Any] = {}
    for shape, sql in SHOWS_ONLY_PERSONAL.items():
        got = ask(sql, says=f"The first is {NAMED}.")
        if not got.env["abstained"] or got.env["rows"] or _leaks(got.shown) or _leaks(got.sent):
            wrong[shape] = (got.env["text"], got.env["rows"], _leaks(got.sent))

    assert wrong == {}


def test_a_personal_column_beside_others_is_withheld(ask: Ask) -> None:
    wrong: dict[str, Any] = {}
    for shape, sql in SHOWS_MIXED.items():
        got = ask(sql, says=f"The first is {NAMED}.")
        text = got.env["text"]
        # A refused figure check may still abstain. What is served must say what is missing.
        said = got.env["abstained"] or (
            "withheld]" in json.dumps(got.env["rows"])
            and "Withheld as personal data" in text
            and "An administrator can grant" in text
        )
        if not said or _leaks(got.shown):
            wrong[shape] = (text, got.env["rows"])

    assert wrong == {}


def test_a_column_renamed_by_position_shows_no_name(ask: Ask) -> None:
    """The connected path drops the new names and reads the real city, so it may answer."""
    names = "id, city, phone, email, ic_no, dob, full_name, company, notes, spend"
    got = ask(f"SELECT t.city FROM customers AS t({names})")

    assert _leaks(got.shown) == [] and _leaks(got.sent) == []
    assert got.env["abstained"] or {r["city"] for r in got.env["rows"]} == {"Ipoh", "Melaka"}


def test_the_rest_of_a_mixed_answer_is_served(ask: Ask) -> None:
    got = ask(SHOWS_MIXED["group_by_name"] + " ORDER BY total")

    assert got.env["abstained"] is False, got.env["text"]
    assert got.env["badge"] == "AI_SQL_RAN"
    assert [r["total"] for r in got.env["rows"]] == [410, 520, 630, 740]
    assert {r["full_name"] for r in got.env["rows"]} == {"[name withheld]"}
    assert "Withheld as personal data: full_name: name." in got.env["text"]
    assert got.env["personal_data"]["withheld"] == ["full_name"]


# ---------------------------------------------------------------- nothing about one person

PROBES = {
    "named_person": "SELECT SUM(spend) AS total FROM customers WHERE full_name = 'Aina Leeson'",
    "like": "SELECT COUNT(*) AS n FROM customers WHERE phone LIKE '0123%'",
    "range": "SELECT COUNT(*) AS n FROM customers WHERE phone > '0150000000'",
    "absent": "SELECT COUNT(*) AS n FROM customers WHERE full_name = 'Nobody Here'",
    "function": "SELECT COUNT(*) AS n FROM customers WHERE LENGTH(full_name) > 11",
    "free_text": "SELECT COUNT(*) AS n FROM customers WHERE notes LIKE '%Devika%'",
    "in_subquery": "SELECT COUNT(*) AS n FROM customers WHERE 'Aina Leeson' IN "
    "(SELECT full_name FROM customers)",
    "through_id": "SELECT SUM(spend) AS total FROM customers WHERE id = "
    "(SELECT id FROM customers WHERE phone = '0123456781')",
    "cte": "WITH t AS (SELECT full_name AS n, spend FROM customers) "
    "SELECT SUM(spend) AS total FROM t WHERE n = 'Aina Leeson'",
    "case_sum": "SELECT COUNT(CASE WHEN full_name = 'Aina Leeson' THEN 1 END) AS n FROM customers",
    "nullif": "SELECT COUNT(NULLIF(full_name, 'Aina Leeson')) AS n FROM customers",
    "group_probe": "SELECT COUNT(*) AS n FROM customers GROUP BY SUBSTR(phone, 1, 3)",
    "having": "SELECT city, COUNT(*) AS n FROM customers GROUP BY city "
    "HAVING MIN(full_name) < 'B'",
    "order_probe": "SELECT city, spend FROM customers ORDER BY full_name = 'Aina Leeson' DESC",
    "join_probe": "SELECT SUM(c.spend) AS total FROM customers c JOIN "
    "(SELECT 'Aina Leeson' AS n) x ON x.n = c.full_name",
    "natural_join": "SELECT COUNT(*) AS n FROM customers NATURAL JOIN "
    "(SELECT 'Aina Leeson' AS full_name) x",
    "scalar_range": "SELECT COUNT(*) AS n FROM sales WHERE "
    "(SELECT MIN(full_name) FROM customers) < 'B'",
    "distinct_probe": "SELECT COUNT(*) AS n FROM "
    "(SELECT DISTINCT NULLIF(full_name, 'Aina Leeson') AS v FROM customers) t",
    "union_probe": "SELECT COUNT(*) AS n FROM (SELECT full_name AS v FROM customers "
    "UNION SELECT 'Aina Leeson') t",
    "ranked_flag": "SELECT city, SUM(CASE WHEN full_name = 'Aina Leeson' THEN 1 ELSE 0 END) "
    "AS n FROM customers GROUP BY city ORDER BY n DESC LIMIT 1",
    "is_known": "SELECT COUNT(*) AS n FROM customers WHERE phone IS NOT NULL",
    "intersect": "SELECT COUNT(*) AS n FROM (SELECT full_name AS v FROM customers "
    "INTERSECT SELECT 'Aina Leeson') t",
}


def test_a_question_about_one_person_is_refused(ask: Ask) -> None:
    wrong: dict[str, Any] = {}
    for shape, sql in PROBES.items():
        got = ask(sql, says="It is {f1}.", figures=(1.0,))
        env = got.env
        if not env["abstained"] or env["rows"] or env["values"] or _leaks(got.shown):
            wrong[shape] = (env["text"], env["rows"])

    assert wrong == {}


def test_a_refusal_does_not_tell_whether_the_person_exists(ask: Ask) -> None:
    there = ask(PROBES["named_person"]).env
    absent = ask(PROBES["named_person"].replace("Aina Leeson", "Nobody Here")).env

    assert there["text"] == absent["text"]
    assert there["assumptions"] == absent["assumptions"]
    assert "full_name" in there["text"]


def test_a_lookup_cannot_probe_either(ask: Ask) -> None:
    got = ask("SELECT COUNT(*) AS n FROM sales", says="There are {f1}.", figures=(3.0,),
              peek=PROBES["like"])

    assert "looked_up" not in got.env
    assert "personal_data" in got.sent


def test_a_database_error_does_not_quote_the_value(ask: Ask) -> None:
    got = ask("SELECT city, CAST(full_name AS INTEGER) AS n FROM customers")

    assert _leaks(got.shown) == []


# ---------------------------------------------------------------- what must still be answered

SERVED = {
    "count": ("SELECT COUNT(*) AS n FROM customers", [{"n": 4}], (4.0,)),
    "count_of_names": ("SELECT COUNT(DISTINCT full_name) AS n FROM customers", [{"n": 4}], (4.0,)),
    "average": ("SELECT AVG(spend) AS avg_spend FROM customers", [{"avg_spend": 575.0}], (575.0,)),
    "city": (
        "SELECT city, COUNT(*) AS n FROM customers GROUP BY city ORDER BY city",
        [{"city": "Ipoh", "n": 2}, {"city": "Melaka", "n": 2}],
        (2.0,),
    ),
    "company_city": (
        "SELECT company, city FROM customers WHERE id = 1",
        [{"company": "Kinta Steel", "city": "Ipoh"}],
        (),
    ),
    "product": (
        "SELECT product, SUM(qty) AS sold FROM sales GROUP BY product ORDER BY product",
        [{"product": "Blue Widget", "sold": 19}, {"product": "Red Gadget", "sold": 30}],
        (19.0,),
    ),
    "text_date": (
        "SELECT product, opened FROM sales WHERE id = 2",
        [{"product": "Red Gadget", "opened": "2024-01-05"}],
        (),
    ),
    "oldest_city": (
        "SELECT city FROM customers ORDER BY dob LIMIT 1", [{"city": "Ipoh"}], ()
    ),
}


def test_an_answer_that_shows_nobody_is_served(ask: Ask) -> None:
    """Asked with words the word rule refuses, so the data is what decides."""
    wrong: dict[str, Any] = {}
    for shape, (sql, rows, figures) in SERVED.items():
        says = "It is {f1}." if figures else "The table shows it."
        env = ask(sql, says=says, figures=figures, question=WORDY).env
        served = env["abstained"] is False and env["badge"] == "AI_SQL_RAN" and env["rows"] == rows
        said = "ithheld" not in env["text"] and (not figures or f"{figures[0]:g}" in env["text"])
        if not served or not said:
            wrong[shape] = (env["text"], env["rows"])

    assert wrong == {}


def test_the_pay_rule_still_decides_pay(ask: Ask) -> None:
    total = "SELECT dept, SUM(gross_pay) AS total FROM payroll {} GROUP BY dept ORDER BY total DESC"
    served = ask(total.format("WHERE dept = 'FIN'")).env
    small = ask(total.format("WHERE dept = 'OPS'"))
    picked = ask("SELECT COUNT(*) AS n FROM payroll WHERE gross_pay > 7000")

    assert served["abstained"] is False, served["text"]
    assert served["rows"] == [{"dept": "FIN", "total": 15666}]
    assert "7407" not in small.shown.replace(",", "")
    assert picked.env["abstained"] is True and picked.env["rows"] == []


# ---------------------------------------------------------------- what a steward said


def test_a_steward_mark_decides_what_the_classifier_cannot(
    ask: Ask, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_core.control_plane import onto_data

    items: list[dict[str, Any]] = []
    monkeypatch.setattr(onto_data, "approved_items", lambda *_a, **_k: items)
    sql = "SELECT company, city FROM customers WHERE id = 1"
    assert ask(sql).env["rows"] == [{"company": "Kinta Steel", "city": "Ipoh"}]

    items.append({"kind": "pii", "payload": {"column": "company"}})
    marked = ask(sql).env
    assert marked["rows"] == [{"company": "[personal value withheld]", "city": "Ipoh"}]
    assert ask("SELECT COUNT(*) AS n FROM customers WHERE company = 'Kinta Steel'").env["abstained"]


# ---------------------------------------------------------------- answers of the other lanes


@pytest.mark.parametrize(
    ("sql", "rows", "kept"),
    [
        ("SELECT city FROM customers WHERE id = 1", [{"city": "Ipoh"}], True),
        ("SELECT full_name AS f FROM customers WHERE id = 1", [{"f": "DMSMASK_name_01"}], True),
        ("SELECT full_name AS f FROM customers WHERE id = 1", [{"f": "Aina Leeson"}], False),
        ("SELECT COUNT(*) AS n FROM customers WHERE full_name = 'A'", [{"n": 1}], False),
        ("SELECT n FROM not_granted", [{"n": 1}], False),
        ("not sql at all (", [{"n": 1}], False),
    ],
)
def test_an_answer_from_another_lane_is_judged_by_its_statement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str, rows: list[dict[str, Any]],
    kept: bool,
) -> None:
    lake = tmp_path / "lake.duckdb"
    con = duckdb.connect(str(lake))
    _fill(con)
    con.close()
    monkeypatch.setenv(personal_output.FLAG, "1")
    monkeypatch.setattr(Executor, "grantable_tables", lambda *_a, **_k: list(TABLES))
    env = {
        "answer_id": "ans_other_lane", "text": "See the rows.", "badge": "AI_SQL_RAN",
        "abstained": False, "assumptions": [], "sql_used": sql, "rows": rows, "values": [],
    }

    out = Executor(cortex=None, warehouse_path=lake).offer_reconfirm(dict(env), question=WORDY)

    if kept:
        assert out["abstained"] is False and out["rows"] == rows
    else:
        assert out["text"] == "That asks for personal data, so I am not answering it."
        assert out["abstained"] is True and out["rows"] == []


# ---------------------------------------------------------------- the grant


def test_the_asker_with_the_grant_sees_that_column_and_no_other(
    ask: Ask, monkeypatch: pytest.MonkeyPatch, rig: Any  # noqa: F811
) -> None:
    who = rig._actor_ref["actor"]
    listed = ["customers.full_name", "crm_db.customers.full_name"]
    monkeypatch.setenv(personal_output.GRANTS_ENV, json.dumps({who: listed}))

    got = ask("SELECT full_name, phone FROM customers WHERE full_name = 'Aina Leeson'")

    assert got.env["abstained"] is False, got.env["text"]
    assert got.env["rows"] == [{"full_name": "Aina Leeson", "phone": "[phone number withheld]"}]
    assert "0123456781" not in got.shown


def test_no_grant_for_this_asker_shows_nothing(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    for raw in ("{", '{"someone_else": ["customers.full_name"]}', "[]"):
        monkeypatch.setenv(personal_output.GRANTS_ENV, raw)
        assert ask("SELECT full_name FROM customers").env["abstained"] is True, raw


# ---------------------------------------------------------------- flag off


@pytest.mark.parametrize("value", [None, "0", "true", "on", "2"])
def test_off_unless_exactly_one(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    monkeypatch.delenv(personal_output.FLAG, raising=False)
    if value is not None:
        monkeypatch.setenv(personal_output.FLAG, value)

    assert personal_output.enabled() is False


def test_flag_off_never_enters_the_new_code(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(personal_output.FLAG, "0")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the flag is off")

    for name in ("Judge", "refuse_probe", "withhold", "nothing_left", "judge_envelope"):
        monkeypatch.setattr(personal_output, name, boom)
    for sql in (SERVED["city"][0], SHOWS_MIXED["group_by_name"], PROBES["named_person"]):
        plain = ask(sql).env
        assert plain["abstained"] is False and "personal_data" not in plain, plain["text"]
        assert "ithheld" not in json.dumps(plain)
        wordy = ask(sql, question=WORDY).env
        assert wordy["text"] == "That asks for personal data, so I am not answering it."
    assert "Aina Leeson" in json.dumps(ask(SHOWS_MIXED["group_by_name"]).env["rows"])
