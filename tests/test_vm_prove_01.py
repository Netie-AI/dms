"""VM-PROVE-01: the pure parts of the prove driver and the steward preflight.

The stack-facing parts (grade52 --armed, scale_smoke at 1M rows, ss) are not run here.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


vp = _load("scripts/verify/vm_prove.py", "vm_prove")
pf = _load("scripts/ops/preflight_steward.py", "preflight_steward")
pre = _load("deploy/wheelhouse/prefetch.py", "prefetch")

GOOD = {
    "wrong": 0,
    "correct": 52,
    "latency": {"p50_ms": 900.0, "p95_ms": 2000.0, "cost_usd": 0.5, "cost_unknown": 0},
}
SCALE_OK = {
    1: {"p50_ms": 20.0, "p95_ms": 47.0},
    5: {"p50_ms": 50.0, "p95_ms": 112.0},
    20: {"p50_ms": 200.0, "p95_ms": 379.0},
}
LOOP = [
    {"host": "127.0.0.1", "port": 8090, "process": "python"},
    {"host": "0.0.0.0", "port": 443, "process": "nginx"},
]


def report(**kw):
    base = dict(live52=GOOD, estate10=GOOD, scale=SCALE_OK, listeners=LOOP)
    base.update(kw)
    return vp.build_report(**base)


def test_all_green_report_shape():
    r = report()
    assert r["ok"] is True and r["failures"] == []
    assert r["wrong"] == 0 and r["correct"] == 104
    assert r["p50_ms"] == 900.0 and r["p95_ms"] == 2000.0 and r["cost_usd"] == 1.0
    assert set(r) >= {
        "schema",
        "ok",
        "failures",
        "wrong",
        "correct",
        "p50_ms",
        "p95_ms",
        "cost_usd",
        "scale_smoke",
        "ports",
    }
    json.dumps(r)


def test_any_wrong_fails():
    r = report(estate10={**GOOD, "wrong": 1})
    assert not r["ok"] and r["wrong"] == 1
    assert any("WRONG 1" in f for f in r["failures"])


def test_unmeasured_is_never_a_pass():
    for kw in ({"live52": None}, {"estate10": None}, {"scale": None}, {"listeners": None}):
        assert not report(**kw)["ok"]


def test_missing_timing_is_a_failure():
    lat = {"p50_ms": None, "p95_ms": None, "cost_usd": 0.0, "cost_unknown": 3}
    r = report(live52={**GOOD, "latency": lat})
    assert not r["ok"] and r["cost_unknown_asks"] == 3


def test_scale_threshold_is_2x_of_47_112_379():
    assert vp.BASELINE_P95_MS == {1: 47.0, 5: 112.0, 20: 379.0}
    edge = {1: {"p95_ms": 94.0}, 5: {"p95_ms": 224.0}, 20: {"p95_ms": 758.0}}
    assert vp.check_scale(edge) == []
    over = {1: {"p95_ms": 94.1}, 5: {"p95_ms": 224.0}, 20: {"p95_ms": 758.1}}
    assert len(vp.check_scale(over)) == 2
    assert len(vp.check_scale({1: {"p95_ms": 1.0}})) == 2  # 5 and 20 missing


def test_parse_scale_output():
    text = (
        "rows=1000000 concurrency=1 samples=20 p50_ms=10.000 p95_ms=47.500\n"
        "rows=1000000 concurrency=5 samples=20 p50_ms=30.000 p95_ms=100.000\n"
        "rows=1000000 parent_opens=1 demo_opens=0\n"
    )
    got = vp.parse_scale_output(text)
    assert set(got) == {1, 5} and got[1]["p95_ms"] == 47.5


def test_summarise_capture_counts_unknown_cost():
    recs = [
        {"env": {"cost_usd": 0.25}, "timings": {"spans_ms": {"total": 100}}},
        {"env": {}, "timings": {"spans_ms": {"total": 300}}},
        {"env": {"cost_usd": True}},
    ]
    s = vp.summarise_capture(recs)
    assert s["cost_usd"] == 0.25 and s["cost_stamped"] == 1 and s["cost_unknown"] == 2
    assert s["p50_ms"] == 100 and s["p95_ms"] == 300 and s["timed"] == 2


def test_listener_scan():
    ss = (
        'LISTEN 0 511 0.0.0.0:443 0.0.0.0:* users:(("nginx",pid=1,fd=5))\n'
        'LISTEN 0 128 127.0.0.1:8090 0.0.0.0:* users:(("python",pid=2,fd=3))\n'
        'LISTEN 0 128 [::1]:5432 [::]:* users:(("postgres",pid=3,fd=3))\n'
    )
    assert vp.check_listeners(vp.parse_ss(ss)) == []
    bad = ss + 'LISTEN 0 128 0.0.0.0:5000 0.0.0.0:* users:(("python",pid=4,fd=3))\n'
    assert len(vp.check_listeners(vp.parse_ss(bad))) == 1
    unknown = ss + "LISTEN 0 128 [::]:22 [::]:*\n"
    assert len(vp.check_listeners(vp.parse_ss(unknown))) == 1
    assert vp.check_listeners(vp.parse_ss(unknown), allowed_ports=[22]) == []


def test_steward_preflight():
    assert pf.check("") == "steward_identity_unset"
    assert pf.check(None) == "steward_identity_unset"
    assert pf.check("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb") == "steward_identity_unset"
    assert pf.check("{BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB}") == "steward_identity_unset"
    assert pf.check("urn:uuid:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb") == "steward_identity_unset"
    assert pf.check("steward@example.com") == "steward_identity_invalid"
    assert pf.check("0b1f6f0e-52a4-4c7e-9c1a-7e5f1d0c2a11") is None


def test_steward_default_matches_the_route():
    from dms_api.routes.insight_proof import DEFAULT_ACTOR

    assert pf.SHIPPED_DEFAULT == DEFAULT_ACTOR


def test_steward_env_file(tmp_path):
    f = tmp_path / "dms.env"
    f.write_text(
        "CORTEX_URL=http://x\nDMS_ACTOR_USER_ID=bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb # default\n"
    )
    assert pf.main(["--env-file", str(f)]) == 1
    f.write_text("DMS_ACTOR_USER_ID=0b1f6f0e-52a4-4c7e-9c1a-7e5f1d0c2a11\n")
    assert pf.main(["--env-file", str(f)]) == 0


def test_prefetch_reads_extras_from_pyproject():
    reqs = pre.extras_requirements(ROOT / "pyproject.toml")
    assert any(r.lower().startswith("pyodbc") for r in reqs)
    assert any(r.lower().startswith("oracledb") for r in reqs)
    assert pre.EXTENSIONS == ("httpfs", "iceberg", "delta")


def test_shipped_units_bind_no_secret_and_use_only_two_placeholders():
    import re

    for f in (ROOT / "deploy" / "systemd").rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8")
            assert set(re.findall(r"@[A-Z_]+@", text)) <= {"@NETIE_PREFIX@", "@NETIE_USER@"}, f
    for f in (ROOT / "deploy" / "systemd" / "bin").glob("start-*.sh"):
        text = f.read_text(encoding="utf-8")
        assert "0.0.0.0" not in text, f
    assert "0.0.0.0" not in (ROOT / "deploy" / "nginx" / "netie-studio.conf").read_text(
        encoding="utf-8"
    )
