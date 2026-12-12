"""Bootstrap that runs inside the analysis sandbox (DMS-PYSBX-01).

Run as ``python -I -B py_sandbox_boot.py <config.json>``. It imports nothing
from DMS: the container image copies this one file. Before the model's code
runs it installs, in this order, and fails closed (exit 70) when a required
guard cannot be installed:

1. A seccomp filter (kernel enforced, cannot be removed): no ``socket``
   syscall of any family, no ``io_uring``, no ``execve``, no new process
   (``clone`` only with ``CLONE_THREAD``), no ``chmod`` family, no ``ptrace``.
   This blocks every network call, including ones made from C, Rust or C++
   (DuckDB httpfs, Polars object store, pyarrow S3).
2. Landlock (kernel enforced, when the kernel offers it): reads only from the
   interpreter, system libraries and the granted inputs; writes only to the
   output and scratch directories. Required when the config says so.
3. Python audit hooks: clear ``PermissionError`` messages for network,
   process and out-of-place writes. Not a boundary on their own.
4. DuckDB defaults: ``memory_limit``, ``threads``, ``temp_directory`` in
   scratch, external access only to the sandbox directories, no extension
   install or autoload, configuration locked.

Then it runs the code with ``INPUTS`` (name to Parquet path), ``OUT`` and
``SCRATCH`` bound, and prints one ``DMS_SBX_STATUS`` JSON line on stderr.
"""

from __future__ import annotations

import ctypes
import errno
import json
import os
import platform
import resource
import struct
import sys
import time
import traceback

GUARD_FAILED = 70
STATUS_MARK = "DMS_SBX_STATUS "

# --- seccomp -------------------------------------------------------------------

_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2
_RET_ALLOW = 0x7FFF0000
_RET_KILL_PROCESS = 0x80000000
_LD_W_ABS = 0x20
_JEQ_K = 0x15
_JGE_K = 0x35
_JSET_K = 0x45
_RET_K = 0x06
_CLONE_THREAD = 0x00010000

# (audit arch, syscall numbers). aarch64 has no fork, vfork or chmod syscalls.
_ARCHES = {
    "x86_64": (
        0xC000003E,
        {
            "socket": 41,
            "execve": 59,
            "execveat": 322,
            "fork": 57,
            "vfork": 58,
            "clone": 56,
            "clone3": 435,
            "io_uring_setup": 425,
            "chmod": 90,
            "fchmod": 91,
            "fchmodat": 268,
            "fchmodat2": 452,
            "ptrace": 101,
        },
    ),
    "aarch64": (
        0xC00000B7,
        {
            "socket": 198,
            "execve": 221,
            "execveat": 281,
            "clone": 220,
            "clone3": 435,
            "io_uring_setup": 425,
            "fchmod": 52,
            "fchmodat": 53,
            "fchmodat2": 452,
            "ptrace": 117,
        },
    ),
}


def _ins(code: int, jt: int, jf: int, k: int) -> bytes:
    return struct.pack("HBBI", code, jt, jf, k)


def _errno_ret(err: int) -> int:
    return 0x00050000 | (err & 0xFFFF)


def seccomp_program(machine: str) -> bytes:
    """The BPF filter for this machine. Raises ``KeyError`` on an unknown one."""
    arch, nr = _ARCHES[machine]
    deny_eacces = [nr[name] for name in ("socket", "io_uring_setup", "ptrace") if name in nr]
    deny_eperm = [
        nr[name]
        for name in ("execve", "execveat", "fork", "vfork", "chmod", "fchmod", "fchmodat")
        if name in nr
    ]
    # fchmodat2 and clone3: ENOSYS, so libc falls back to the filtered call.
    deny_enosys = [nr["fchmodat2"], nr["clone3"]]
    out = [
        _ins(_LD_W_ABS, 0, 0, 4),  # seccomp_data.arch
        _ins(_JEQ_K, 1, 0, arch),
        _ins(_RET_K, 0, 0, _RET_KILL_PROCESS),
        _ins(_LD_W_ABS, 0, 0, 0),  # seccomp_data.nr
    ]
    if machine == "x86_64":
        # x32 ABI numbers carry bit 30. None are allowed.
        out += [_ins(_JGE_K, 0, 1, 0x40000000), _ins(_RET_K, 0, 0, _RET_KILL_PROCESS)]
    for nums, ret in (
        (deny_eacces, _errno_ret(errno.EACCES)),
        (deny_eperm, _errno_ret(errno.EPERM)),
        (deny_enosys, _errno_ret(errno.ENOSYS)),
    ):
        for num in nums:
            out += [_ins(_JEQ_K, 0, 1, num), _ins(_RET_K, 0, 0, ret)]
    # clone: threads only. flags are args[0]; the low word holds CLONE_THREAD.
    out += [
        _ins(_JEQ_K, 0, 4, nr["clone"]),
        _ins(_LD_W_ABS, 0, 0, 16),  # seccomp_data.args[0], low 32 bits
        _ins(_JSET_K, 0, 1, _CLONE_THREAD),
        _ins(_RET_K, 0, 0, _RET_ALLOW),  # a thread
        _ins(_RET_K, 0, 0, _errno_ret(errno.EPERM)),  # a new process
        _ins(_RET_K, 0, 0, _RET_ALLOW),  # every other syscall
    ]
    return b"".join(out)


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def install_seccomp(libc: ctypes.CDLL) -> None:
    prog = seccomp_program(platform.machine())
    buf = ctypes.create_string_buffer(prog, len(prog))
    fprog = _SockFprog(len(prog) // 8, ctypes.cast(buf, ctypes.c_void_p))
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "no_new_privs")
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "seccomp")


