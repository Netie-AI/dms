"""NL-113 universal source connectors. Offline: mock transports, recorded fixtures."""

from __future__ import annotations

import importlib
import json
import logging
import sys
import types
from pathlib import Path
from typing import Any

import pytest
from dms_core.universal_connectors.base import (
    ConnectorError,
    MemoryTransport,
    StdlibHttpTransport,
    redact,
)
from dms_core.universal_connectors.dynamodb import DynamoDbConnector
from dms_core.universal_connectors.flag import FLAG, enabled
from dms_core.universal_connectors.harness import (
    HOP_CLAUDE_API,
    HOP_CURSOR_SHIM,
    HOP_SHIM,
    HarnessError,
    HarnessHopError,
    complete,
)
from dms_core.universal_connectors.mapper import MAPPER_PROMPT, MapperError, map_catalogs
from dms_core.universal_connectors.mongodb import MongoDbConnector
from dms_core.universal_connectors.mssql import MssqlConnector
from dms_core.universal_connectors.openapi import OpenApiConnector
from dms_core.universal_connectors.salesforce import SalesforceConnector, SalesforceHttpTransport
from fastapi import FastAPI
from fastapi.testclient import TestClient

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "universal_connectors"
SECRET = "sk-ant-nl113secretvalue"
PLANTED_DOMAIN = (
    "northwind",
    "harborline",
    "pharmacy",
    "retail",
    "invoice",
    "sku",
    "patient",
    "hl7",
    "crm",
    "erp",
)


def _load(rel: str) -> Any:
    return json.loads((FIXTURES / rel).read_text(encoding="utf-8"))


def _uc_routes() -> Any:
    """Load the router. Fall back to a namespace package when Cortex is absent."""
    try:
        return importlib.import_module("dms_api.routes.universal_connectors")
    except ModuleNotFoundError as exc:
        if exc.name not in {"cortex_contract"} and "cortex_contract" not in str(exc):
            raise
    repo = Path(__file__).resolve().parents[1]
    for name in list(sys.modules):
        if name == "dms_api" or name.startswith("dms_api."):
            sys.modules.pop(name, None)
        if name == "cortex_client" or name.startswith("cortex_client."):
            sys.modules.pop(name, None)
    root = repo / "apps" / "api" / "dms_api"
    pkg = types.ModuleType("dms_api")
    pkg.__path__ = [str(root)]
    pkg.__package__ = "dms_api"
    sys.modules["dms_api"] = pkg
    routes = types.ModuleType("dms_api.routes")
    routes.__path__ = [str(root / "routes")]
    routes.__package__ = "dms_api.routes"
    sys.modules["dms_api.routes"] = routes
    cortex = types.ModuleType("cortex_client")
    cortex.__path__ = [str(repo / "packages" / "cortex_client" / "cortex_client")]
    cortex.__package__ = "cortex_client"
    sys.modules["cortex_client"] = cortex
    return importlib.import_module("dms_api.routes.universal_connectors")


def _ddb_transport(*, fail: dict[str, str] | None = None) -> MemoryTransport:
    return MemoryTransport(
        {
            "list_tables": _load("dynamodb/list_tables.json"),
            "describe_table:Device": _load("dynamodb/describe_Device.json"),
            "describe_table:Reading": _load("dynamodb/describe_Reading.json"),
            "scan_sample:Device": _load("dynamodb/sample_Device.json"),
            "scan_sample:Reading": _load("dynamodb/sample_Reading.json"),
        },
        fail=fail,
    )


def _mongo_transport(*, fail: dict[str, str] | None = None) -> MemoryTransport:
    return MemoryTransport(
        {
            "list_collections": _load("mongodb/list_collections.json"),
            "list_indexes:books": _load("mongodb/indexes_books.json"),
            "list_indexes:patrons": _load("mongodb/indexes_patrons.json"),
            "estimated_count:books": _load("mongodb/count_books.json"),
            "estimated_count:patrons": _load("mongodb/count_patrons.json"),
            "sample_documents:books": _load("mongodb/sample_books.json"),
            "sample_documents:patrons": _load("mongodb/sample_patrons.json"),
        },
        fail=fail,
    )


def _sf_transport(*, fail: dict[str, str] | None = None) -> MemoryTransport:
    return MemoryTransport(
        {
            "sobjects": _load("salesforce/sobjects.json"),
            "describe:Ticket__c": _load("salesforce/describe_Ticket__c.json"),
            "describe:Project__c": _load("salesforce/describe_Project__c.json"),
            "soql_count:Ticket__c": _load("salesforce/count_Ticket__c.json"),
            "soql_count:Project__c": {"totalSize": 2},
        },
        fail=fail,
    )


