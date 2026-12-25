"""UNANSWERABLE-01 (dms#1088): a number that answers another question is never served bare.

"What is our employee churn rate?" was served as "The result is 9." The model's SQL
counted employees, and its own column alias said the count was not a churn rate. The
served sentence dropped the alias, and every gate passed: 9 does trace to a row.

Now the model declares, on ``run_sql`` and on ``return_answer``, whether the result is
what the person asked for. A declared no is never served as a figure: the person reads
that the data does not hold it, and the closest question that can be answered. A lone
figure is worded with what it measures. No question word is read (DR-0012).

The model is scripted, so this proves the harness, not that a live model declares
honestly. Asserted on the POST /v1/chat/ask envelope, its text and its rows (rules
10, 10a), on an uploaded Space and on a connected database.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor import inplace_ask, plain_path
from dms_executor.envelope import assert_envelope_valid
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

# The in-place module binds the model door by name when it is imported. Imported first
# while a test has that door patched, it would keep the test's model for good.
assert inplace_ask._guarded_ov is plain_path._guarded_ov

_TABLES = {
    "employees": ("employee_id INTEGER, title VARCHAR, hire_date VARCHAR", 9),
    "products": ("product_id INTEGER, product_name VARCHAR, discontinued INTEGER", 12),
    "orders": ("order_id INTEGER, ship_country VARCHAR, freight DOUBLE", 6),
}
_ROWS: dict[str, list[tuple[Any, ...]]] = {
    "employees": [(n, "Sales Representative", f"199{n % 5}-05-01") for n in range(1, 10)],
    "products": [(n, f"Product {chr(64 + n)}", 1 if n <= 8 else 0) for n in range(1, 13)],
    "orders": [
        (1, "France", 10.0),
        (2, "France", 20.0),
        (3, "France", 30.0),
        (4, "Germany", 40.0),
        (5, "Germany", 50.0),
        (6, "Brazil", 90.0),
    ],
}
_CHURN = "What is our employee churn rate?"
_CHURN_SQL = "SELECT COUNT(*) AS employees_on_record_not_churn_rate FROM {employees}"
_NOT_HELD = "The granted data does not hold what this question asks for."

#: question, SQL the model wrote anyway, what it measures, what it tells the person,
#: the closest question. Five shapes: count, average, one row of two figures, a
#: grouped list, a list of names.
UNANSWERABLE = [
    (
        _CHURN,
        _CHURN_SQL,
        "employees on record",
        "The data has no leaving dates, so churn cannot be worked out.",
        "How many employees are on record?",
    ),
    (
        "What is the average salary of our staff?",
        "SELECT AVG(freight) AS average_freight FROM {orders}",
        "average freight per order",
        "The data does not record what staff are paid.",
        "What is the average freight per order?",
    ),
    (
        "What were our gross and net profit margins?",
        "SELECT SUM(freight) AS total_freight, COUNT(*) AS orders FROM {orders}",
        "total freight and number of orders",
        "The data holds no costs, so a margin cannot be worked out.",
        "What is the total freight on all orders?",
    ),
    (
        "How satisfied are customers in each country?",
        "SELECT ship_country, COUNT(*) AS orders FROM {orders} GROUP BY ship_country",
        "number of orders per country",
        "The data holds no ratings or feedback from customers.",
        "How many orders went to each country?",
    ),
    (
        "Which products are most viewed on the website?",
        "SELECT product_name FROM {products} WHERE discontinued = 0 ORDER BY product_name",
        "products still on sale",
        "The data holds no website visits.",
        "Which products are still on sale?",
    ),
]

#: question, SQL, what it measures, what the text must state, the first row.
ANSWERABLE = [
    (
        "How many products are discontinued?",
        "SELECT COUNT(*) AS discontinued_products FROM {products} WHERE discontinued = 1",
        "number of discontinued products",
        "Number of discontinued products: 8.",
        {"discontinued_products": 8},
    ),
    (
        "What is the headcount?",
        "SELECT COUNT(*) AS headcount FROM {employees}",
        "employees on record",
        "Employees on record: 9.",
        {"headcount": 9},
    ),
    (
        "What is the average freight?",
        "SELECT AVG(freight) AS avg_freight FROM {orders}",
        "average freight per order",
        "Average freight per order: 40.",
        {"avg_freight": 40.0},
    ),
    (
        "What is total freight for Germany?",
        "SELECT SUM(freight) AS s FROM {orders} WHERE ship_country = 'Germany'",
        "total freight on orders shipped to Germany",
        "Total freight on orders shipped to Germany: 90.",
        {"s": 90.0},
    ),
]


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    call = {
        "id": f"c_{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return {
        "choices": [
            {
                "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                "finish_reason": "tool_calls",
            }
        ]
    }


class _Model:
    """Plays the scripted replies in order; the last one repeats."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.offered: list[dict[str, dict[str, Any]]] = []
        self.seen: list[str] = []

    def reply(self, messages: Any, tools: Any) -> dict[str, Any]:
        self.offered.append({t["function"]["name"]: t["function"] for t in tools or []})
        self.seen.append(json.dumps(messages, default=str))
        if len(self.replies) > 1:
            return self.replies.pop(0)
        return self.replies[0]

    def __call__(self, messages: Any, *, tools: Any = None, timeout: float = 0) -> dict[str, Any]:
        return self.reply(messages, tools)


