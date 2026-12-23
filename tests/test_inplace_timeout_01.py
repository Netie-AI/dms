"""A query on a connected database stops at the statement limit."""

from __future__ import annotations

import sqlite3
import time

import pytest
from dms_executor import inplace_query as iq

# Counts far past any limit used here. Only an interrupt ends it in time.
_SLOW = (
    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 30000000) "
    "SELECT count(*) FROM n"
)


def test_connected_query_is_interrupted_at_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(iq, "STATEMENT_TIMEOUT_S", 0.2, raising=False)
    guard = iq._ReadOnlyConnectionGuard(sqlite3.connect(":memory:", check_same_thread=False))
    started = time.perf_counter()
    with pytest.raises(iq.InplaceQueryError) as caught:
        iq._exec_fetch_all(guard, _SLOW)
    assert caught.value.code == "statement_timeout"
    assert time.perf_counter() - started < 3
    # The connection is still usable for the next statement.
    assert iq._exec_fetch_all(guard, "SELECT 1 AS one") == (["one"], [(1,)])
