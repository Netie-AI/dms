"""Python analysis sandbox (DMS-PYSBX-01).

The model writes analysis code (DuckDB, Polars, pandas, statsforecast,
statsmodels, scikit-learn, LightGBM). DMS runs it with limits and registers
what it writes as results. DMS does not write the analysis.

Limits, both backends:

- no network: seccomp denies every ``socket`` syscall (``py_sandbox_boot``);
  the container also runs with ``--network none``;
- non-root: the container runs as 65534; the local runner drops to 65534
  when started as root, and the bootstrap refuses uid 0;
- read-only results: inputs are registered result files, mounted ``:ro`` in
  the container and kept read-only by Landlock and file mode locally; their
  size, mtime and inode are checked after the run;
- memory: ``--memory``/``--memory-swap`` in the container. Locally the
  resident set is sampled every 50 ms and the run is killed over the limit,
  and the kernel's peak RSS (``wait4``) above the limit fails the run even
  when it finished. New processes are denied, so that peak is the whole run;
- time: a wall clock kill, and ``RLIMIT_CPU`` as a backstop.

Backends: ``docker`` (Docker or Podman with the ``deploy/sandbox`` image) and
``local`` (a subprocess with the same guards, for tests and dev hosts).
Product use is the container. ``local`` runs only when asked for by argument
or ``DMS_PY_SANDBOX_BACKEND=local``. No runtime means ``runtime_missing``:
fail closed, never an unguarded host process.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_executor.result_registry import KINDS, ResultRecord, ResultRegistry

#: Default off: only the digit 1 lists ``run_python`` (agent_tools).
FLAG_ENV = "DMS_PY_SANDBOX"
#: Swap: ``docker`` (Docker or Podman) or ``local`` (dev and test hosts).
BACKEND_ENV = "DMS_PY_SANDBOX_BACKEND"
#: Swap: another image with the same bootstrap path and libraries.
IMAGE_ENV = "DMS_PY_SANDBOX_IMAGE"
#: Local backend interpreter. Swap: any venv from deploy/sandbox/requirements.txt.
PYTHON_ENV = "DMS_PY_SANDBOX_PYTHON"
#: Per-run work dirs (spill lives here). Swap: a larger or faster disk.
WORK_ENV = "DMS_PY_SANDBOX_DIR"
DEFAULT_IMAGE = "netie/dms-pysbx:0.1.0"
BOOT = Path(__file__).with_name("py_sandbox_boot.py")
BOOT_IN_IMAGE = "/opt/dms/py_sandbox_boot.py"
STATUS_MARK = "DMS_SBX_STATUS "
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_OUT_CAP = 4000
_MAX_OUTPUTS = 32
_POLL_S = 0.05
_NOBODY = 65534

GiB = 1024**3


@dataclass(frozen=True)
class SandboxLimits:
    memory_bytes: int = 4 * GiB
    timeout_s: float = 300.0
    threads: int = 4
    #: DuckDB buffer pool as a share of ``memory_bytes``. The rest is Python,
    #: Arrow buffers and DuckDB working memory outside the pool.
    duckdb_share: float = 0.6
    max_file_bytes: int = 16 * GiB
    max_open_files: int = 1024
    require_landlock: bool = False

    @property
    def duckdb_memory_bytes(self) -> int:
        return int(self.memory_bytes * self.duckdb_share)


def enabled(env: dict[str, str] | None = None) -> bool:
    src = os.environ if env is None else env
    return str(src.get(FLAG_ENV, "")).strip() == "1"


def _tail(text: str, cap: int = _OUT_CAP) -> tuple[str, bool]:
    if len(text) <= cap:
        return text, False
    return text[-cap:], True


def _split_status(stderr: str) -> tuple[str, dict[str, Any]]:
    status: dict[str, Any] = {}
    kept: list[str] = []
    for line in stderr.splitlines():
        if line.startswith(STATUS_MARK):
            try:
                status = json.loads(line[len(STATUS_MARK) :])
            except json.JSONDecodeError:
                status = {}
            continue
        kept.append(line)
    return "\n".join(kept).strip(), status


def _fingerprint(path: Path) -> tuple[int, int, int]:
    st = path.stat()
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def child_env(scratch: str, threads: int) -> dict[str, str]:
    """Env for the sandboxed process. Nothing from the host env is copied."""
    n = str(max(1, threads))
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": scratch,
        "TMPDIR": scratch,
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "MPLCONFIGDIR": scratch,
        "NUMBA_CACHE_DIR": scratch,
        "OMP_NUM_THREADS": n,
        "OPENBLAS_NUM_THREADS": n,
        "MKL_NUM_THREADS": n,
        "NUMBA_NUM_THREADS": n,
        "POLARS_MAX_THREADS": n,
        "RAYON_NUM_THREADS": n,
    }


def runtime_bin() -> str | None:
    """Docker or Podman when its daemon answers; otherwise ``None``."""
    for name in ("docker", "podman"):
        path = shutil.which(name)
        if not path:
            continue
        try:
            proc = subprocess.run(
                [path, "info"], capture_output=True, text=True, timeout=5, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return path
    return None


def container_run_args(
    runtime: str,
    *,
    image: str,
    name: str,
    limits: SandboxLimits,
    inputs: dict[str, str],
    out_dir: str,
    scratch_dir: str,
    job_dir: str,
    env: dict[str, str],
) -> list[str]:
    """``docker run`` argv. No network, non-root, read-only root and inputs."""
    mem = str(limits.memory_bytes)
    args = [
        runtime,
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--user",
        f"{_NOBODY}:{_NOBODY}",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "256",
        "--memory",
        mem,
        "--memory-swap",
        mem,
        "--cpus",
        str(max(1, limits.threads)),
        "--ulimit",
        f"nofile={limits.max_open_files}:{limits.max_open_files}",
        "--ulimit",
        f"fsize={limits.max_file_bytes}:{limits.max_file_bytes}",
        "--ulimit",
        "core=0:0",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=64m",
        "--mount",
        f"type=bind,src={job_dir},dst=/job,readonly",
        "--mount",
        f"type=bind,src={out_dir},dst=/out",
        "--mount",
        f"type=bind,src={scratch_dir},dst=/scratch",
    ]
    for key, host in sorted(inputs.items()):
        args += ["--mount", f"type=bind,src={host},dst=/in/{key}.parquet,readonly"]
    for key in sorted(env):
        args += ["-e", f"{key}={env[key]}"]
    args += [image, "python", "-I", "-B", BOOT_IN_IMAGE, "/job/config.json"]
    return args


def _limit_child(limits: SandboxLimits, as_root: bool) -> Any:
    cpu = int(limits.timeout_s * max(1, limits.threads)) + 5

    def apply() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits.max_file_bytes, limits.max_file_bytes))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (limits.max_open_files, limits.max_open_files))
        if as_root:
            os.setgroups([])
            os.setgid(_NOBODY)
            os.setuid(_NOBODY)

    return apply


def _rss_bytes(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return 0
    return 0


def _kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run_local(
    python: str, cfg_path: Path, env: dict[str, str], limits: SandboxLimits, logs: Path
) -> dict[str, Any]:
    as_root = os.geteuid() == 0
    started = time.monotonic()
    with (logs / "stdout.txt").open("wb") as out, (logs / "stderr.txt").open("wb") as err:
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            [python, "-I", "-B", str(BOOT), str(cfg_path)],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            env=env,
            cwd=env["HOME"],
            start_new_session=True,
            close_fds=True,
            preexec_fn=_limit_child(limits, as_root),  # noqa: PLW1509 - rlimits need it
        )
    killed = ""
    sampled_peak = 0
    status = 0
    rusage = None
    while True:
        pid, status, rusage = os.wait4(proc.pid, os.WNOHANG)
        if pid == proc.pid:
            break
        rss = _rss_bytes(proc.pid)
        sampled_peak = max(sampled_peak, rss)
        if rss > limits.memory_bytes:
            killed = "memory_limit"
        elif time.monotonic() - started > limits.timeout_s:
            killed = "timeout"
        if killed:
            _kill_group(proc.pid)
            _pid, status, rusage = os.wait4(proc.pid, 0)
            break
        time.sleep(_POLL_S)
    proc.returncode = os.waitstatus_to_exitcode(status)
    peak = int(rusage.ru_maxrss) * 1024 if rusage is not None else sampled_peak
    return {
        "exit": proc.returncode,
        "killed": killed,
        "peak_rss_bytes": max(peak, sampled_peak),
        "peak_source": "wait4_ru_maxrss",
        "wall_s": round(time.monotonic() - started, 3),
    }


def _run_container(
    runtime: str,
    *,
    image: str,
    limits: SandboxLimits,
    inputs: dict[str, str],
    run_dir: Path,
    env: dict[str, str],
    logs: Path,
) -> dict[str, Any]:
    name = "dmspysbx" + uuid.uuid4().hex[:12]
    args = container_run_args(
        runtime,
        image=image,
        name=name,
        limits=limits,
        inputs=inputs,
        out_dir=str(run_dir / "out"),
        scratch_dir=str(run_dir / "scratch"),
        job_dir=str(run_dir / "job"),
        env=env,
    )
    started = time.monotonic()
    killed = ""
    code = 0
    with (logs / "stdout.txt").open("wb") as out, (logs / "stderr.txt").open("wb") as err:
        try:
            code = subprocess.run(  # noqa: S603 - fixed argv, no shell
                args, stdout=out, stderr=err, timeout=limits.timeout_s + 30, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            killed = "timeout"
        except OSError:
            return {"exit": 127, "killed": "runtime_missing", "wall_s": 0.0}
        finally:
            subprocess.run(
                [runtime, "rm", "-f", name], capture_output=True, timeout=30, check=False
            )
    if code == 137 and not killed:
        killed = "memory_limit"  # the cgroup OOM killer
    return {
        "exit": code,
        "killed": killed,
        "peak_rss_bytes": None,
        "peak_source": "container_self_report",
        "wall_s": round(time.monotonic() - started, 3),
    }


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "code": code, "error": message, "outputs": [], **extra}


def run_analysis(
    code: str,
    inputs: dict[str, str],
    *,
    registry: ResultRegistry,
    limits: SandboxLimits | None = None,
    backend: str | None = None,
    python: str | None = None,
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Run ``code`` in the sandbox over registered results.

    ``inputs`` maps a name the code uses (``INPUTS[name]``) to a ``result_id``
    of a table result. Every regular file the code writes to ``OUT`` with a
    suffix in ``result_registry.KINDS`` is registered as a new result when the
    run succeeds. A failed run registers nothing.
    """
    limits = limits or SandboxLimits()
    backend = (backend or os.environ.get(BACKEND_ENV, "") or "docker").strip()
    if backend not in {"docker", "local"}:
        return _error("bad_backend", f"unknown sandbox backend {backend!r}")
    if not code.strip():
        return _error("bad_input", "code is empty; send the Python to run")
    resolved: dict[str, ResultRecord] = {}
    for key, result_id in sorted(inputs.items()):
        if not _NAME.match(key):
            return _error("bad_input", f"input name {key!r} must be a Python identifier")
        record = registry.get(str(result_id))
        if record is None or record.kind != "table":
            return _error(
                "bad_input", f"input {key!r}: {result_id!r} is not a registered table result"
            )
        resolved[key] = record
    runtime = runtime_bin() if backend == "docker" else None
    if backend == "docker" and runtime is None:
        return _error("runtime_missing", "no container runtime; the sandbox fails closed")

    run_id = "sbx_" + uuid.uuid4().hex
    base = Path(work_dir or os.environ.get(WORK_ENV, "") or Path(tempfile.gettempdir()))
    run_dir = base / "dms-pysbx" / run_id
    job, out, scratch = run_dir / "job", run_dir / "out", run_dir / "scratch"
    for d in (job, out, scratch):
        d.mkdir(parents=True)
    out.chmod(0o777)
    scratch.chmod(0o777)
    host_inputs = {k: r.path for k, r in resolved.items()}
    before = {k: _fingerprint(Path(p)) for k, p in host_inputs.items()}
    (job / "code.py").write_text(code, encoding="utf-8")
    in_box = backend == "docker"
    staged = _stage_inputs(run_dir / "in", host_inputs) if not in_box else {}
    box_scratch = "/scratch" if in_box else str(scratch)
    cfg = {
        "code_path": "/job/code.py" if in_box else str(job / "code.py"),
        "inputs": {k: f"/in/{k}.parquet" for k in host_inputs} if in_box else staged,
        "out": "/out" if in_box else str(out),
        "scratch": box_scratch,
        "threads": limits.threads,
        "duckdb_memory_bytes": limits.duckdb_memory_bytes,
        "require_landlock": limits.require_landlock,
    }
    (job / "config.json").write_text(json.dumps(cfg, sort_keys=True), encoding="utf-8")
    env = child_env(box_scratch, limits.threads)
    logs = run_dir
    try:
        if backend == "local":
            interp = python or os.environ.get(PYTHON_ENV) or sys.executable
            # The child's cwd is scratch, so a relative interpreter path is resolved here.
            interp = os.path.abspath(interp) if os.sep in interp else interp
            try:
                ran = _run_local(interp, job / "config.json", env, limits, logs)
            except OSError as exc:
                return _error("runtime_missing", f"sandbox interpreter did not start: {exc}")
        else:
            assert runtime is not None
            image = os.environ.get(IMAGE_ENV, "").strip() or DEFAULT_IMAGE
            ran = _run_container(
                runtime,
                image=image,
                limits=limits,
                inputs=host_inputs,
                run_dir=run_dir,
                env=env,
                logs=logs,
            )
        stdout = (logs / "stdout.txt").read_text(encoding="utf-8", errors="replace")
        stderr, status = _split_status(
            (logs / "stderr.txt").read_text(encoding="utf-8", errors="replace")
        )
        if ran.get("peak_rss_bytes") is None:
            ran["peak_rss_bytes"] = status.get("peak_rss_bytes")
        out_text, out_cut = _tail(stdout)
        err_text, err_cut = _tail(stderr)
        base_result: dict[str, Any] = {
            "run_id": run_id,
            "backend": backend,
            "exit": ran["exit"],
            "wall_s": ran["wall_s"],
            "peak_rss_bytes": ran["peak_rss_bytes"],
            "peak_source": ran["peak_source"],
            "limits": {
                "memory_bytes": limits.memory_bytes,
                "timeout_s": limits.timeout_s,
                "threads": limits.threads,
                "duckdb_memory_bytes": limits.duckdb_memory_bytes,
            },
            "guards": status.get("guards", {}),
            "stdout": out_text,
            "stdout_cut": out_cut,
            "stderr": err_text,
            "stderr_cut": err_cut,
        }
        peak = ran.get("peak_rss_bytes")
        changed = sorted(k for k, p in host_inputs.items() if _fingerprint(Path(p)) != before[k])
        if changed:
            return _error(
                "input_modified", f"inputs changed during the run: {changed}", **base_result
            )
        if ran["killed"] == "timeout":
            return _error(
                "timeout",
                f"stopped after {limits.timeout_s:g} s; reduce the work "
                "(aggregate in DuckDB first) or ask for a longer limit",
                **base_result,
            )
        if ran["killed"] == "memory_limit" or (
            isinstance(peak, int) and peak > limits.memory_bytes
        ):
            return _error(
                "memory_limit",
                f"resident memory passed {limits.memory_bytes} bytes; "
                "aggregate in DuckDB or stream with Polars instead of loading whole "
                "tables into pandas",
                **base_result,
            )
        if status.get("code") == "guard_failed" or ran["exit"] == 70:
            return _error(
                "guard_failed", "the sandbox guards did not take effect; nothing ran", **base_result
            )
        if ran["exit"] != 0 or not status.get("ok"):
            return _error(
                "user_error", "the code raised; read stderr and fix the code", **base_result
            )
        return _register_outputs(out, registry, run_id, code, resolved, base_result)
    finally:
        if (run_dir / "in").is_dir():
            (run_dir / "in").chmod(0o755)
        shutil.rmtree(run_dir, ignore_errors=True)