Ask = Callable[..., dict[str, Any]]


@pytest.fixture(params=["uploaded", "connected"])
def ask(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Ask, dict[str, str]]:
    """``ask(question, model)`` and the name each table goes by on this path."""
    monkeypatch.setenv(plain_path.SKIP_COMPOSE_ENV, "1")
    if request.param == "uploaded":
        return _uploaded(tmp_path, monkeypatch), {t: f"bronze.{t}" for t in _TABLES}
    return (
        _connected(request, tmp_path, monkeypatch),
        {t: f"northwind.{t}" for t in _TABLES},
    )


def _uploaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Ask:
    from dms_api import deps
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from dms_executor import Executor
    from fastapi.testclient import TestClient

    db = tmp_path / "northwind.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    for name, (columns, _count) in _TABLES.items():
        con.execute(f"CREATE TABLE bronze.{name} ({columns})")
        marks = ", ".join("?" for _ in columns.split(","))
        con.executemany(f"INSERT INTO bronze.{name} VALUES ({marks})", _ROWS[name])
    con.close()
    plain_path.reset_cache()
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    get_settings.cache_clear()
    monkeypatch.setattr(
        "dms_api.routes.chat.compliance_gate",
        lambda **_kwargs: SimpleNamespace(allowed=True, reason="allowed"),
    )
    executor = Executor(warehouse_path=db, dialect="duckdb")
    grants = [f"bronze.{name}" for name in _TABLES]
    executor.grantable_tables = lambda space_id=None: grants  # type: ignore[method-assign]
    executor._cortex = SimpleNamespace()
    executor._ledger_verified_query = lambda **_kwargs: None  # type: ignore[method-assign]
    app = create_app()
    app.dependency_overrides[deps.get_ask_service] = lambda: executor
    app.dependency_overrides[deps.get_cortex_client] = lambda: executor._cortex
    client = TestClient(app)

    def run(question: str, model: _Model) -> dict[str, Any]:
        monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
        resp = client.post("/v1/chat/ask", json={"question": question, "session_id": "ses_1088"})
        assert resp.status_code == 200, resp.text
        env = resp.json()
        assert_envelope_valid(env)
        return dict(env)

    return run