# --- Landlock ------------------------------------------------------------------

_SYS_LL_CREATE = 444
_SYS_LL_ADD = 445
_SYS_LL_RESTRICT = 446
_LL_VERSION = 1
_LL_RULE_PATH_BENEATH = 1
_FS_EXECUTE = 1 << 0
_FS_WRITE_FILE = 1 << 1
_FS_READ_FILE = 1 << 2
_FS_READ_DIR = 1 << 3
_FS_TRUNCATE = 1 << 14
_FILE_RIGHTS = _FS_EXECUTE | _FS_WRITE_FILE | _FS_READ_FILE | _FS_TRUNCATE
_READ = _FS_EXECUTE | _FS_READ_FILE | _FS_READ_DIR


def _ll_handled(abi: int) -> int:
    top = 12 if abi <= 1 else 13 if abi == 2 else 14
    return (1 << (top + 1)) - 1


def landlock_abi(libc: ctypes.CDLL) -> int:
    got = libc.syscall(_SYS_LL_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(_LL_VERSION))
    return int(got) if got > 0 else 0


def _system_reads() -> list[str]:
    paths = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
    paths.update(p for p in sys.path if p)
    paths.update(
        {
            "/usr",
            "/lib",
            "/lib64",
            "/opt",
            "/etc/ld.so.cache",
            "/etc/localtime",
            "/etc/passwd",
            "/etc/group",
            "/etc/nsswitch.conf",
            "/dev/null",
            "/dev/zero",
            "/dev/urandom",
            "/proc/meminfo",
            "/proc/cpuinfo",
            "/proc/stat",
            f"/proc/{os.getpid()}",
            "/sys/fs/cgroup",
            "/sys/devices/system/cpu",
        }
    )
    paths.add(os.path.dirname(os.path.realpath(sys.executable)))
    return sorted(paths)


def install_landlock(libc: ctypes.CDLL, abi: int, reads: list[str], writes: list[str]) -> None:
    handled = _ll_handled(abi)
    attr = struct.pack("Q", handled)
    fd = libc.syscall(_SYS_LL_CREATE, attr, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
    if fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        for path, rights in [(p, _READ) for p in reads] + [(p, handled) for p in writes]:
            try:
                pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                allowed = rights & handled
                if not os.path.isdir(path):
                    allowed &= _FILE_RIGHTS
                rule = struct.pack("=Qi", allowed, pfd)
                if libc.syscall(_SYS_LL_ADD, fd, _LL_RULE_PATH_BENEATH, rule, 0) != 0:
                    raise OSError(ctypes.get_errno(), "landlock_add_rule " + path)
            finally:
                os.close(pfd)
        if libc.syscall(_SYS_LL_RESTRICT, fd, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(fd)


# --- audit hooks ---------------------------------------------------------------

_NET_EVENTS = ("socket.", "urllib.Request", "http.client.connect", "ftplib.connect")
_PROC_EVENTS = {
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.spawn",
    "os.fork",
    "os.forkpty",
    "pty.spawn",
}
# Event -> indexes of the path arguments that are written or removed.
_PATH_EVENTS = {
    "os.remove": (0,),
    "os.rmdir": (0,),
    "os.rename": (0, 1),
    "os.mkdir": (0,),
    "os.symlink": (1,),
    "os.link": (1,),
    "os.truncate": (0,),
    "shutil.rmtree": (0,),
    "shutil.copyfile": (1,),
    "shutil.move": (0, 1),
}


def _path(raw: object) -> str | None:
    if isinstance(raw, str | bytes | os.PathLike):
        return os.fsdecode(os.fspath(raw))
    return None


def _under(path: str, roots: tuple[str, ...]) -> bool:
    real = os.path.realpath(path)
    if real == os.devnull:
        return True
    return any(real == r or real.startswith(r + os.sep) for r in roots)


def make_audit_hook(write_roots: tuple[str, ...]):  # type: ignore[no-untyped-def]
    def hook(event: str, args: tuple) -> None:  # type: ignore[type-arg]
        if event.startswith(_NET_EVENTS):
            raise PermissionError("network is blocked in the DMS analysis sandbox")
        if event in _PROC_EVENTS:
            raise PermissionError("new processes are blocked in the DMS analysis sandbox")
        if event == "open" and args:
            target, mode, flags = (list(args) + [None, None])[:3]
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int)
                and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            )
            name = _path(target)
            if writing and name is not None and not _under(name, write_roots):
                raise PermissionError(f"write outside OUT and SCRATCH is blocked: {name}")
            return
        for index in _PATH_EVENTS.get(event, ()):
            name = _path(args[index]) if index < len(args) else None
            if name is not None and not _under(name, write_roots):
                raise PermissionError(f"{event} outside OUT and SCRATCH is blocked: {name}")

    return hook