def _mssql_transport(*, fail: dict[str, str] | None = None) -> MemoryTransport:
    return MemoryTransport(
        {
            "tables": _load("mssql/tables.json"),
            "columns": _load("mssql/columns.json"),
            "primary_keys": _load("mssql/primary_keys.json"),
            "foreign_keys": _load("mssql/foreign_keys.json"),
            "indexes": _load("mssql/indexes.json"),
            "row_counts": _load("mssql/row_counts.json"),
        },
        fail=fail,
    )


def test_flag_is_digit_1_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    for value in ("0", "true", "yes", "on", "01", "", "2"):
        monkeypatch.setenv(FLAG, value)
        assert enabled() is False
    monkeypatch.setenv(FLAG, " 1 ")
    assert enabled() is True


def test_flag_off_routes_404(monkeypatch: pytest.MonkeyPatch) -> None:
    uc = _uc_routes()

    monkeypatch.delenv(FLAG, raising=False)
    app = FastAPI()
    assert uc.mount_if_enabled(app) is False
    client = TestClient(app)
    assert client.get("/v1/universal-connectors/kinds").status_code == 404
    monkeypatch.setenv(FLAG, "0")
    app0 = FastAPI()
    assert uc.mount_if_enabled(app0) is False
    assert TestClient(app0).get("/v1/universal-connectors/kinds").status_code == 404


def test_flag_on_routes_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    uc = _uc_routes()

    monkeypatch.setenv(FLAG, "1")
    app = FastAPI()
    assert uc.mount_if_enabled(app) is True
    client = TestClient(app)
    kinds = client.get("/v1/universal-connectors/kinds")
    assert kinds.status_code == 200
    body = kinds.json()
    assert body["kinds"] == ["dynamodb", "mongodb", "salesforce", "mssql", "openapi"]


def test_dynamodb_fixture_catalog() -> None:
    cat = DynamoDbConnector().extract(
        {"name": "iot-ddb", "password": SECRET},
        {"sample": True},
        transport=_ddb_transport(),
    )
    blob = json.dumps(cat.to_dict())
    assert SECRET not in blob
    assert cat.source.kind == "dynamodb"
    assert cat.source.read_only is True
    names = {e.name for e in cat.entities}
    assert names == {"Device", "Reading"}
    device = next(e for e in cat.entities if e.name == "Device")
    field_names = {f.name for f in device.fields}
    assert "device_id" in field_names
    assert "firmware" in field_names
    assert device.key.partition == ["device_id"]
    assert device.estimated_count == 12
    assert any(i.kind == "gsi" for i in device.indexes)
    assert device.sample_profile.sample_size == 2
    assert device.sample_profile.masked_examples
    assert "dev-001" not in json.dumps(device.sample_profile.masked_examples)
    rels = [r for r in cat.relationships if r.kind == "inferred_candidate"]
    assert any(r.from_entity == "Reading" and r.to_entity == "Device" for r in rels)
    assert cat.extraction.partial is False
    assert cat.raw_metadata_sha256


def test_dynamodb_partial_describe() -> None:
    cat = DynamoDbConnector().extract(
        {"name": "iot-ddb"},
        {},
        transport=_ddb_transport(fail={"describe_table:Reading": "timeout"}),
    )
    assert cat.extraction.partial is True
    assert any("describe_failed:Reading" in w for w in cat.warnings)
    assert {e.name for e in cat.entities} == {"Device"}


def test_missing_optional_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.universal_connectors import dynamodb, mongodb, mssql

    monkeypatch.setattr(
        dynamodb,
        "_load_boto3",
        lambda: (_ for _ in ()).throw(ConnectorError("driver_missing:boto3")),
    )
    with pytest.raises(ConnectorError) as ddb:
        DynamoDbConnector().extract({"name": "x"}, {})
    assert ddb.value.code == "driver_missing:boto3"

    monkeypatch.setattr(
        mongodb,
        "_load_pymongo",
        lambda: (_ for _ in ()).throw(ConnectorError("driver_missing:pymongo")),
    )
    with pytest.raises(ConnectorError) as mongo:
        MongoDbConnector().extract({"name": "x", "uri_env": "MONGO_URI", "database": "db"}, {})
    assert "driver_missing" in mongo.value.code

    monkeypatch.setattr(
        mssql,
        "_load_driver",
        lambda: (_ for _ in ()).throw(ConnectorError("driver_missing:pyodbc")),
    )
    with pytest.raises(ConnectorError) as sql:
        MssqlConnector().extract({"name": "x", "host_env": "MSSQL_HOST"}, {})
    assert sql.value.code.startswith("driver_missing")


