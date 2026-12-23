"""PII-BY-OUTPUT-01: a birth date used to order or filter is not a birth date shown.

``DMS_PII_BY_OUTPUT=1``. A word in the question still refuses when there is no
checked answer, and when what the statement returns could hold personal data.
"""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor.reconfirm import direct_abstain_reason

_ASK = "Which country is the oldest driver from, by date of birth?"
_CLEAN = "SELECT nationality FROM drivers ORDER BY dob LIMIT 1"


def _served(sql: str, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "sql_used": sql,
        "rows": rows if rows is not None else [{"nationality": "Italian"}],
    }


def test_flag_off_keeps_the_word_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_PII_BY_OUTPUT", raising=False)
    assert direct_abstain_reason(_served(_CLEAN), _ASK) == "pii"


def test_an_answer_that_returns_no_personal_column_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_PII_BY_OUTPUT", "1")
    assert direct_abstain_reason(_served(_CLEAN), _ASK) is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT dob FROM drivers",
        "SELECT MIN(dob) AS first FROM drivers",
        "SELECT * FROM drivers",
        "SELECT d.* FROM drivers d",
        "SELECT x FROM (SELECT dob AS x FROM drivers) t",
        "WITH t AS (SELECT phone AS p FROM member) SELECT p FROM t",
        "SELECT first_name, last_name FROM member ORDER BY dob",
        "SELECT name FROM patient",
        "SELECT nationality FROM drivers UNION SELECT dob FROM drivers",
        "not sql at all (",
    ],
)
def test_an_answer_that_could_return_one_is_still_refused(
    sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PII_BY_OUTPUT", "1")
    assert direct_abstain_reason(_served(sql), _ASK) == "pii"


def test_personal_values_under_a_plain_name_are_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_PII_BY_OUTPUT", "1")
    env = _served("SELECT contact FROM drivers", [{"contact": "a@example.com"}])
    assert direct_abstain_reason(env, _ASK) == "pii"


def test_no_checked_answer_keeps_the_word_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PII_BY_OUTPUT", "1")
    env = {"abstained": True, "badge": "ABSTAIN", "assumptions": [], "sql_used": _CLEAN}
    assert direct_abstain_reason(env, _ASK) == "pii"


@pytest.mark.parametrize(
    "sql",
    [
        # A filter on a personal column discloses a fact about one person.
        "SELECT balance FROM member WHERE full_name = 'Ana Tan'",
        "SELECT balance FROM member WHERE phone IN ('0123', '0456')",
        "SELECT country FROM drivers WHERE dob = '1990-01-01'",
        "SELECT country FROM drivers WHERE dob IS NOT NULL ORDER BY dob LIMIT 1",
        "SELECT SUM(amount) FROM pay GROUP BY full_name HAVING full_name = 'Ana Tan'",
        "SELECT p.amount FROM pay p JOIN member m ON p.mid = m.id AND m.full_name = 'Ana Tan'",
        "SELECT balance FROM member ORDER BY CASE WHEN full_name = 'Ana Tan' THEN 0 END",
        "SELECT balance FROM member WHERE id = (SELECT id FROM member WHERE phone = '0123')",
        "SELECT b FROM (SELECT balance AS b, full_name AS f FROM member) t WHERE f = 'Ana Tan'",
    ],
)
def test_a_filter_on_a_personal_column_is_still_refused(
    sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DMS_PII_BY_OUTPUT", "1")
    assert direct_abstain_reason(_served(sql, [{"balance": 5}]), _ASK) == "pii"


def test_a_join_on_keys_is_not_a_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_PII_BY_OUTPUT", "1")
    sql = "SELECT t.nationality FROM drivers t JOIN results r ON r.driver_id = t.id ORDER BY t.dob"
    assert direct_abstain_reason(_served(sql), _ASK) is None