def _stage_inputs(in_dir: Path, host_inputs: dict[str, str]) -> dict[str, str]:
    """Local backend: inputs as hard links in a directory nobody can write.

    A writer that renames a temp file over its target (DuckDB ``COPY TO``)
    needs a writable directory, so a read-only file mode alone is not enough.
    A hard link also keeps the registry path out of the sandbox. A symlink is
    the fallback when the work dir is on another file system.
    """
    in_dir.mkdir()
    staged: dict[str, str] = {}
    for key, src in sorted(host_inputs.items()):
        dest = in_dir / f"{key}.parquet"
        try:
            os.link(src, dest)
        except OSError:
            dest.symlink_to(src)
        staged[key] = str(dest)
    in_dir.chmod(0o555)
    return staged


def _register_outputs(
    out: Path,
    registry: ResultRegistry,
    run_id: str,
    code: str,
    inputs: dict[str, ResultRecord],
    base: dict[str, Any],
) -> dict[str, Any]:
    files = sorted(p for p in out.rglob("*") if not p.is_dir())
    bad = [
        p.relative_to(out).as_posix()
        for p in files
        if p.is_symlink() or not p.is_file() or p.suffix.lower() not in KINDS
    ]
    if bad:
        return _error(
            "output_invalid",
            f"OUT may hold only regular {sorted(KINDS)} files; found {bad[:5]}",
            **base,
        )
    if len(files) > _MAX_OUTPUTS:
        return _error("output_invalid", f"{len(files)} outputs; at most {_MAX_OUTPUTS}", **base)
    source = {
        "kind": "py_sandbox",
        "run_id": run_id,
        "code_sha256": hashlib.sha256(code.encode()).hexdigest(),
        "inputs": {k: r.result_id for k, r in sorted(inputs.items())},
    }
    records: list[ResultRecord] = []
    try:
        for path in files:
            name = path.relative_to(out).with_suffix("").as_posix()
            # A container output is owned by uid 65534: copy it so the
            # registry owns (and can lock) its file. A local output is ours.
            move = base.get("backend") == "local"
            records.append(registry.register_file(path, name=name, source=source, move=move))
    except ValueError as exc:
        for record in records:
            registry.discard(record.result_id)
        return _error("output_invalid", str(exc), **base)
    return {"ok": True, "code": "ok", "error": "", **base, "outputs": [r.public() for r in records]}