def _connected(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Ask:
    app = request.getfixturevalue("rig")
    server = request.getfixturevalue("shim")
    space = build_trading_company_space(app.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "northwind.sqlite")
    for name, (columns, _count) in _TABLES.items():
        con.execute(f"CREATE TABLE {name} ({columns})")
        marks = ", ".join("?" for _ in columns.split(","))
        con.executemany(f"INSERT INTO {name} VALUES ({marks})", _ROWS[name])
    con.commit()
    con.close()
    app.as_person("mei_sg")
    reg = app.client.post(
        f"/v1/spaces/{space.space_id}/inplace-sources",
        json={
            "source_id": "src_northwind",
            "alias": "northwind",
            "name": "Northwind",
            "kind": "sqlite",
            "database": "northwind.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text

    def run(question: str, model: _Model) -> dict[str, Any]:
        server.responder = lambda body, _turn: model.reply(body["messages"], body.get("tools"))
        return dict(app.ask(space.space_id, question))

    return run


def _sql(
    names: dict[str, str],
    sql: str,
    measures: str | None = None,
    answers: bool | None = None,
    sentence: str = "",
) -> dict[str, Any]:
    args: dict[str, Any] = {"sql": sql.format(**names)}
    if measures is not None:
        args["measures"] = measures
    if answers is not None:
        args["answers_question"] = answers
        args["sentence"] = sentence
    return _call("run_sql", args)


def _not_held(message: str, closest: str) -> dict[str, Any]:
    return _call(
        "ask_person",
        {"why": "not_in_data", "message": message, "readings": [], "closest_question": closest},
    )


def _assert_declined(env: dict[str, Any]) -> None:
    assert env["abstained"] is True, env["text"]
    assert env["badge"] != "AI_SQL_RAN"
    assert env["rows"] == [] and env["values"] == []
    assert not env.get("sql_used")
    assert "The result is" not in env["text"]
    assert not any(ch.isdigit() for ch in env["text"]), env["text"]


# ------------------------------------------------------------ the ticket's own output
@pytest.mark.parametrize("skip", ["1", "0"])
def test_the_reported_reply_is_not_served_as_a_bare_number(
    ask: tuple[Ask, dict[str, str]], skip: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model output from the ticket: SQL only, nothing declared, no usable wording."""
    run, names = ask
    monkeypatch.setenv(plain_path.SKIP_COMPOSE_ENV, skip)
    blank = _call("return_answer", {"direct_answer": "Here are the query results", "figures": []})
    env = run(_CHURN, _Model(_sql(names, _CHURN_SQL), blank))
    assert "The result is" not in env["text"]
    assert "Employees on record not churn rate: 9." in env["text"], env["text"]
    assert env["rows"] == [{"employees_on_record_not_churn_rate": 9}]


def test_an_undeclared_lone_figure_goes_back_to_the_model_which_can_say_no(
    ask: tuple[Ask, dict[str, str]],
) -> None:
    run, names = ask
    said = {
        "answers_question": False,
        "direct_answer": "The data has no leaving dates, so churn cannot be worked out.",
        "figures": [],
    }
    env = run(_CHURN, _Model(_sql(names, _CHURN_SQL), _call("return_answer", said)))
    _assert_declined(env)
    assert "no leaving dates" in env["text"]


def test_a_question_is_not_restated_around_a_figure_nobody_said_answers_it(
    ask: tuple[Ask, dict[str, str]],
) -> None:
    run, names = ask
    blank = _call("return_answer", {"direct_answer": "Here are the query results", "figures": []})
    env = run("How many employees left last year?", _Model(_sql(names, _CHURN_SQL), blank))
    assert "9 employees left" not in env["text"]
    assert "Employees on record not churn rate: 9." in env["text"], env["text"]


# ------------------------------------------------------------ a declared no
@pytest.mark.parametrize("case", UNANSWERABLE, ids=lambda c: c[2])
def test_a_declared_no_is_told_with_the_closest_question(
    ask: tuple[Ask, dict[str, str]], case: tuple[str, str, str, str, str]
) -> None:
    question, sql, measures, message, closest = case
    run, names = ask
    model = _Model(_sql(names, sql, measures, False), _not_held(message, closest))
    env = run(question, model)
    _assert_declined(env)
    assert message in env["text"]
    assert closest in env["text"]
    assert env["reconfirm"]["suggested_question"] == closest
    assert env["plain_executes"] == 0, "a statement declared not to answer is not run"


@pytest.mark.parametrize("case", UNANSWERABLE, ids=lambda c: c[2])
def test_a_model_that_keeps_sending_the_same_query_cannot_get_it_served(
    ask: tuple[Ask, dict[str, str]], case: tuple[str, str, str, str, str]
) -> None:
    """Refused once, it sends the same SQL and now claims that it answers."""
    question, sql, measures, _message, _closest = case
    run, names = ask
    model = _Model(_sql(names, sql, measures, False), _sql(names, sql, measures, True))
    env = run(question, model)
    _assert_declined(env)
    assert _NOT_HELD in env["text"]
    assert measures in env["text"]


@pytest.mark.parametrize("case", UNANSWERABLE, ids=lambda c: c[2])
def test_a_no_declared_after_the_rows_came_back_serves_no_figure(
    ask: tuple[Ask, dict[str, str]],
    case: tuple[str, str, str, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    question, sql, measures, message, _closest = case
    run, names = ask
    monkeypatch.setenv(plain_path.SKIP_COMPOSE_ENV, "0")
    said = {"answers_question": False, "direct_answer": message, "figures": []}
    env = run(question, _Model(_sql(names, sql, measures, True), _call("return_answer", said)))
    _assert_declined(env)
    assert message in env["text"]


def test_a_no_with_a_figure_in_its_wording_does_not_leak_the_figure(
    ask: tuple[Ask, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, names = ask
    monkeypatch.setenv(plain_path.SKIP_COMPOSE_ENV, "0")
    said = {"answers_question": False, "direct_answer": "Churn is {f1}, or nine.", "figures": [9]}
    first = _sql(names, _CHURN_SQL, "employees on record", True)
    env = run(_CHURN, _Model(first, _call("return_answer", said)))
    _assert_declined(env)
    assert "nine" not in env["text"]
    assert _NOT_HELD in env["text"] and "employees on record" in env["text"]


def test_a_closest_question_may_not_carry_a_figure_no_query_gave(
    ask: tuple[Ask, dict[str, str]],
) -> None:
    run, names = ask
    model = _Model(
        _sql(names, _CHURN_SQL, "employees on record", False),
        _not_held("The data has no leaving dates.", "Who are the 9 employees on record?"),
    )
    env = run(_CHURN, model)
    _assert_declined(env)
    assert "Who are the" not in json.dumps(env)


def test_after_a_no_a_query_that_does_answer_is_served(
    ask: tuple[Ask, dict[str, str]],
) -> None:
    question, sql, measures, stated, row = ANSWERABLE[0]
    run, names = ask
    model = _Model(
        _sql(names, "SELECT COUNT(*) AS n FROM {products}", "number of products", False),
        _sql(names, sql, measures, True),
    )
    env = run(question, model)
    assert env["abstained"] is False, env["text"]
    assert stated in env["text"] and env["rows"] == [row]


# ------------------------------------------------------------ answerable controls
@pytest.mark.parametrize("case", ANSWERABLE, ids=lambda c: c[2])
def test_an_answerable_question_is_still_answered_in_one_call(
    ask: tuple[Ask, dict[str, str]], case: tuple[str, str, str, str, dict[str, Any]]
) -> None:
    question, sql, measures, stated, row = case
    run, names = ask
    model = _Model(_sql(names, sql, measures, True))
    env = run(question, model)
    assert env["abstained"] is False, env["text"]
    assert env["badge"] == "AI_SQL_RAN"
    assert stated in env["text"], env["text"]
    assert env["rows"] == [row]
    assert len(model.offered) == 1


@pytest.mark.parametrize(
    ("question", "sql", "sentence", "text"),
    [
        (
            "how many ordrs went to germny",
            "SELECT COUNT(*) AS n FROM {orders} WHERE ship_country = 'Germany'",
            "{f1} orders were shipped to Germany.",
            "2 orders were shipped to Germany.",
        ),
        (
            "Berapakah jumlah pesanan kita?",
            "SELECT COUNT(*) AS n FROM {orders}",
            "Jumlah pesanan ialah {f1}.",
            "Jumlah pesanan ialah 6.",
        ),
        (
            "我们一共有多少员工？",
            "SELECT COUNT(*) AS n FROM {employees}",
            "我们一共有 {f1} 名员工。",
            "我们一共有 9 名员工。",
        ),
        (
            "What does an order cost to ship on average outside France?",
            "SELECT AVG(freight) / 8 AS v FROM {orders} WHERE ship_country <> 'France'",
            "An order outside France costs {f1} to ship on average.",
            "An order outside France costs 7.50 to ship on average.",
        ),
    ],
    ids=["typos", "malay", "chinese", "decimals"],
)
def test_a_lone_figure_is_told_in_the_models_own_sentence(
    ask: tuple[Ask, dict[str, str]], question: str, sql: str, sentence: str, text: str
) -> None:
    """In the asker's language, with the executed cell in it, and no second model call."""
    run, names = ask
    model = _Model(_sql(names, sql, "orders", True, sentence))
    env = run(question, model)
    assert env["abstained"] is False, env["text"]
    assert text in env["text"], env["text"]
    assert "The result is" not in env["text"] and "germny" not in env["text"]
    assert len(env["rows"]) == 1
    assert len(model.offered) == 1


@pytest.mark.parametrize(
    "sentence",
    [
        "We have {f1} employees, up from 7.",
        "We have {f1} employees, about a dozen fewer than before.",
        "We have nine employees.",
        "We have {f1} of {f2} employees.",
    ],
)
def test_a_sentence_with_a_figure_no_row_gave_is_not_used(
    ask: tuple[Ask, dict[str, str]], sentence: str
) -> None:
    """It was written before the query ran, so only the one cell may be stated."""
    run, names = ask
    sql = "SELECT COUNT(*) AS headcount FROM {employees}"
    env = run("What is the headcount?", _Model(_sql(names, sql, "employees", True, sentence)))
    assert env["text"].strip().endswith("Employees: 9."), env["text"]
    assert env["rows"] == [{"headcount": 9}]


def test_two_amounts_in_one_sentence_have_the_same_decimals(
    ask: tuple[Ask, dict[str, str]],
) -> None:
    run, names = ask
    sql = (
        "SELECT SUM(freight) + 617000.2 AS billed, SUM(freight) + 500.0 AS paid, "
        "COUNT(*) AS orders FROM {orders} WHERE ship_country = 'Brazil'"
    )
    model = _Model(
        _sql(names, sql, "billed and paid amounts", True),
        _call(
            "return_answer",
            {
                "answers_question": True,
                "direct_answer": "{f1} was billed and {f2} was paid on {f3} order.",
                "figures": [617090.2, 590, 1],
            },
        ),
        _call("list_quantities", {"quantities": [617090.2, 590, 1]}),
    )
    env = run("What did we bill and collect in Brazil?", model)
    assert env["abstained"] is False, env["text"]
    assert "617,090.20 was billed and 590.00 was paid on 1 order." in env["text"]


def test_an_answerable_list_is_still_answered(ask: tuple[Ask, dict[str, str]]) -> None:
    run, names = ask
    sql = "SELECT ship_country, COUNT(*) AS orders FROM {orders} GROUP BY 1 ORDER BY 2 DESC"
    model = _Model(
        _sql(names, sql, "number of orders per country", True),
        _call(
            "return_answer",
            {
                "answers_question": True,
                "direct_answer": "France leads with {f1} orders.",
                "figures": [3],
            },
        ),
        _call("list_quantities", {"quantities": [3]}),
    )
    env = run("How many orders went to each country?", model)
    assert env["abstained"] is False, env["text"]
    assert "France leads with 3 orders." in env["text"]
    assert env["rows"][0] == {"ship_country": "France", "orders": 3}
    assert len(env["rows"]) == 3


# ------------------------------------------------------------ what the model is offered
def test_both_tools_require_the_declaration_and_both_paths_can_decline(
    ask: tuple[Ask, dict[str, str]],
) -> None:
    run, names = ask
    model = _Model(_sql(names, ANSWERABLE[0][1], ANSWERABLE[0][2], True))
    run(ANSWERABLE[0][0], model)
    offered = model.offered[0]
    need = offered["run_sql"]["parameters"]
    # SQL first: the model judges the statement it has just written.
    declared = ["measures", "unit", "period_from", "period_to", "answers_question", "sentence"]
    assert need["required"] == ["sql", *declared]
    assert need["properties"]["answers_question"]["type"] == "boolean"
    assert "closest_question" in offered["ask_person"]["parameters"]["required"]
    assert "not_in_data" in offered["ask_person"]["parameters"]["properties"]["why"]["enum"]
    final = plain_path._answer_tool()[0]["function"]["parameters"]
    assert "answers_question" in final["required"]
