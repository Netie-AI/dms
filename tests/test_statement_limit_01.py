"""STATEMENT-LIMIT-01: a slow query on MySQL, MariaDB or SQL Server is stopped too."""

from __future__ import annotations

from typing import Any

import pytest
from dms_executor import inplace_query
from dms_executor.drivers.limits import STATEMENT_TIMEOUT_S
from dms_executor.inplace_query import InplaceQueryError


class Cursor:
    description = [("n",)]

    def __init__(self, server: Server) -> None:
        self.server = server

    def __enter__(self) -> Cursor:
        return self

    def __exit__(self, *_a: Any) -> None:
        return None

    def close(self) -> None:
        return None

    def execute(self, sql: str, *_a: Any) -> None:
        self.server.ran.append(sql)
        if self.server.knows not in sql and sql.startswith("SET"):
            raise RuntimeError(1193, "Unknown system variable")
        if sql.startswith("SELECT"):
            raise RuntimeError(self.server.code, "interrupted")

    def fetchall(self) -> list[Any]:
        return []


class Server:
    def __init__(self, knows: str, code: Any) -> None:
        self.knows, self.code, self.ran = knows, code, []  # type: ignore[var-annotated]

    def cursor(self) -> Cursor:
        return Cursor(self)


@pytest.mark.parametrize(
    ("knows", "code", "setting"),
    [
        ("max_statement_time", 1969, f"max_statement_time = {STATEMENT_TIMEOUT_S}"),
        ("max_execution_time", 3024, f"max_execution_time = {STATEMENT_TIMEOUT_S * 1000}"),
    ],
)
def test_the_server_is_told_the_limit_and_its_stop_is_named(
    knows: str, code: int, setting: str
) -> None:
    server = Server(knows, code)
    inplace_query._limit_mysql_statements(server)
    assert server.ran[-1] == f"SET SESSION {setting}"
    with pytest.raises(InplaceQueryError) as stopped:
        inplace_query._exec_fetch_all(server, "SELECT 1")  # type: ignore[arg-type]
    assert stopped.value.code == "statement_timeout"


def test_another_error_of_the_server_stays_its_own() -> None:
    with pytest.raises(RuntimeError):
        inplace_query._exec_fetch_all(Server("x", 1064), "SELECT 1")  # type: ignore[arg-type]
    with pytest.raises(InplaceQueryError):
        inplace_query._exec_fetch_all(Server("x", "HYT00"), "SELECT 1")  # type: ignore[arg-type]
