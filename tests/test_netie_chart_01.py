"""VIZ-01. Synthetic columns only. No held-out pack."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_EXEC = _ROOT / "packages/executor/dms_executor"
_CS = _EXEC / "chart_spec.py"
_NC = _EXEC / "netie_chart.py"


def _load():
    pkg = sys.modules.get("dms_executor")
    if pkg is None:
        pkg = types.ModuleType("dms_executor")
        pkg.__path__ = [str(_EXEC)]
        sys.modules["dms_executor"] = pkg
    if "dms_executor.chart_spec" not in sys.modules:
        spec = importlib.util.spec_from_file_location("dms_executor.chart_spec", _CS)
        if spec is None or spec.loader is None:
            raise RuntimeError("chart_spec module missing")
        cs = importlib.util.module_from_spec(spec)
        sys.modules["dms_executor.chart_spec"] = cs
        spec.loader.exec_module(cs)
    if "dms_executor.netie_chart" not in sys.modules:
        spec = importlib.util.spec_from_file_location("dms_executor.netie_chart", _NC)
        if spec is None or spec.loader is None:
            raise RuntimeError("netie_chart module missing")
        nc = importlib.util.module_from_spec(spec)
        sys.modules["dms_executor.netie_chart"] = nc
        spec.loader.exec_module(nc)
    return sys.modules["dms_executor.chart_spec"], sys.modules["dms_executor.netie_chart"]


@pytest.fixture
def mods():
    return _load()


def _rows():
    return [
        {"country": "SENTINEL_ALPHA", "day": "2026-01-01", "spend": 10, "qty": 2},
        {"country": "SENTINEL_BETA", "day": "2026-01-02", "spend": 4, "qty": 1},
    ]


def test_only_digit_one_enables(mods, monkeypatch: pytest.MonkeyPatch) -> None:
    _cs, nc = mods
    monkeypatch.delenv("DMS_NETIE_CHART", raising=False)
    assert nc.netie_chart_enabled() is False
    for raw in ("0", "true", "yes", "on", "2", ""):
        monkeypatch.setenv("DMS_NETIE_CHART", raw)
        assert nc.netie_chart_enabled() is False
    monkeypatch.setenv("DMS_NETIE_CHART", "1")
    assert nc.netie_chart_enabled() is True


def test_missing_column_is_refused_with_a_sentence(mods) -> None:
    cs, nc = mods
    profile = cs.column_profile(_rows())
    spec, err = nc.validate_netie_spec(
        {"type": "bar", "x": "missing", "y": ["spend"], "title": "Must not draw"},
        profile,
        "res_1",
    )
    assert spec is None
    assert err == "column 'missing' is not in the result (have: country, day, spend, qty)"


def test_wrong_result_id_is_refused(mods) -> None:
    cs, nc = mods
    profile = cs.column_profile(_rows())
    spec, err = nc.validate_netie_spec(
        {
            "type": "bar",
            "x": "country",
            "y": ["spend"],
            "title": "MY leads",
            "result_id": "other",
        },
        profile,
        "res_1",
    )
    assert spec is None
    assert err == "result_id does not match the stored result"


def test_valid_spec_stamps_result_id_and_drops_invented_numbers(mods) -> None:
    cs, nc = mods
    profile = cs.column_profile(_rows())
    spec, err = nc.validate_netie_spec(
        {
            "type": "bar",
            "x": "country",
            "y": "spend",
            "title": "Alpha is the larger market",
            "value": 99999,
            "result_id": "res_1",
        },
        profile,
        "res_1",
    )
    assert err is None
    assert spec is not None
    assert spec["result_id"] == "res_1"
    assert spec["title"] == "Alpha is the larger market"
    assert spec["y"] == ["spend"]
    assert "value" not in spec


def test_new_types_need_the_right_shape(mods) -> None:
    cs, nc = mods
    profile = cs.column_profile(_rows())
    heat, err = nc.validate_netie_spec(
        {
            "type": "heatmap",
            "x": "country",
            "y": ["spend"],
            "series": "day",
            "title": "Spend by country and day",
        },
        profile,
        "res_1",
    )
    assert err is None
    assert heat is not None
    assert heat["type"] == "heatmap"
    kpi, kpi_err = nc.validate_netie_spec(
        {"type": "kpi", "y": ["spend"], "title": "Total spend"},
        profile,
        "res_1",
    )
    assert kpi_err is None
    assert kpi is not None
    bad, bad_err = nc.validate_netie_spec(
        {"type": "scatter", "x": "country", "y": ["spend"], "title": "No"},
        profile,
        "res_1",
    )
    assert bad is None
    assert bad_err == "scatter needs a number x"


def test_prompt_has_no_cell_values(mods) -> None:
    cs, nc = mods
    profile = cs.column_profile(_rows())
    body = nc.request_body(profile, "res_1")
    blob = json.dumps(body)
    assert "SENTINEL_ALPHA" not in blob
    assert "10" not in blob
    assert body["role"] == "summarize"
    assert body["schema"] == "NetieChartSpec"
    assert "model" not in body
    user = json.loads(body["messages"][1]["content"])
    assert user["result_id"] == "res_1"
    assert user["row_count"] == 2


def test_flag_off_does_not_change_the_envelope(mods, monkeypatch: pytest.MonkeyPatch) -> None:
    cs, _nc = mods
    monkeypatch.delenv("DMS_NETIE_CHART", raising=False)
    monkeypatch.delenv("DMS_CHART_SPEC", raising=False)
    env = {
        "abstained": False,
        "rows": _rows(),
        "route": "generated",
        "chart": {"kind": "hbar", "x": "country", "y": "spend"},
        "audit_id": "aud_1",
    }
    assert cs.attach_chart_spec(env) is env
    assert "chart_spec" not in env
    assert "chart_error" not in env


def test_flag_on_invalid_column_sets_chart_error(mods, monkeypatch: pytest.MonkeyPatch) -> None:
    cs, nc = mods
    monkeypatch.setenv("DMS_NETIE_CHART", "1")

    def transport(_body):
        return {"type": "bar", "x": "missing", "y": ["spend"], "title": "No"}

    token = cs.bind_chart_transport(transport)
    try:
        out = nc.attach_netie_chart(
            {
                "abstained": False,
                "rows": _rows(),
                "route": "generated",
                "chart": {"kind": "hbar", "x": "country", "y": "spend"},
                "audit_id": "aud_1",
            }
        )
    finally:
        cs.reset_chart_transport(token)
    assert out["chart_error"] == (
        "column 'missing' is not in the result (have: country, day, spend, qty)"
    )
    assert "chart_spec" not in out
    assert out["chart"]["kind"] == "hbar"
    assert out["result_id"] == "aud_1"


def test_flag_on_valid_spec_attaches(mods, monkeypatch: pytest.MonkeyPatch) -> None:
    cs, _nc = mods
    monkeypatch.setenv("DMS_NETIE_CHART", "1")

    def transport(_body):
        return {
            "type": "area",
            "x": "day",
            "y": ["spend"],
            "title": "Spend moved by day",
            "result_id": "aud_1",
            "insights": [{"text": "Watch MY.", "owner": "Ops", "action": "Call the lane"}],
        }

    token = cs.bind_chart_transport(transport)
    try:
        out = cs.attach_chart_spec(
            {"abstained": False, "rows": _rows(), "route": "generated", "audit_id": "aud_1"}
        )
    finally:
        cs.reset_chart_transport(token)
    assert out["chart_spec"]["type"] == "area"
    assert out["chart_spec"]["result_id"] == "aud_1"
    assert out["chart_spec"]["insights"][0]["owner"] == "Ops"
    assert "chart_error" not in out


def test_result_id_prefers_stored_fields(mods) -> None:
    _cs, nc = mods
    assert nc.result_id_of({"result_id": "r", "audit_id": "a"}) == "r"
    assert nc.result_id_of({"audit_id": "a"}) == "a"
    assert nc.result_id_of({}) == "res_unknown"
