"""FM-04 / FM-12: SourceConfig safety, universal connector dispatch, shim timeouts."""

from __future__ import annotations

import pytest
from dms_executor import connectors, plain_path, shim_timeout
from dms_executor.connectors import ConnectProbeError
from dms_executor.db_connector import (
    SourceConfig,
    SourceConnectionError,
    connect,
    source_config_from_mapping,
)

PROBE = dict(
    kind="mongodb", host="h", port=27017, database="d", user="u", password="p"
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in (
        "DMS_UNIVERSAL_CONNECTORS_V2",
        "DMS_SHIM_RESILIENT_TIMEOUT",
        "DMS_PLAIN_FIRST_CALL_S",
    ):
        monkeypatch.delenv(name, raising=False)
    connectors.clear_universal_adapters()
    connectors.set_probe_override(None)
    yield
    connectors.clear_universal_adapters()


# ------------------------------------------------------------ SourceConfig
def test_username_alias_maps_to_user():
    cfg = source_config_from_mapping(
        {
            "kind": "postgres",
            "hostname": "h",
            "dbname": "d",
            "username": "u",
            "pwd": "s3cr3t-pwd",
        }
    )
    assert (cfg.kind, cfg.host, cfg.database, cfg.user, cfg.password) == (
        "postgresql", "h", "d", "u", "s3cr3t-pwd",
    )
    assert "s3cr3t-pwd" not in repr(cfg)


def test_direct_username_kwarg_still_raises_typeerror():
    # Contract of the dataclass is unchanged; the factory is the tolerant door.
    with pytest.raises(TypeError):
        SourceConfig(kind="mysql", host="h", database="d", user="u", username="x")  # type: ignore[call-arg]


@pytest.mark.parametrize("bad", ["bogus", "port_str"])
def test_unknown_field_is_value_error(bad):
    raw = {"kind": "mysql", "host": "h", "database": "d", "user": "u", bad: "x"}
    with pytest.raises(ValueError, match="unknown source config field"):
        source_config_from_mapping(raw)


def test_callable_value_is_value_error_not_str_not_callable():
    raw = {"kind": "mysql", "host": "h", "database": "d", "user": "u", "password": str.upper}
    with pytest.raises(ValueError, match="plain value"):
        source_config_from_mapping(raw)


def test_callable_kind_is_value_error_not_typeerror():
    with pytest.raises(ValueError, match="plain value"):
        source_config_from_mapping({"kind": print, "host": "h", "database": "d", "user": "u"})
    with pytest.raises(ValueError, match="unsupported source kind"):
        SourceConfig(kind=["x"], host="h", database="d", user="u")  # type: ignore[arg-type]


def test_non_string_fields_and_port():
    base = {"kind": "mysql", "host": "h", "database": "d", "user": "u"}
    with pytest.raises(ValueError, match="'host' must be a string"):
        source_config_from_mapping({**base, "host": 5})
    with pytest.raises(ValueError, match="'port'"):
        source_config_from_mapping({**base, "port": "abc"})
    with pytest.raises(ValueError, match="'port'"):
        source_config_from_mapping({**base, "port": True})
    assert source_config_from_mapping({**base, "port": "3307"}).resolved_port == 3307


def test_mapping_required_and_duplicates():
    with pytest.raises(ValueError, match="mapping"):
        source_config_from_mapping("kind=mysql")
    with pytest.raises(ValueError, match="duplicate"):
        source_config_from_mapping(
            {"kind": "mysql", "host": "h", "database": "d", "user": "u", "username": "v"}
        )


def test_sqlite_needs_no_host(tmp_path):
    cfg = source_config_from_mapping({"kind": "sqlite3", "database": str(tmp_path / "a.db")})
    assert cfg.kind == "sqlite"


# ------------------------------------------------------- connector dispatch
@pytest.mark.parametrize("kind", ["mongodb", "d1", "dynamodb", "salesforce"])
def test_universal_kind_flag_off_is_clean_value_error(kind):
    with pytest.raises(ValueError, match="unsupported source kind"):
        source_config_from_mapping({"kind": kind, "host": "h", "database": "d", "user": "u"})


@pytest.mark.parametrize("kind", ["mongodb", "d1", "dynamodb", "salesforce"])
def test_universal_kind_flag_on_raises_connection_error(monkeypatch, kind):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")
    with pytest.raises(SourceConnectionError, match="universal connector registry"):
        source_config_from_mapping({"kind": kind, "host": "h", "database": "d", "user": "u"})


def test_sql_kinds_unchanged_with_flag_on(monkeypatch):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")
    cfg = source_config_from_mapping({"kind": "mariadb", "host": "h", "database": "d", "user": "u"})
    assert cfg.kind == "mysql"
    assert cfg.describe() == "mysql://h:3306/d"


def test_probe_flag_off_does_not_use_adapter(monkeypatch):
    called = []
    connectors.register_universal_adapter("mongodb", lambda **k: called.append(k) or {})
    # Off: falls to the legacy path, which has no driver for mongodb.
    with pytest.raises(ConnectProbeError):
        connectors.probe_source(**PROBE)
    assert called == []


def test_probe_flag_on_no_adapter_is_typed_unavailable(monkeypatch):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")
    with pytest.raises(ConnectProbeError) as err:
        connectors.probe_source(**PROBE)
    assert err.value.code == "connector_unavailable"
    assert not isinstance(err.value, TypeError)


def test_probe_flag_on_adapter_connects(monkeypatch):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")
    seen = {}

    def adapter(**kw):
        seen.update(kw)
        return {"server_version": "7.0", "tables": ["orders", "customers"]}

    connectors.register_universal_adapter("MongoDB", adapter)
    out = connectors.probe_source(**PROBE)
    assert out["ok"] is True
    assert out["tables"] == ["orders", "customers"]
    assert out["tables_visible"] == 2
    assert out["server_version"] == "7.0"
    assert seen["database"] == "d"


def test_probe_adapter_failure_is_typed_not_raw(monkeypatch):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")

    def boom(**_kw):
        raise TypeError("'str' object is not callable")

    connectors.register_universal_adapter("d1", boom)
    with pytest.raises(ConnectProbeError):
        connectors.probe_source(**{**PROBE, "kind": "d1"})


def test_probe_adapter_bad_return_is_unavailable(monkeypatch):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")
    connectors.register_universal_adapter("dynamodb", lambda **_k: "nope")
    with pytest.raises(ConnectProbeError) as err:
        connectors.probe_source(**{**PROBE, "kind": "dynamodb"})
    assert err.value.code == "connector_unavailable"


def test_register_rejects_bad_adapter_and_kind():
    with pytest.raises(ValueError, match="not_callable"):
        connectors.register_universal_adapter("mongodb", "not a function")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="kind_unsupported"):
        connectors.register_universal_adapter("postgresql", lambda **k: {})


