"""DMS-PYSBX-01: the analysis sandbox and its ``run_python`` agent tool.

Runs the local backend (the same bootstrap and guards as the container).
``DMS_PY_SANDBOX_PYTHON`` picks the interpreter; it defaults to this one,
which has duckdb and pyarrow. The container itself is a HUMAN_STOP check
(no Docker on the build host).
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
import threading
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from dms_executor import agent_tools, py_sandbox
from dms_executor.py_sandbox import SandboxLimits, container_run_args, run_analysis
from dms_executor.py_sandbox_boot import seccomp_program
from dms_executor.result_registry import ResultRegistry

PY = os.environ.get(py_sandbox.PYTHON_ENV) or sys.executable

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="seccomp and wait4 are Linux")


@pytest.fixture()
def reg(tmp_path: Path) -> ResultRegistry:
    return ResultRegistry(tmp_path / "results")


@pytest.fixture()
def sales(tmp_path: Path, reg: ResultRegistry) -> str:
    src = tmp_path / "sales.parquet"
    pq.write_table(
        pa.table(
            {
                "region": ["north", "south", "north", "east", "south", "north"],
                "amount": [10.0, 20.0, 30.0, 5.0, 7.5, 2.5],
            }
        ),
        src,
    )
    return reg.register_file(src, name="sales").result_id


def _run(code: str, reg: ResultRegistry, tmp_path: Path, inputs=None, **limits):  # type: ignore[no-untyped-def]
    lim = SandboxLimits(**{"timeout_s": 60.0, "threads": 2, **limits})
    return run_analysis(
        code,
        inputs or {},
        registry=reg,
        limits=lim,
        backend="local",
        python=PY,
        work_dir=tmp_path / "work",
    )


def _metrics(res: dict, reg: ResultRegistry, name: str) -> dict:  # type: ignore[type-arg]
    rec = next(o for o in res["outputs"] if o["name"] == name)
    stored = reg.get(rec["result_id"])
    assert stored is not None
    return json.loads(Path(stored.path).read_text(encoding="utf-8"))


# --- Accept 1: a network call is blocked ----------------------------------------


class _Listener:
    """A TCP server on loopback that counts the connections it accepts."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self._stop = False
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            self.accepted += 1
            conn.close()

    def close(self) -> None:
        self._stop = True
        self._t.join(2)
        self.sock.close()


def test_network_call_blocked_python_kernel_and_duckdb(reg, tmp_path):  # type: ignore[no-untyped-def]
    srv = _Listener()
    try:
        # Control: the same connection from the host reaches the listener.
        socket.create_connection(("127.0.0.1", srv.port), timeout=2).close()
        code = f"""
import ctypes, json, os, socket, urllib.request
import duckdb
seen = {{}}
try:
    socket.create_connection(("127.0.0.1", {srv.port}), timeout=2)
    seen["python_socket"] = "connected"
except Exception as exc:
    seen["python_socket"] = type(exc).__name__
try:
    urllib.request.urlopen("http://127.0.0.1:{srv.port}/", timeout=2)
    seen["urllib"] = "connected"
except Exception as exc:
    seen["urllib"] = type(exc).__name__
libc = ctypes.CDLL(None, use_errno=True)
fd = libc.socket(2, 1, 0)  # AF_INET, SOCK_STREAM straight to the kernel
seen["raw_socket_fd"] = fd
seen["raw_socket_errno"] = ctypes.get_errno()
seen["raw_unix_fd"] = libc.socket(1, 1, 0)
for label, sql in [
    ("duckdb_http", "SELECT * FROM read_csv('http://127.0.0.1:{srv.port}/x.csv')"),
    ("duckdb_install", "INSTALL httpfs"),
]:
    try:
        duckdb.sql(sql).fetchall()
        seen[label] = "ran"
    except Exception as exc:
        seen[label] = type(exc).__name__
try:
    con = duckdb.connect(config={{"enable_external_access": True}})
    con.sql("SET enable_external_access = true")
    seen["duckdb_unlock"] = "ran"
except Exception as exc:
    seen["duckdb_unlock"] = type(exc).__name__
with open(os.path.join(OUT, "net.json"), "w") as fh:
    json.dump(seen, fh)
print("probes done")
"""
        res = _run(code, reg, tmp_path)
    finally:
        srv.close()
    assert res["ok"], res
    assert res["stdout"].strip() == "probes done"
    assert res["guards"]["network"] == "seccomp"
    seen = _metrics(res, reg, "net")
    assert seen["python_socket"] == "PermissionError"
    assert seen["urllib"] in {"PermissionError", "URLError"}
    assert seen["raw_socket_fd"] == -1 and seen["raw_socket_errno"] == 13  # EACCES
    assert seen["raw_unix_fd"] == -1
    assert seen["duckdb_http"] != "ran"
    assert seen["duckdb_install"] != "ran"
    assert seen["duckdb_unlock"] != "ran"
    # The listener saw only the host control connection, nothing from the sandbox.
    assert srv.accepted == 1


