"""PROFILE-CARD-01 part (a) (dms#647): the landed-lake profile card.

Every granted object has a catalog row. Every column has stats or a named
skip_reason. A text column stores no value. A min/max the PII pass would not
clear is withheld. The card is cached by catalog fingerprint.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from dms_executor import profile_card
from dms_executor.demo_warehouse import connect_file

SECRET = "ZEBRA-SECRET-7731"


def _exec(path: Path, *sql: str) -> None:
    con = connect_file(path)
    try:
        for statement in sql:
            con.execute(statement)
    finally:
        con.close()


@pytest.fixture(autouse=True)
def _clean_cache() -> Any:
    profile_card.reset()
    yield
    profile_card.reset()


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "profile.duckdb"
    _exec(
        path,
        "CREATE SCHEMA bronze",
        "CREATE TABLE orders (order_id INTEGER, region VARCHAR, amount DOUBLE, "
        "ordered_on DATE, phone BIGINT)",
        "INSERT INTO orders VALUES "
        f"(1, '{SECRET}', 10.5, DATE '2024-01-02', 60123456789), "
        "(2, 'NORTH', 20.0, DATE '2024-03-04', 60198765432), "
        "(3, NULL, NULL, DATE '2024-05-06', NULL), "
        "(4, 'NORTH', 5.0, NULL, 60111111111)",
        "CREATE TABLE stock (sku VARCHAR PRIMARY KEY, qty INTEGER)",
        "INSERT INTO stock VALUES ('A', 1), ('B', 2)",
        "CREATE TABLE ungranted (x INTEGER)",
        "INSERT INTO ungranted VALUES (1)",
        "CREATE TABLE bronze.units (unit_id INTEGER, label VARCHAR, _src VARCHAR)",
        "INSERT INTO bronze.units VALUES (7, 'boxed', 'f.csv')",
    )
    return path


GRANTS = {"orders", "stock", "bronze.units"}


def _object(card: dict[str, Any], name: str) -> dict[str, Any]:
    for item in card["objects"]:
        if item["object"] == name:
            return item
    raise AssertionError(name)


def _column(obj: dict[str, Any], name: str) -> dict[str, Any]:
    for item in obj["columns"]:
        if item["name"] == name:
            return item
    raise AssertionError(name)


def test_flag_is_off_unless_the_digit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(profile_card.FLAG, raising=False)
    assert profile_card.enabled() is False
    for off in ("true", "yes", "0", " ", "on"):
        monkeypatch.setenv(profile_card.FLAG, off)
        assert profile_card.enabled() is False
    monkeypatch.setenv(profile_card.FLAG, "1")
    assert profile_card.enabled() is True


def test_every_granted_object_has_a_row_and_every_column_stats_or_a_reason(
    tmp_path: Path,
) -> None:
    card = profile_card.build_card(_lake(tmp_path), "space-a", GRANTS)

    assert card["status"] == "ready"
    assert [o["object"] for o in card["objects"]] == ["bronze.units", "orders", "stock"]
    for obj in card["objects"]:
        for col in obj["columns"]:
            assert col["profile_status"] == "profiled" or col["skip_reason"] in (
                profile_card.SKIP_REASONS
            ), (obj["object"], col)

    orders = _object(card, "orders")
    assert orders["row_count"] == 4 and orders["row_count_exact"] is True
    assert orders["sampled"] is False
    amount = _column(orders, "amount")
    assert amount["null_fraction"] == 0.25
    assert amount["approx_distinct"] == 3
    assert (amount["min"], amount["max"]) == ("5.0", "20.0")
    # The detector reads an ISO date as a possible date of birth and the card
    # keeps its veto: a date range stays withheld until a steward clears the
    # column (part (c), #272). The counts still land.
    ordered = _column(orders, "ordered_on")
    assert ordered["profile_status"] == "profiled"
    assert ordered["withheld"] == "pii"
    assert (ordered["min"], ordered["max"]) == (None, None)
    assert ordered["null_fraction"] == 0.25
    assert "2024-01-02" not in json.dumps(card)
    assert orders["pk_guess"] == ["order_id"]

    stock = _object(card, "stock")
    assert stock["primary_key"] == ["sku"]
    assert _column(stock, "sku")["primary_key"] is True

    units = _object(card, "bronze.units")
    assert [c["name"] for c in units["columns"]] == ["unit_id", "label"]
    assert "ungranted" not in json.dumps(card)


def test_a_text_column_stores_no_value_at_all(tmp_path: Path) -> None:
    card = profile_card.build_card(_lake(tmp_path), "space-a", GRANTS)

    region = _column(_object(card, "orders"), "region")
    assert region["profile_status"] == "profiled"
    assert region["null_fraction"] == 0.25
    assert region["approx_distinct"] == 2
    assert region["min"] is None and region["max"] is None
    text = json.dumps(card)
    for value in (SECRET, "NORTH", "boxed", '"A"'):
        assert value not in text


def test_a_min_max_the_pii_pass_will_not_clear_is_withheld(tmp_path: Path) -> None:
    card = profile_card.build_card(_lake(tmp_path), "space-a", GRANTS)

    phone = _column(_object(card, "orders"), "phone")
    assert phone["withheld"] == "pii"
    assert phone["min"] is None and phone["max"] is None
    assert phone["null_fraction"] == 0.25
    text = json.dumps(card)
    for value in ("60123456789", "60198765432", "60111111111"):
        assert value not in text


def test_caps_name_what_they_skip_and_keep_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(profile_card, "PROFILE_OBJECT_CAP", 2)
    monkeypatch.setattr(profile_card, "PROFILE_COLUMN_CAP", 1)
    card = profile_card.build_card(_lake(tmp_path), "space-a", GRANTS)

    assert card["status"] == "partial"
    stock = _object(card, "stock")
    assert stock["skip_reason"] == "object_cap"
    assert stock["profile_status"] == "metadata"
    assert [c["name"] for c in stock["columns"]] == ["sku", "qty"]
    assert {c["skip_reason"] for c in stock["columns"]} == {"object_cap"}

    orders = _object(card, "orders")
    assert orders["profile_status"] == "partial"
    assert _column(orders, "order_id")["profile_status"] == "profiled"
    assert {c["skip_reason"] for c in orders["columns"][1:]} == {"column_cap"}
    assert card["skip_reasons"] == {"column_cap": 5, "object_cap": 2}


def test_a_spent_build_budget_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile_card, "PROFILE_BUILD_BUDGET_S", 0.0)
    card = profile_card.build_card(_lake(tmp_path), "space-a", GRANTS)

    assert card["status"] == "partial"
    for obj in card["objects"]:
        assert obj["skip_reason"] == "build_budget"
        assert obj["columns"], obj["object"]
        assert {c["skip_reason"] for c in obj["columns"]} == {"build_budget"}


def test_a_big_table_is_sampled_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "big.duckdb"
    _exec(
        path,
        "CREATE TABLE facts AS SELECT range AS id, range % 7 AS bucket FROM range(50000)",
    )
    monkeypatch.setattr(profile_card, "PROFILE_SAMPLE_ROWS", 5000)
    card = profile_card.build_card(path, "space-b", {"facts"})

    facts = _object(card, "facts")
    assert facts["sampled"] is True
    assert facts["sample_method"] in ("system", "reservoir")
    assert facts["row_count_exact"] is False
    assert facts["row_count"] == 50000
    assert 0 < facts["rows_read"] < 50000
    assert facts["pk_guess"] == []
    assert _column(facts, "bucket")["approx_distinct"] == 7


def test_the_card_is_cached_by_fingerprint(tmp_path: Path) -> None:
    path = _lake(tmp_path)
    first = profile_card.build_card(path, "space-a", GRANTS)
    again = profile_card.build_card(path, "space-a", GRANTS)
    assert first["cached"] is False and again["cached"] is True
    assert again["fingerprint"] == first["fingerprint"]

    other = profile_card.build_card(path, "space-a", {"orders"})
    assert other["cached"] is False
    assert [o["object"] for o in other["objects"]] == ["orders"]

    _exec(path, "ALTER TABLE orders ADD COLUMN note VARCHAR")
    changed = profile_card.build_card(path, "space-a", GRANTS)
    assert changed["cached"] is False
    assert changed["fingerprint"] != first["fingerprint"]
    assert "note" in [c["name"] for c in _object(changed, "orders")["columns"]]


def test_no_lake_and_no_grant_are_empty_cards(tmp_path: Path) -> None:
    assert profile_card.build_card(tmp_path / "absent.duckdb", "s", GRANTS)["status"] == "no_lake"
    empty = profile_card.build_card(_lake(tmp_path), "s", set())
    assert empty["status"] == "empty" and empty["objects"] == []


# --- the steward route -------------------------------------------------------


class _Spaces:
    def __init__(self, known: set[str]) -> None:
        self.known = known

    def get(self, space_id: str) -> Any:
        return object() if space_id in self.known else None


def _allow(*, action: str, **_: Any) -> Any:
    from cortex_client import ComplianceDecision

    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


@contextmanager
def _route_client(lake: Path, grants: set[str], monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    import dms_api.app as app_mod
    from dms_api import settings as settings_mod
    from dms_api import wiring
    from dms_api.deps import get_space_store
    from dms_api.routes import profile as profile_routes
    from fastapi.testclient import TestClient

    monkeypatch.setenv(profile_card.FLAG, "1")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_ACTOR_USER_ID", "steward-1")
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    settings_mod.get_settings.cache_clear()
    monkeypatch.setattr(wiring, "bench_warehouse", lambda: lake)
    monkeypatch.setattr(
        wiring, "bench_grantable", lambda space_id: set(grants) if space_id == "sp-1" else set()
    )
    monkeypatch.setattr(profile_routes, "compliance_gate", _allow)
    app = app_mod.create_app()
    app.dependency_overrides[get_space_store] = lambda: _Spaces({"sp-1", "sp-empty"})
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        settings_mod.get_settings.cache_clear()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    with _route_client(_lake(tmp_path), GRANTS, monkeypatch) as test_client:
        yield test_client


def test_flag_off_mounts_no_profile_route(monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_api.app as app_mod

    for value in (None, "true", "on", "0"):
        if value is None:
            monkeypatch.delenv(profile_card.FLAG, raising=False)
        else:
            monkeypatch.setenv(profile_card.FLAG, value)
        paths = {getattr(r, "path", "") for r in app_mod.create_app().routes}
        assert not any(p.startswith("/v1/profile") for p in paths), value


def test_the_route_serves_the_card_over_the_spaces_own_grants(client: Any) -> None:
    res = client.get("/v1/profile/spaces/sp-1")
    assert res.status_code == 200, res.text
    body = res.json()
    assert [o["object"] for o in body["objects"]] == ["bronze.units", "orders", "stock"]
    assert SECRET not in res.text and "60123456789" not in res.text
    assert body["cached"] is False
    assert client.get("/v1/profile/spaces/sp-1").json()["cached"] is True
    assert client.get("/v1/profile/spaces/sp-1?refresh=true").json()["cached"] is False

    empty = client.get("/v1/profile/spaces/sp-empty").json()
    assert empty["objects"] == [] and "orders" not in json.dumps(empty)


def test_the_route_needs_the_steward_grant_and_a_known_space(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_api.settings import get_settings

    assert client.get("/v1/profile/spaces/nope").status_code == 404
    member = get_settings().model_copy(update={"dms_actor_role": "member"})
    client.app.dependency_overrides[get_settings] = lambda: member
    res = client.get("/v1/profile/spaces/sp-1")
    assert res.status_code == 403 and res.json()["detail"] == "steward_grant_required"
    assert "orders" not in res.text


class _SystemSampleReadsNothing:
    """A serving connection whose system sample keeps no vector.

    A system sample keeps or drops whole 2048-row vectors, so on a 50k-row
    table at 10 percent it reads no row about 7 percent of the time. This
    makes that draw happen every time, so the test is not a coin flip.
    """

    _SYSTEM = re.compile(r"USING SAMPLE [0-9.]+ PERCENT \(system\)")

    def __init__(self, con: Any) -> None:
        self._con = con
        self.system_reads = 0

    def execute(self, sql: str, *args: Any) -> Any:
        if self._SYSTEM.search(sql):
            self.system_reads += 1
            sql = self._SYSTEM.sub("USING SAMPLE 0 PERCENT (system)", sql)
        return self._con.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._con, name)


def test_a_sample_that_reads_no_row_is_redone_as_a_fixed_reservoir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "big.duckdb"
    _exec(
        path,
        "CREATE TABLE facts AS SELECT range AS id, range % 7 AS bucket FROM range(50000)",
    )
    monkeypatch.setattr(profile_card, "PROFILE_SAMPLE_ROWS", 5000)
    real = profile_card._connect
    wrapped: list[_SystemSampleReadsNothing] = []

    def _connect(serving: Path) -> Any:
        con = _SystemSampleReadsNothing(real(serving))
        wrapped.append(con)
        return con

    monkeypatch.setattr(profile_card, "_connect", _connect)

    with _route_client(path, {"facts"}, monkeypatch) as served:
        bodies = [
            served.get("/v1/profile/spaces/sp-1").json(),
            served.get("/v1/profile/spaces/sp-1?refresh=true").json(),
        ]

    assert sum(con.system_reads for con in wrapped) >= 2
    seen = []
    for body in bodies:
        facts = _object(body, "facts")
        # The customer sees a profile of rows, never a profile of nothing.
        assert facts["sampled"] is True
        assert facts["row_count"] == 50000 and facts["row_count_exact"] is False
        assert facts["rows_read"] == 5000
        assert facts["profile_status"] == "profiled"
        bucket = _column(facts, "bucket")
        assert bucket["approx_distinct"] == 7
        assert facts["sample_method"] == "reservoir"
        assert bucket["null_fraction"] == 0.0
        assert bucket["min"] == "0" and bucket["max"] == "6"
        assert _column(facts, "id")["null_fraction"] == 0.0
        seen.append((facts["rows_read"], bucket["approx_distinct"], bucket["min"], bucket["max"]))
    # Seeded and fixed-size: the refreshed card reads the same.
    assert seen[0] == seen[1]
