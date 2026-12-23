"""One reading lease for a whole page or ask, and a writer that never waits for an idle one.

Before: every query of a business page opened the lake file, ran, and closed it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import business_view as bv
from dms_executor import lake_registry as lr
from dms_executor.plain_path import reset_cache


@pytest.fixture
def lake(tmp_path: Path) -> Iterator[Path]:
    reset_cache()
    path = tmp_path / "w" / "lake.duckdb"
    path.parent.mkdir()
    con = duckdb.connect(str(path))
    con.execute(
        "create schema bronze;"
        "create table bronze.bills (month varchar, amount double, firm_id bigint);"
        "insert into bronze.bills values ('2031-01', 100, 1), ('2031-02', 250, 2);"
        "create table bronze.firms (firm_id bigint, firm varchar);"
        "insert into bronze.firms values (1, 'Alpha'), (2, 'Beta')"
    )
    con.close()
    yield path
    lr.forget_lake(path)


def _read(path: Path, sql: str = "select sum(amount) from bronze.bills") -> Any:
    with lr.open_lake(path) as con:
        return con.execute(sql).fetchone()[0]


def _full_page(path: Path) -> dict[str, Any]:
    """Every tile of the template holds a figure, as a used Space's page does."""
    sql = "select month, sum(amount) as sales from bronze.bills group by month order by month"
    tiles = {t.id: {"status": "ok", "sql": sql} for t in bv.TEMPLATE}
    bv._save(bv._store(path, "s1"), {"tiles": tiles})
    return {
        "space_id": "s1",
        "warehouse": path,
        "grantable": {"bronze.bills", "bronze.firms"},
        "dialect": "duckdb",
    }


def test_a_business_page_opens_the_file_once(lake: Path) -> None:
    page = _full_page(lake)
    before = lr.parent_open_count(lake)
    seen = bv.view(**page)
    assert sum(t["status"] in {"ok", "refit"} for t in seen["tiles"]) == len(bv.TEMPLATE)
    assert lr.parent_open_count(lake) - before == 1
    # Without the hold the same page reads the same, one opening a query.
    reset_cache()
    before = lr.parent_open_count(lake)
    again = bv._view(page["space_id"], page["warehouse"], page["grantable"], page["dialect"])
    assert lr.parent_open_count(lake) - before > 5
    assert [t.get("rows") for t in again["tiles"]] == [t.get("rows") for t in seen["tiles"]]
    # Nothing stays behind: another process may open the file.
    assert (lr.lease_refs(lake), lr.serving_read_holds(lake)) == (0, 0)


def test_a_writer_gets_in_between_two_queries_of_a_page(lake: Path) -> None:
    """The page thinks for a while. The writer does not wait for it, and the page's next
    query sees what was written."""
    paused, go_on, seen = threading.Event(), threading.Event(), []

    def _page() -> None:
        with lr.hold_lake_reads():
            seen.append(_read(lake))
            paused.set()
            go_on.wait(10)
            seen.append(_read(lake))

    page = threading.Thread(target=_page)
    page.start()
    assert paused.wait(10)
    assert lr.serving_read_holds(lake) == 1  # kept, though nothing is running
    started = time.monotonic()
    with lr.open_lake(lake, write=True) as con:
        waited = time.monotonic() - started
        con.execute("insert into bronze.bills values ('2031-03', 50, 1)")
    go_on.set()
    page.join(10)
    assert not page.is_alive()
    assert waited < lr.HOLD_IDLE_S / 2
    assert seen == [350, 400]


def test_a_reader_that_comes_back_while_a_writer_waits_is_let_in(lake: Path) -> None:
    """The page has a query open and asks for a second one while a writer waits for the
    first. Making it queue behind the writer would stop both until one gave up."""
    wrote = threading.Event()

    def _write() -> None:
        with lr.open_lake(lake, write=True) as con:
            con.execute("insert into bronze.bills values ('2031-03', 50, 1)")
        wrote.set()

    writer = threading.Thread(target=_write)
    with lr.hold_lake_reads():
        with lr.open_lake(lake) as first:
            first.execute("select 1")
            writer.start()
            while lr._lake_for(lr._key(lake)).writers_wanted == 0:
                time.sleep(0.005)
            started = time.monotonic()
            assert _read(lake) == 350
            assert time.monotonic() - started < 1
            assert not wrote.is_set()
        # The last query is back, so the writer goes before anything else.
        assert _read(lake) == 400
    writer.join(10)
    assert wrote.is_set()


def test_a_page_may_write_and_then_read(lake: Path) -> None:
    with lr.hold_lake_reads():
        assert _read(lake) == 350
        with lr.open_lake(lake, write=True) as con:
            con.execute("insert into bronze.bills values ('2031-03', 50, 1)")
        assert _read(lake) == 400


def test_an_idle_page_lets_go_by_itself(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lr, "HOLD_IDLE_S", 0.1)
    with lr.hold_lake_reads():
        _read(lake)
        assert lr.lease_refs(lake) == 1
        deadline = time.monotonic() + 5
        while lr.lease_refs(lake) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert lr.lease_refs(lake) == 0
        assert _read(lake) == 350


def test_idle_pages_do_not_use_up_the_slots(lake: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_LAKE_SERVING_LEASE_CAP", "2")
    ready, stop = threading.Barrier(3), threading.Event()

    def _page() -> None:
        with lr.hold_lake_reads():
            _read(lake)
            ready.wait(10)
            stop.wait(10)

    pages = [threading.Thread(target=_page) for _ in range(2)]
    for item in pages:
        item.start()
    ready.wait(10)
    try:
        assert lr.lease_refs(lake) == 2
        started = time.monotonic()
        assert _read(lake) == 350
        assert time.monotonic() - started < 0.5
    finally:
        stop.set()
        for item in pages:
            item.join(10)
    assert (lr.lease_refs(lake), lr.serving_read_holds(lake)) == (0, 0)


def test_many_pages_and_writers_never_stop_each_other(lake: Path) -> None:
    failed: list[BaseException] = []
    until = time.monotonic() + 3

    def _guard(work: Any) -> None:
        try:
            while time.monotonic() < until:
                work()
        except BaseException as exc:  # noqa: BLE001
            failed.append(exc)

    def _page() -> None:
        with lr.hold_lake_reads():
            totals = {_read(lake, "select count(*) >= 2 from bronze.bills") for _ in range(8)}
            assert totals == {True}

    def _write() -> None:
        with lr.open_lake(lake, write=True) as con:
            con.execute("insert into bronze.bills values ('x', 0, 1)")
        time.sleep(0.01)

    crew = [threading.Thread(target=_guard, args=(w,)) for w in (_page, _page, _page, _write)]
    for item in crew:
        item.start()
    for item in crew:
        item.join(30)
    assert not any(item.is_alive() for item in crew)
    assert failed == []
    assert (lr.lease_refs(lake), lr.serving_read_holds(lake)) == (0, 0)


def test_the_ask_holds_only_behind_its_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw, on in (("", False), ("true", False), ("0", False), ("1", True)):
        monkeypatch.setenv(lr.ASK_HOLD_ENV, raw)
        with lr.ask_lake_hold():
            assert (lr._hold.get() is not None) is on
        assert lr._hold.get() is None