def test_mongodb_nested_from_sample() -> None:
    cat = MongoDbConnector().extract({"name": "lib"}, {}, transport=_mongo_transport())
    names = {e.name for e in cat.entities}
    assert "books" in names
    assert "patrons" in names
    assert any(e.native_kind == "nested" and "publisher" in e.name for e in cat.entities)
    assert any(r.kind == "nested" and r.from_entity == "books" for r in cat.relationships)
    books = next(e for e in cat.entities if e.name == "books")
    assert {f.name for f in books.fields} >= {"_id", "isbn", "title", "publisher"}
    assert books.estimated_count == 3
    blob = json.dumps(cat.to_dict())
    assert "9780000000001" not in blob
    assert "Ada" not in blob


def test_salesforce_describe_and_lookup() -> None:
    cat = SalesforceConnector().extract(
        {"name": "sf"},
        {"record_counts": True},
        transport=_sf_transport(),
    )
    names = {e.name for e in cat.entities}
    assert names == {"Ticket__c", "Project__c"}
    assert "ApexLog" not in names
    ticket = next(e for e in cat.entities if e.name == "Ticket__c")
    status = next(f for f in ticket.fields if f.name == "Status__c")
    assert "picklist:" in status.description
    assert ticket.estimated_count == 9
    assert any(
        r.kind == "lookup" and r.from_entity == "Ticket__c" and r.to_entity == "Project__c"
        for r in cat.relationships
    )


def test_salesforce_write_refused() -> None:
    bus = SalesforceHttpTransport(StdlibHttpTransport(base_url="http://example.invalid"))
    with pytest.raises(ConnectorError) as exc:
        bus.call("soql", query="INSERT INTO Ticket__c (Name) VALUES ('x')")
    assert exc.value.code == "write_refused"


def test_mssql_information_schema() -> None:
    cat = MssqlConnector().extract({"name": "hr"}, {}, transport=_mssql_transport())
    names = {e.name for e in cat.entities}
    assert names == {"Department", "Employee"}
    emp = next(e for e in cat.entities if e.name == "Employee")
    assert emp.key.primary == ["emp_id"]
    assert emp.estimated_count == 11
    assert any(
        r.kind == "declared_fk" and r.from_entity == "Employee" and r.to_entity == "Department"
        for r in cat.relationships
    )


def test_mssql_partial_counts() -> None:
    cat = MssqlConnector().extract(
        {"name": "hr"},
        {},
        transport=_mssql_transport(fail={"row_counts": "permission"}),
    )
    assert cat.extraction.partial is True
    assert "row_counts_failed" in cat.warnings
    assert {e.name for e in cat.entities} == {"Department", "Employee"}


def test_openapi_json_and_swagger() -> None:
    sensor = OpenApiConnector().extract(
        {"name": "sensor-api"},
        {"spec": _load("openapi/sensor-api.json")},
    )
    assert {e.name for e in sensor.entities} == {"Device", "Site"}
    assert any(r.kind == "reference_field" and r.to_entity == "Site" for r in sensor.relationships)

    library = OpenApiConnector().extract(
        {"name": "library-api"},
        {"spec": _load("openapi/library-api.json")},
    )
    assert {e.name for e in library.entities} == {"Book", "Author"}
    assert any(r.to_entity == "Author" for r in library.relationships)


