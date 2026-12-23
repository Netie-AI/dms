"""A busy lake during a database connect is a 409, and camel or travel name columns are names."""

from __future__ import annotations

from typing import Any

import dms_executor
import pytest
from dms_api import wiring
from dms_core.pii import classify_column


@pytest.mark.parametrize("column", ["custName", "pax_name", "crew_name", "passenger_name"])
def test_a_person_name_column_is_personal(column: str) -> None:
    assert classify_column(column, ["Aina Binti Ali", "Ravi Kumar"], table="t") == "name"


@pytest.mark.parametrize("column", ["itemName", "warehouse_name", "carrierName"])
def test_a_thing_name_column_is_not(column: str) -> None:
    assert classify_column(column, ["Bolt M6", "Port Hub"], table="t") is None


def test_a_busy_lake_during_connect_is_named_not_a_500(monkeypatch: pytest.MonkeyPatch) -> None:
    def busy(*args: Any, **kwargs: Any) -> Any:
        raise dms_executor.IngestWaitTimeout(5.0)

    monkeypatch.setattr(dms_executor, "ingest_source_database", busy)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    with pytest.raises(wiring.IngestBusy):
        wiring.sql_source_ingest(
            kind="postgresql", host="h", database="d", user="u", password="not-a-secret"
        )


def test_the_route_answers_409_when_the_lake_is_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.app import create_app
    from dms_api.routes import studio
    from fastapi.testclient import TestClient

    def busy(**_kwargs: object) -> None:
        raise wiring.IngestBusy()

    monkeypatch.setattr(studio, "sql_source_ingest", busy)
    monkeypatch.setattr(studio, "require_connect_caller", lambda _a: None)
    monkeypatch.setattr(studio, "compliance_gate", lambda **_k: None)
    monkeypatch.setattr(studio, "enforce", lambda *_a, **_k: None)
    client = TestClient(create_app(), raise_server_exceptions=False)
    body = {"kind": "mysql", "host": "h", "database": "d", "user": "u", "password": "p"}
    response = client.post("/v1/studio/sources/sql", json=body)
    assert response.status_code == 409
    assert response.headers.get("Retry-After")