def test_processes_blocked_and_not_root(reg, tmp_path):  # type: ignore[no-untyped-def]
    code = """
import ctypes, json, os, subprocess
seen = {"uid": os.getuid(), "euid": os.geteuid()}
try:
    subprocess.run(["true"])
    seen["subprocess"] = "ran"
except Exception as exc:
    seen["subprocess"] = type(exc).__name__
libc = ctypes.CDLL(None, use_errno=True)
pid = libc.fork()
if pid == 0:
    os._exit(0)
seen["fork"] = pid
seen["execv"] = libc.execv(b"/bin/true", None)
json.dump(seen, open(os.path.join(OUT, "proc.json"), "w"))
"""
    res = _run(code, reg, tmp_path)
    assert res["ok"], res
    seen = _metrics(res, reg, "proc")
    assert seen["uid"] != 0 and seen["euid"] != 0
    assert seen["subprocess"] == "PermissionError"
    assert seen["fork"] == -1
    assert seen["execv"] == -1


# --- read-only results, writes confined ------------------------------------------


def test_inputs_read_only_and_writes_confined(reg, sales, tmp_path):  # type: ignore[no-untyped-def]
    path = reg.get(sales).path  # type: ignore[union-attr]
    before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    outside = tmp_path / "outside.txt"
    code = f"""
import json, os, duckdb
seen = {{}}
for label, fn in [
    ("append_input", lambda: open(INPUTS["sales"], "ab").write(b"x")),
    ("write_outside", lambda: open({str(outside)!r}, "w").write("x")),
    ("remove_input", lambda: os.remove(INPUTS["sales"])),
    ("duckdb_copy_over_input", lambda: duckdb.sql(
        "COPY (SELECT 1 AS a) TO '" + INPUTS["sales"] + "' (FORMAT parquet)")),
    ("duckdb_read_host", lambda: duckdb.sql("SELECT * FROM read_text('/etc/hostname')").fetchall()),
]:
    try:
        fn()
        seen[label] = "ran"
    except Exception as exc:
        seen[label] = type(exc).__name__
json.dump(seen, open(os.path.join(OUT, "ro.json"), "w"))
"""
    res = _run(code, reg, tmp_path, inputs={"sales": sales})
    assert res["ok"], res
    seen = _metrics(res, reg, "ro")
    assert all(v != "ran" for v in seen.values()), seen
    assert not outside.exists()
    assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == before


# --- limits -------------------------------------------------------------------


def test_timeout_kills_and_registers_nothing(reg, tmp_path):  # type: ignore[no-untyped-def]
    code = (
        "import os\n"
        "open(os.path.join(OUT, 'partial.json'), 'w').write('{}')\n"
        "while True:\n"
        "    pass\n"
    )
    res = _run(code, reg, tmp_path, timeout_s=2.0)
    assert not res["ok"]
    assert res["code"] == "timeout"
    assert res["outputs"] == []
    assert 2.0 <= res["wall_s"] < 10.0
    assert reg.list() == []


def test_memory_limit_kills_over_the_cap(reg, tmp_path):  # type: ignore[no-untyped-def]
    cap = 512 * 1024**2
    code = (
        "chunks = []\n"
        "for _ in range(64):\n"
        "    chunks.append(bytearray(32 * 1024 * 1024))\n"  # 2 GiB, touched
        "print('survived')\n"
    )
    res = _run(code, reg, tmp_path, memory_bytes=cap)
    assert not res["ok"]
    assert res["code"] == "memory_limit"
    assert "survived" not in res["stdout"]
    assert res["outputs"] == []


def test_peak_rss_recorded_under_the_cap(reg, sales, tmp_path):  # type: ignore[no-untyped-def]
    res = _run("x = bytearray(64 * 1024 * 1024)\n", reg, tmp_path, memory_bytes=1024**3)
    assert res["ok"], res
    assert 64 * 1024**2 < res["peak_rss_bytes"] < 1024**3
    assert res["peak_source"] == "wait4_ru_maxrss"


# --- Accept 3: outputs registered as results --------------------------------------