# --- DuckDB defaults -----------------------------------------------------------


def duckdb_config(cfg: dict) -> dict:  # type: ignore[type-arg]
    dirs = {os.path.realpath(cfg["out"]), os.path.realpath(cfg["scratch"])}
    # abspath, not realpath: a staged symlink must not open the registry dir.
    dirs.update(os.path.dirname(os.path.abspath(p)) for p in cfg["inputs"].values())
    # Order matters: allowed_directories must be set before external access is off.
    return {
        "allowed_directories": [d.rstrip("/") + "/" for d in sorted(dirs)],
        "enable_external_access": False,
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
        "allow_community_extensions": False,
        "memory_limit": f"{int(cfg['duckdb_memory_bytes']) // (1024 * 1024)}MB",
        "threads": int(cfg["threads"]),
        "temp_directory": os.path.join(cfg["scratch"], "duckdb_tmp"),
        "lock_configuration": True,
    }


def patch_duckdb(cfg: dict) -> None:  # type: ignore[type-arg]
    try:
        import duckdb
    except ImportError:
        return
    defaults = duckdb_config(cfg)
    # Set after connect, in this order: DuckDB takes allowed_directories only
    # on a started database and only while external access is still on.
    late = ("allowed_directories", "enable_external_access", "lock_configuration")
    dirs = ", ".join("'" + d.replace("'", "''") + "'" for d in defaults["allowed_directories"])
    real_connect = duckdb.connect

    def connect(database: str = ":memory:", read_only: bool = False, config=None, **kw):  # type: ignore[no-untyped-def]
        merged = {k: v for k, v in defaults.items() if k not in late}
        for key, value in (config or {}).items():
            if key not in defaults:
                merged[key] = value
        con = real_connect(database, read_only=read_only, config=merged, **kw)
        con.execute(f"SET allowed_directories = [{dirs}]")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
        return con

    duckdb.connect = connect  # type: ignore[assignment]
    # duckdb.sql / duckdb.query use the module default connection. Replace it
    # with a limited one so the module-level calls obey the same limits.
    try:
        duckdb.set_default_connection(connect())  # type: ignore[attr-defined]
    except AttributeError:
        pass


# --- main ----------------------------------------------------------------------


def _status(**fields: object) -> None:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    fields.setdefault("peak_rss_bytes", int(ru.ru_maxrss) * 1024)
    sys.stderr.write("\n" + STATUS_MARK + json.dumps(fields, sort_keys=True) + "\n")
    sys.stderr.flush()


def main(argv: list[str]) -> int:
    with open(argv[1], encoding="utf-8") as fh:
        cfg = json.load(fh)
    with open(cfg["code_path"], encoding="utf-8") as fh:
        code = fh.read()
    out = os.path.realpath(cfg["out"])
    scratch = os.path.realpath(cfg["scratch"])
    os.makedirs(os.path.join(scratch, "duckdb_tmp"), exist_ok=True)
    guards: dict[str, str] = {}
    try:
        if os.geteuid() == 0:
            raise PermissionError("the sandbox never runs as root")
        libc = ctypes.CDLL(None, use_errno=True)
        abi = landlock_abi(libc)
        install_seccomp(libc)
        guards["network"] = "seccomp"
        guards["process"] = "seccomp"
        if abi > 0:
            reads = _system_reads() + [os.path.realpath(p) for p in cfg["inputs"].values()]
            reads += [os.path.dirname(os.path.realpath(cfg["code_path"]))]
            install_landlock(libc, abi, reads, [out, scratch])
            guards["filesystem"] = f"landlock_abi{abi}"
        elif cfg.get("require_landlock"):
            raise OSError(errno.ENOSYS, "landlock unavailable")
        else:
            guards["filesystem"] = "mounts_only"
        sys.addaudithook(make_audit_hook((out, scratch)))
        patch_duckdb(cfg)
    except Exception as exc:  # noqa: BLE001 - any guard failure fails closed
        sys.stderr.write(f"sandbox guard failed: {type(exc).__name__}: {exc}\n")
        _status(ok=False, code="guard_failed", guards=guards)
        return GUARD_FAILED
    scope = {
        "__name__": "__main__",
        "INPUTS": dict(cfg["inputs"]),
        "OUT": out,
        "SCRATCH": scratch,
    }
    started = time.monotonic()
    try:
        exec(compile(code, "<analysis>", "exec"), scope)  # noqa: S102 - the sandboxed code
    except SystemExit as exc:
        if exc.code not in (None, 0):
            _status(ok=False, code="user_error", guards=guards)
            return 1
    except BaseException:  # noqa: BLE001 - report the model's error back to it
        traceback.print_exc()
        _status(ok=False, code="user_error", guards=guards)
        return 1
    sys.stdout.flush()
    _status(ok=True, code="ok", guards=guards, run_s=round(time.monotonic() - started, 3))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