def test_sql_probe_untouched_with_flag_on(monkeypatch):
    monkeypatch.setenv("DMS_UNIVERSAL_CONNECTORS_V2", "1")
    seen = []
    connectors.set_probe_override(lambda **kw: seen.append(kw["kind"]) or {"ok": True})
    assert connectors.probe_source(**{**PROBE, "kind": "postgresql"}) == {"ok": True}
    assert seen == ["postgresql"]


def test_connect_unknown_kind_message_stable():
    cfg = SourceConfig(kind="sqlite", host="", database="x.db", user="")
    object.__setattr__(cfg, "kind", "mongodb")
    with pytest.raises(SourceConnectionError, match="unsupported source kind"):
        with connect(cfg):
            pass


# --------------------------------------------------------------- shim timeout
def test_flag_off_default_is_three_seconds():
    assert plain_path.first_call_s() == 3.0
    assert shim_timeout.first_call_s(3.0) == 3.0


def test_flag_off_env_override_unchanged(monkeypatch):
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "7.5")
    assert plain_path.first_call_s() == 7.5
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", "nope")
    assert plain_path.first_call_s() == 3.0


def test_flag_on_default_covers_slow_shim(monkeypatch):
    monkeypatch.setenv("DMS_SHIM_RESILIENT_TIMEOUT", "1")
    assert plain_path.first_call_s() == 45.0
    assert plain_path.first_call_s() > 33.0


@pytest.mark.parametrize("raw,expected", [("20", 20.0), ("9999", 300.0), ("0", 45.0),
                                           ("-1", 45.0), ("nan", 45.0), ("inf", 45.0), ("x", 45.0)])
def test_flag_on_env_handling(monkeypatch, raw, expected):
    monkeypatch.setenv("DMS_SHIM_RESILIENT_TIMEOUT", "1")
    monkeypatch.setenv("DMS_PLAIN_FIRST_CALL_S", raw)
    assert plain_path.first_call_s() == expected


@pytest.mark.parametrize("val", ["true", "0", "yes", ""])
def test_flag_only_digit_one(monkeypatch, val):
    monkeypatch.setenv("DMS_SHIM_RESILIENT_TIMEOUT", val)
    assert plain_path.first_call_s() == 3.0


def test_pipe_retry_off_runs_once(monkeypatch):
    n = []

    def fn():
        n.append(1)
        raise BrokenPipeError(32, "Broken pipe")

    with pytest.raises(BrokenPipeError):
        shim_timeout.call_with_pipe_retry(fn)
    assert len(n) == 1


def test_pipe_retry_on_recovers(monkeypatch):
    monkeypatch.setenv("DMS_SHIM_RESILIENT_TIMEOUT", "1")
    n = []

    def fn():
        n.append(1)
        if len(n) == 1:
            raise BrokenPipeError(32, "Broken pipe")
        return "ok"

    assert shim_timeout.call_with_pipe_retry(fn) == "ok"
    assert len(n) == 2


def test_pipe_retry_on_gives_up_and_ignores_other_errors(monkeypatch):
    monkeypatch.setenv("DMS_SHIM_RESILIENT_TIMEOUT", "1")
    n = []

    def pipe():
        n.append(1)
        raise ConnectionResetError()

    with pytest.raises(ConnectionResetError):
        shim_timeout.call_with_pipe_retry(pipe, retries=2)
    assert len(n) == 3

    def other():
        raise ValueError("x")

    with pytest.raises(ValueError):
        shim_timeout.call_with_pipe_retry(other)


def test_guarded_first_hop_gets_slow_shim_budget_and_retries(monkeypatch):
    monkeypatch.setenv("DMS_SHIM_RESILIENT_TIMEOUT", "1")
    calls = []

    def fake_ov_chat(messages, *, tools=None, timeout=None, **kw):
        calls.append(timeout)
        if len(calls) == 1:
            raise BrokenPipeError(32, "Broken pipe")
        return {"content": "answer"}

    monkeypatch.setattr(plain_path, "ov_chat", fake_ov_chat)
    reply = plain_path._guarded_ov()([{"role": "user", "content": "hi"}])
    assert reply == {"content": "answer"}
    assert calls == [45.0, 45.0]


def test_guarded_first_hop_flag_off_keeps_three_seconds(monkeypatch):
    calls = []

    def fake_ov_chat(messages, *, tools=None, timeout=None, **kw):
        calls.append(timeout)
        return {"content": "x"}

    monkeypatch.setattr(plain_path, "ov_chat", fake_ov_chat)
    plain_path._guarded_ov()([{"role": "user", "content": "hi"}])
    assert calls == [3.0]