def test_openapi_yaml_without_pyyaml(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.universal_connectors import openapi as openapi_mod

    monkeypatch.setattr(openapi_mod, "_load_yaml", lambda: None)
    cat = OpenApiConnector().extract(
        {"name": "yaml-api"},
        {"spec": "openapi: 3.0.0\ninfo: {title: x, version: '1'}\npaths: {}\n"},
    )
    assert cat.extraction.partial is True or "yaml_unavailable" in cat.warnings
    assert "yaml_unavailable" in cat.warnings


def test_mapper_valid_proposal() -> None:
    cat = DynamoDbConnector().extract({"name": "iot-ddb"}, {}, transport=_ddb_transport())

    def fake(prompt: str) -> tuple[str, Any]:
        from dms_core.universal_connectors.harness import Provenance

        body = {
            "objects": [
                {
                    "name": "Device",
                    "source_entity_refs": [{"catalog": "iot-ddb", "entity": "Device"}],
                    "description": "a recorded source entity",
                    "key": ["device_id"],
                }
            ],
            "links": [],
            "measures": [
                {
                    "name": "reading_count",
                    "object": "Device",
                    "definition": "count of Reading rows per Device",
                    "source_fields": [{"entity": "Reading", "field": "device_id"}],
                }
            ],
            "unresolved": [],
        }
        text = json.dumps(body)
        return text, Provenance(
            provider="claude-code",
            model="claude",
            hop=HOP_SHIM,
            fallback_used=False,
            prompt_sha256="a" * 64,
            response_sha256="b" * 64,
            latency_ms=1,
            hops_attempted=[HOP_SHIM],
        )

    proposal = map_catalogs([cat], complete_fn=fake)
    assert proposal["objects"][0]["name"] == "Device"
    assert proposal["provenance"]["hop"] == HOP_SHIM
    assert proposal["provenance"]["fallback_used"] is False
    assert proposal["provenance"]["prompt_sha256"]
    assert proposal["provenance"]["response_sha256"]


def test_mapper_rejects_invented_field() -> None:
    cat = DynamoDbConnector().extract({"name": "iot-ddb"}, {}, transport=_ddb_transport())

    def fake(prompt: str) -> tuple[str, Any]:
        from dms_core.universal_connectors.harness import Provenance

        body = {
            "objects": [
                {
                    "name": "Device",
                    "source_entity_refs": [{"catalog": "iot-ddb", "entity": "Device"}],
                    "description": "",
                    "key": ["device_id", "not_a_real_column"],
                }
            ],
            "links": [
                {
                    "from": "Device",
                    "to": "Ghost",
                    "cardinality": "one",
                    "evidence": "",
                    "confidence": 1,
                }
            ],
            "measures": [
                {
                    "name": "x",
                    "object": "Device",
                    "definition": "",
                    "source_fields": [{"entity": "Device", "field": "invented_field"}],
                }
            ],
            "unresolved": [],
        }
        return json.dumps(body), Provenance(
            provider="x",
            model="y",
            hop=HOP_SHIM,
            fallback_used=False,
            prompt_sha256="a",
            response_sha256="b",
            latency_ms=1,
            hops_attempted=[HOP_SHIM],
        )

    proposal = map_catalogs([cat], complete_fn=fake)
    assert proposal["objects"][0]["key"] == ["device_id"]
    assert proposal["links"] == []
    assert proposal["measures"][0]["source_fields"] == []
    reasons = [u["reason"] for u in proposal["unresolved"]]
    assert reasons.count("invented_reference") >= 3


def test_mapper_invalid_json() -> None:
    cat = DynamoDbConnector().extract({"name": "iot-ddb"}, {}, transport=_ddb_transport())

    def fake(prompt: str) -> tuple[str, Any]:
        from dms_core.universal_connectors.harness import Provenance

        return "not json", Provenance(
            provider="x",
            model="y",
            hop=HOP_SHIM,
            fallback_used=False,
            prompt_sha256="a",
            response_sha256="b",
            latency_ms=1,
            hops_attempted=[HOP_SHIM],
        )

    with pytest.raises(MapperError) as exc:
        map_catalogs([cat], complete_fn=fake)
    assert exc.value.code == "invalid_json"


def test_harness_fallback_order() -> None:
    calls: list[str] = []

    def fail_shim(prompt: str) -> str:
        calls.append(HOP_SHIM)
        raise HarnessHopError("shim_failed")

    def fail_claude(prompt: str) -> str:
        calls.append(HOP_CLAUDE_API)
        raise HarnessHopError("claude_failed")

    def ok_cursor(prompt: str) -> str:
        calls.append(HOP_CURSOR_SHIM)
        return '{"objects":[],"links":[],"measures":[],"unresolved":[]}'

    text, prov = complete(
        "prompt",
        hop_fns={HOP_SHIM: fail_shim, HOP_CLAUDE_API: fail_claude, HOP_CURSOR_SHIM: ok_cursor},
    )
    assert calls == [HOP_SHIM, HOP_CLAUDE_API, HOP_CURSOR_SHIM]
    assert prov.hop == HOP_CURSOR_SHIM
    assert prov.fallback_used is True
    assert prov.hops_attempted == [HOP_SHIM, HOP_CLAUDE_API, HOP_CURSOR_SHIM]
    assert text.startswith("{")

    with pytest.raises(HarnessError) as exc:
        complete(
            "prompt",
            hop_fns={
                HOP_SHIM: fail_shim,
                HOP_CLAUDE_API: fail_claude,
                HOP_CURSOR_SHIM: fail_shim,
            },
        )
    assert exc.value.code == "all_hops_failed"


def test_no_secret_in_outputs_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    connection = {
        "name": "iot-ddb",
        "password": SECRET,
        "access_token": SECRET,
        "secret_access_key_env": "AWS_SECRET_ACCESS_KEY",
    }
    cat = DynamoDbConnector().extract(connection, {}, transport=_ddb_transport())
    dumped = json.dumps(cat.to_dict()) + json.dumps(redact(connection))
    assert SECRET not in dumped
    assert SECRET not in caplog.text
    assert "[redacted]" in json.dumps(redact(connection))


def test_mapper_prompt_has_no_baked_domain() -> None:
    text = MAPPER_PROMPT.lower()
    for word in PLANTED_DOMAIN:
        assert word not in text, word


def test_mapper_two_unrelated_domains() -> None:
    iot = DynamoDbConnector().extract({"name": "iot-ddb"}, {}, transport=_ddb_transport())
    library = MongoDbConnector().extract({"name": "lib"}, {}, transport=_mongo_transport())
    seen: list[str] = []

    def fake(prompt: str) -> tuple[str, Any]:
        from dms_core.universal_connectors.harness import Provenance

        seen.append(prompt)
        if '"Device"' in prompt:
            objects = [
                {
                    "name": "Device",
                    "source_entity_refs": [{"catalog": "iot-ddb", "entity": "Device"}],
                    "description": "from catalog",
                    "key": ["device_id"],
                }
            ]
        else:
            objects = [
                {
                    "name": "Book",
                    "source_entity_refs": [{"catalog": "lib", "entity": "books"}],
                    "description": "from catalog",
                    "key": ["isbn"],
                }
            ]
        body = {"objects": objects, "links": [], "measures": [], "unresolved": []}
        return json.dumps(body), Provenance(
            provider="claude-code",
            model="claude",
            hop=HOP_SHIM,
            fallback_used=False,
            prompt_sha256="a",
            response_sha256="b",
            latency_ms=1,
            hops_attempted=[HOP_SHIM],
        )

    p1 = map_catalogs([iot], complete_fn=fake)
    p2 = map_catalogs([library], complete_fn=fake)
    assert p1["objects"][0]["name"] == "Device"
    assert p2["objects"][0]["name"] == "Book"
    assert p1["objects"][0]["name"] != p2["objects"][0]["name"]
    assert len(seen) == 2
    for prompt in seen:
        for word in PLANTED_DOMAIN:
            assert word not in MAPPER_PROMPT.lower()


def test_catalog_and_map_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    uc = _uc_routes()

    monkeypatch.setenv(FLAG, "1")
    cat = DynamoDbConnector().extract(
        {"name": "iot-ddb", "password": SECRET}, {}, transport=_ddb_transport()
    )
    monkeypatch.setattr(uc, "extract_catalog", lambda *a, **k: cat)

    def fake_map(catalogs, complete_fn=None):  # type: ignore[no-untyped-def]
        return {
            "objects": [],
            "links": [],
            "measures": [],
            "unresolved": [],
            "provenance": {
                "provider": "claude-code",
                "model": "claude",
                "hop": HOP_SHIM,
                "fallback_used": False,
                "prompt_sha256": "a",
                "response_sha256": "b",
                "latency_ms": 1,
                "hops_attempted": [HOP_SHIM],
            },
        }

    monkeypatch.setattr(uc, "map_catalogs", fake_map)
    app = FastAPI()
    uc.mount_if_enabled(app)
    client = TestClient(app)
    posted = client.post(
        "/v1/universal-connectors/catalog",
        json={
            "kind": "dynamodb",
            "connection": {"name": "iot-ddb", "password": SECRET},
            "options": {},
        },
    )
    assert posted.status_code == 200
    assert SECRET not in posted.text
    mapped = client.post(
        "/v1/universal-connectors/map",
        json={"catalogs": [cat.to_dict()]},
    )
    assert mapped.status_code == 200
    assert mapped.json()["provenance"]["hop"] == HOP_SHIM


def test_unknown_kind_is_typed() -> None:
    from dms_core.universal_connectors.base import extract_catalog

    with pytest.raises(ConnectorError) as exc:
        extract_catalog("oracle", {})
    assert exc.value.code == "unknown_kind:oracle"
