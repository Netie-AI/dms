"""TRIAL-01: an answer counted from a date says which date.

The trial company's books stop at 30 November. Aged from the server clock the
figures were weeks out, and the answer did not say which day it had used.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from dms_executor.period_end import counted_from, period_end, set_period_end
from dms_executor.plain_path import reset_cache, run_plain
from test_plain_path_01 import Script, _answer, _db, _quantities, _use


@pytest.fixture(autouse=True)
def _lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "lake.duckdb"))
    reset_cache()


def test_the_steward_date_is_kept_and_cleared(tmp_path: Path) -> None:
    lake = tmp_path / "s.duckdb"
    assert period_end("sp", lake) is None
    set_period_end(space_id="sp", day="2026-11-30", actor="steward", path=lake)
    assert period_end("sp", lake) == "2026-11-30"
    set_period_end(space_id="sp", day=None, actor="steward", path=lake)
    assert period_end("sp", lake) is None
    with pytest.raises(ValueError):
        set_period_end(space_id="sp", day="end of November", actor="steward", path=lake)


@pytest.mark.parametrize(
    ("sql", "said"),
    [
        ("select current_date - due from t", "Counted as of 24 December 2026, today's date."),
        (
            "select * from t where due < date '2026-12-24'",
            "Counted as of 24 December 2026, today's date.",
        ),
        (
            "select * from t where due < date '2026-11-30'",
            "Counted as of 30 November 2026, the date set for this Space.",
        ),
        ("select * from t where due < date '2026-01-01'", ""),
        ("select sum(qty) from t", ""),
    ],
)
def test_which_date_a_statement_counted_from(sql: str, said: str) -> None:
    assert counted_from(sql, "duckdb", "2026-11-30", today=date(2026, 12, 24)) == said


def _ask(tmp_path: Path, script: Script) -> dict[str, object]:
    db = tmp_path / "people.db"
    _db(db)
    env = run_plain(
        "How much is outstanding?",
        warehouse=db,
        grantable={"people"},
        space_id="sp",
        session_id="s",
        chat=script,
        dialect="sqlite",
    )
    assert env is not None
    return env


def test_the_answer_names_the_space_date(tmp_path: Path) -> None:
    set_period_end(space_id="sp", day="2026-11-30", actor="steward")
    script = Script(
        [
            _use(
                "run_sql",
                {"sql": "select sum(qty) as q from people where '2026-11-30' > '2020-01-01'"},
            ),
            _answer("The outstanding quantity is {f1}.", (7,)),
            _quantities([7]),
        ]
    )

    env = _ask(tmp_path, script)

    assert env["abstained"] is False, env
    assert "30 November 2026" in str(env["text"]) and "7" in str(env["text"])
    assert [r["q"] for r in env["rows"]] == [7]  # type: ignore[index]
    assert "<today>\n2026-11-30" in script.calls[0]["messages"][0]["content"][0]["text"]


def test_the_clock_is_not_read_when_a_date_is_set(tmp_path: Path) -> None:
    set_period_end(space_id="sp", day="2026-11-30", actor="steward")
    script = Script(
        [
            _use("run_sql", {"sql": "select sum(qty) as q from people where date('now') > '1'"}),
            _use("run_sql", {"sql": "select sum(qty) as q from people where '2026-11-30' > '1'"}),
            _answer("The outstanding quantity is {f1}.", (7,)),
            _quantities([7]),
        ]
    )

    env = _ask(tmp_path, script)

    assert "date('now')" not in str(env.get("sql_used"))
    assert "use_the_space_date" in str(script.calls[0]["messages"])
    assert "30 November 2026" in str(env["text"])


def test_a_steward_sets_it_over_the_api(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes import space_period as route

    class Grants:
        def holds_steward_grant(self, *, role: object, actor_id: str) -> bool:
            return actor_id == "sam"

    monkeypatch.setattr(route, "ontology_data_store", Grants)
    monkeypatch.setattr(route, "compliance_gate", lambda **_: {"allowed": True})
    monkeypatch.setattr(route, "enforce", lambda _decision: None)
    settings = type("S", (), {"dms_actor_user_id": "sam", "dms_actor_role": "steward"})()
    body = route.PeriodIn(space_id="sp", day=date(2026, 11, 30))

    assert route.set_period(body, None, settings)["day"] == "2026-11-30"
    assert route.read_period("sp")["day"] == "2026-11-30"
    settings.dms_actor_user_id = "guest"
    with pytest.raises(Exception, match="steward_grant_required"):
        route.set_period(body, None, settings)