def test_outputs_registered_as_results(reg, sales, tmp_path):  # type: ignore[no-untyped-def]
    code = """
import json, os, duckdb
src = INPUTS["sales"]
duckdb.sql(f\"\"\"COPY (SELECT region, SUM(amount) AS total, COUNT(*) AS n
    FROM read_parquet('{src}') GROUP BY region ORDER BY region)
    TO '{OUT}/by_region.parquet' (FORMAT parquet)\"\"\")
total = duckdb.sql(f"SELECT SUM(amount) FROM read_parquet('{src}')").fetchall()[0][0]
json.dump({"grand_total": total}, open(os.path.join(OUT, "metrics.json"), "w"))
print("total", total)
"""
    res = _run(code, reg, tmp_path, inputs={"sales": sales})
    assert res["ok"], res
    assert res["stdout"].strip() == "total 75.0"
    by_name = {o["name"]: o for o in res["outputs"]}
    assert set(by_name) == {"by_region", "metrics"}
    table = by_name["by_region"]
    assert table["kind"] == "table"
    assert table["row_count"] == 3
    assert [c["name"] for c in table["columns"]] == ["region", "total", "n"]
    assert table["source"]["kind"] == "py_sandbox"
    assert table["source"]["run_id"] == res["run_id"]
    assert table["source"]["inputs"] == {"sales": sales}
    assert "path" not in table  # never handed to the model
    stored = reg.get(table["result_id"])
    assert stored is not None
    data = Path(stored.path).read_bytes()
    assert hashlib.sha256(data).hexdigest() == table["sha256"]
    rows = pq.read_table(stored.path).to_pylist()
    assert rows == [
        {"region": "east", "total": 5.0, "n": 1},
        {"region": "north", "total": 42.5, "n": 3},
        {"region": "south", "total": 27.5, "n": 2},
    ]
    assert _metrics(res, reg, "metrics") == {"grand_total": 75.0}
    # A registered output is itself a valid input to the next run.
    again = _run(
        "import duckdb\n"
        "rows = duckdb.sql(f\"SELECT SUM(n) FROM read_parquet('{INPUTS['t']}')\").fetchall()\n"
        "print(rows[0][0])\n",
        reg,
        tmp_path,
        inputs={"t": table["result_id"]},
    )
    assert again["ok"], again
    assert again["stdout"].strip() == "6"


def test_invalid_output_registers_nothing(reg, tmp_path):  # type: ignore[no-untyped-def]
    code = (
        "import os\n"
        "open(os.path.join(OUT, 'ok.json'), 'w').write('{}')\n"
        "open(os.path.join(OUT, 'notes.exe'), 'w').write('x')\n"
    )
    res = _run(code, reg, tmp_path)
    assert res["code"] == "output_invalid"
    assert "notes.exe" in res["error"]
    assert reg.list() == []


def test_user_error_comes_back_with_traceback(reg, tmp_path):  # type: ignore[no-untyped-def]
    code = "import os\nopen(os.path.join(OUT, 'a.json'), 'w').write('{}')\n1/0\n"
    res = _run(code, reg, tmp_path)
    assert res["code"] == "user_error"
    assert "ZeroDivisionError" in res["stderr"]
    assert reg.list() == []


def test_unknown_input_is_refused(reg, tmp_path):  # type: ignore[no-untyped-def]
    res = _run("print(1)", reg, tmp_path, inputs={"t": "res_doesnotexist"})
    assert res["code"] == "bad_input"
    res = _run("print(1)", reg, tmp_path, inputs={"not-ident": "res_x"})
    assert res["code"] == "bad_input"


def test_docker_backend_fails_closed_without_runtime(reg, monkeypatch, tmp_path):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(py_sandbox, "runtime_bin", lambda: None)
    res = run_analysis("print(1)", {}, registry=reg, backend="docker", work_dir=tmp_path)
    assert res["code"] == "runtime_missing"
    assert not res["ok"]


# --- container definition --------------------------------------------------------


def test_container_args_hold_the_limits() -> None:
    args = container_run_args(
        "docker",
        image="img",
        name="n",
        limits=SandboxLimits(memory_bytes=4 * 1024**3, threads=4),
        inputs={"sales": "/r/res_1/data.parquet"},
        out_dir="/w/out",
        scratch_dir="/w/scratch",
        job_dir="/w/job",
        env={"HOME": "/scratch"},
    )
    joined = " ".join(args)
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--user") + 1] == "65534:65534"
    assert "--read-only" in args
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert args[args.index("--memory") + 1] == str(4 * 1024**3)
    assert args[args.index("--memory-swap") + 1] == str(4 * 1024**3)
    assert "type=bind,src=/r/res_1/data.parquet,dst=/in/sales.parquet,readonly" in joined
    assert "type=bind,src=/w/job,dst=/job,readonly" in joined
    assert "-v" not in args  # no implicit volume, no host path besides the three above
    assert args[-5:] == ["python", "-I", "-B", py_sandbox.BOOT_IN_IMAGE, "/job/config.json"]


