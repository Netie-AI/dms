"""ROW-NOTICE-01: currencies are not added in silence, and a last day is not cut in silence."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from dms_executor import plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_figures import _display, format_figures
from dms_executor.row_notices import unstored_currency
from onto_rig import Model, Rig, _call

INV = "client,qty,amount,currency\nA,1,1200,MYR\nB,2,300,SGD\nC,3,90000,USD\nA,1,50,RM\n"
ORD = (
    "cust,placed,amount\nA,2024-01-05 10:00:00,100\n"
    "C,2024-12-31 15:30:00,5000\nD,2023-05-01 09:00:00,7\n"
)
TOTAL = "What is the total invoiced?"
SUM = "SELECT SUM(amount) AS total FROM bronze.inv"
EACH = "SELECT currency, SUM(amount) AS total FROM bronze.inv WHERE client <> 'A' GROUP BY 1"
WHOLE = "SELECT SUM(amount) AS total FROM bronze.ord WHERE placed "


class _Desk(Model):
    """Runs the planted statements in order, then says the planted answer."""

    plan: list[str]
    says: tuple[str, list[float]]

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **kw: Any) -> Any:
        names = {t["function"]["name"] for t in tools or []}
        if "list_quantities" in names:
            return super().__call__(messages, tools=tools, **kw)
        if "return_answer" in names:
            text, figures = self.says
            said = {"direct_answer": text, "figures": figures, "answers_question": True}
            return _call("return_answer", said)
        self.sent.append({"messages": json.loads(json.dumps(messages, default=str))})
        return _call("run_sql", {"sql": self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]})


@pytest.fixture
def ask(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    rig = Rig(tmp_path, monkeypatch)
    monkeypatch.delenv("DMS_ONTO_ASK", raising=False)
    monkeypatch.setenv(plain_path.FLAG, "1")
    model = _Desk()
    monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
    for name, body in (("inv.csv", INV), ("ord.csv", ORD)):
        got = rig.client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": rig.first_space},
            files=[("files", (name, body.encode(), "text/csv"))],
        )
        assert got.json()["ingested"] == 1, got.text

    def run(question: str, plan: list[str], text: str, figures: list[float]) -> dict[str, Any]:
        plain_path.reset_cache()
        model.plan, model.says = list(plan), (text, figures)
        model.sent.clear()
        env = rig.ask(question, rig.first_space)
        assert_envelope_valid(env)
        env["_told"] = json.dumps([m for s in model.sent for m in s["messages"]])
        return env

    return run


# -- currencies in their own column -------------------------------------------------------


def test_a_sum_over_three_currencies_goes_back_to_the_writer(ask: Any) -> None:
    env = ask(TOTAL, [SUM, EACH], "SGD {f1} and USD {f2}.", [300, 90000])
    assert "adds rows stored in MYR, SGD and USD" in env["_told"]
    assert not env["abstained"], env["text"]
    assert [r["currency"] for r in env["rows"]] and len(env["rows"]) == 2
    assert "91550" not in env["text"].replace(",", "")


def test_a_writer_who_insists_is_served_with_the_currencies_beside_it(ask: Any) -> None:
    sql = "SELECT SUM(qty) AS units FROM bronze.inv"
    env = ask("How many units did we invoice?", [sql], "We invoiced {f1} units.", [7])
    assert not env["abstained"] and env["rows"] == [{"units": 7}]
    assert "7 units" in env["text"]
    assert "The rows behind this figure are in MYR, SGD and USD" in env["text"]


@pytest.mark.parametrize(
    ("sql", "figure"),
    [
        ("SELECT SUM(amount) AS total FROM bronze.inv WHERE client = 'A'", 1250),  # RM is MYR
        ("SELECT SUM(amount) AS total FROM bronze.inv WHERE currency = 'USD'", 90000),
        (
            "SELECT SUM(CASE WHEN currency = 'USD' THEN amount * 4 ELSE amount END) AS total "
            "FROM bronze.inv WHERE currency <> 'SGD'",
            361250,
        ),
    ],
)
def test_one_currency_or_a_conversion_is_left_alone(ask: Any, sql: str, figure: float) -> None:
    env = ask("What did we invoice there in total?", [sql], "It is {f1}.", [figure])
    assert not env["abstained"], env["text"]
    assert "mixed_currency" not in env["_told"] and "The rows behind" not in env["text"]


def test_a_derived_table_that_drops_the_currency_is_caught(ask: Any) -> None:
    sql = "WITH a AS (SELECT amount FROM bronze.inv) SELECT SUM(amount) AS total FROM a"
    env = ask(TOTAL, [sql, EACH], "SGD {f1} and USD {f2}.", [300, 90000])
    assert "mixed_currency" in env["_told"]


def test_a_total_per_currency_never_names_only_one(ask: Any) -> None:
    env = ask(TOTAL, [EACH], "The total invoiced is {f1}.", [300])
    assert not env["abstained"], env["text"]
    text = env["text"].replace(",", "")
    assert "SGD 300" in text and "USD 90000" in text


@pytest.mark.parametrize(
    "sql",
    [
        f"{EACH} ORDER BY 2 LIMIT 2",
        EACH.replace("SUM", "MAX"),
    ],
)
def test_some_of_the_currencies_is_not_the_total(ask: Any, sql: str) -> None:
    env = ask(TOTAL, [sql], "SGD {f1} and USD {f2}.", [300, 90000])
    assert env["abstained"] and not env["rows"]


def test_a_figure_is_not_said_in_a_currency_the_rows_are_not_in(ask: Any) -> None:
    sql = "SELECT SUM(amount) AS total FROM bronze.inv WHERE client = 'A'"
    env = ask("What did A pay us, in USD?", [sql], "A paid USD {f1}.", [1250])
    assert env["abstained"] and not env["rows"]
    assert "1250" not in env["text"].replace(",", "")


@pytest.mark.parametrize(
    ("text", "codes", "refused"),
    [
        ("Sales were USD 2100.", {"MYR"}, True),
        ("Sales were 2,100 USD.", {"MYR"}, True),
        ("Sales were $2,100.", {"MYR"}, True),
        ("Sales were RM 2,100.", {"MYR"}, False),
        ("Sales were MYR 2,100.", {"MYR"}, False),
        ("Sales were $2,100.", {"SGD"}, False),
        ("Sales were S$2,100.", {"SGD"}, False),
        ("SKU 12 sold 2,100 PCS in May 2024.", {"MYR"}, False),
        ("Sales were USD 2100.", set(), False),
    ],
)
def test_the_currency_an_answer_says(text: str, codes: set[str], refused: bool) -> None:
    assert bool(unstored_currency(text, frozenset(codes))) is refused


# -- the last day of a period ---------------------------------------------------------------


def test_the_last_day_is_not_cut_at_midnight(ask: Any) -> None:
    cut = f"{WHOLE} BETWEEN '2024-01-01' AND '2024-12-31'"
    whole = f"{WHOLE} >= '2024-01-01' AND placed < '2025-01-01'"
    env = ask("What were total sales in 2024?", [cut, whole], "Sales were {f1}.", [5100])
    assert "last_day_cut" in env["_told"]
    assert not env["abstained"] and env["rows"] == [{"total": 5100}]
    env = ask("What were total sales in 2024?", [cut], "Sales were {f1}.", [100])
    assert "Rows later on 2024-12-31 than midnight are not counted" in env["text"]
    env = ask("What were total sales in 2024?", [whole], "Sales were {f1}.", [5100])
    assert "last_day_cut" not in env["_told"] and "not counted" not in env["text"]


# -- a small rate --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("0.004", "0.004"),
        ("0.0041666", "0.00417"),
        ("-0.0035", "-0.0035"),
        ("0.05", "0.05"),
        ("0.456", "0.46"),
        ("0", "0"),
        ("0.0", "0"),
        ("1234.5", "1,234.50"),
    ],
)
def test_a_small_rate_is_never_shown_as_zero(value: str, shown: str) -> None:
    assert _display(Decimal(value)) == shown
    rows = [{"rate": float(value)}]
    assert format_figures(f"The rate is {shown}.", rows) == f"The rate is {shown}."