def test_dockerfile_matches_runner() -> None:
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "deploy/sandbox/Dockerfile").read_text(encoding="utf-8")
    reqs = (root / "deploy/sandbox/requirements.txt").read_text(encoding="utf-8")
    assert "USER 65534:65534" in dockerfile
    assert py_sandbox.BOOT_IN_IMAGE in dockerfile
    for lib in (
        "duckdb",
        "polars",
        "pandas",
        "statsforecast",
        "statsmodels",
        "scikit-learn",
        "lightgbm",
    ):
        assert any(line.startswith(lib + "==") for line in reqs.splitlines()), lib
    compose = (root / "deploy/sandbox/compose.yaml").read_text(encoding="utf-8")
    assert "network_mode: none" in compose
    assert 'user: "65534:65534"' in compose


def test_container_outputs_are_copied_not_moved(reg, tmp_path):  # type: ignore[no-untyped-def]
    # Container outputs are owned by uid 65534; the registry keeps its own copy.
    out = tmp_path / "out"
    out.mkdir()
    pq.write_table(pa.table({"a": [1, 2]}), out / "t.parquet")
    res = py_sandbox._register_outputs(out, reg, "sbx_x", "code", {}, {"backend": "docker"})
    assert res["ok"], res
    (rec,) = res["outputs"]
    assert rec["row_count"] == 2
    assert (out / "t.parquet").exists()
    stored = reg.get(rec["result_id"])
    assert stored is not None and Path(stored.path).stat().st_uid == os.getuid()


def test_seccomp_program_builds_for_both_arches() -> None:
    for machine in ("x86_64", "aarch64"):
        prog = seccomp_program(machine)
        assert len(prog) % 8 == 0 and 8 < len(prog) // 8 < 4096
    with pytest.raises(KeyError):
        seccomp_program("mips")


# --- the agent tool ---------------------------------------------------------------


def test_tool_off_by_default(reg) -> None:  # type: ignore[no-untyped-def]
    assert agent_tools.agent_tools({}) == []
    block = agent_tools.call_tool(
        "tu_1", "run_python", {"code": "print(1)", "inputs": []}, registry=reg, env={}
    )
    assert block["is_error"] is True
    assert json.loads(block["content"])["code"] == "unknown_tool"


def test_tool_definition_is_strict() -> None:
    tools = agent_tools.agent_tools({"DMS_PY_SANDBOX": "1"})
    assert [t["name"] for t in tools] == ["run_python"]
    spec = tools[0]
    assert spec["strict"] is True
    schema = spec["input_schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["inputs"]["items"]["additionalProperties"] is False
    assert len(spec["description"].split(". ")) >= 4


def test_tool_call_runs_and_returns_result_ids(reg, sales, tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setenv(py_sandbox.PYTHON_ENV, PY)
    monkeypatch.setenv(py_sandbox.WORK_ENV, str(tmp_path / "work"))
    code = (
        "import duckdb\n"
        'duckdb.sql(f"COPY (SELECT region, SUM(amount) AS total '
        "FROM read_parquet('{INPUTS['s']}') GROUP BY region) "
        "TO '{OUT}/totals.parquet' (FORMAT parquet)\")\n"
    )
    block = agent_tools.call_tool(
        "tu_9",
        "run_python",
        {"code": code, "inputs": [{"name": "s", "result_id": sales}]},
        registry=reg,
        limits=SandboxLimits(timeout_s=60.0, threads=2),
        backend="local",
        env={"DMS_PY_SANDBOX": "1"},
    )
    assert block["type"] == "tool_result" and block["tool_use_id"] == "tu_9"
    assert block["is_error"] is False, block
    body = json.loads(block["content"])
    (out,) = body["outputs"]
    assert out["name"] == "totals" and out["row_count"] == 3
    assert str(tmp_path) not in block["content"]  # no host path reaches the model
    stored = reg.get(out["result_id"])
    assert stored is not None
    assert sorted(r["total"] for r in pq.read_table(stored.path).to_pylist()) == [5.0, 27.5, 42.5]


def test_tool_rejects_bad_input(reg) -> None:  # type: ignore[no-untyped-def]
    env = {"DMS_PY_SANDBOX": "1"}
    for bad in (
        {"code": 1, "inputs": []},
        {"code": "x", "inputs": "res_1"},
        {"code": "x", "inputs": [{"name": "a"}]},
        {"code": "x", "inputs": [], "network": True},
        {"code": "x", "inputs": [{"name": "a", "result_id": "r"}, {"name": "a", "result_id": "q"}]},
    ):
        block = agent_tools.call_tool("tu", "run_python", bad, registry=reg, env=env)
        assert block["is_error"] is True
        assert json.loads(block["content"])["code"] == "bad_input"
