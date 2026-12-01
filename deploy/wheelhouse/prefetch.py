"""Fetch what a host install would otherwise download at run time (VM-PROVE-01).

Run on a machine that has the network, then copy the directories to the target host.
Nothing here is imported by the product.

  python deploy/wheelhouse/prefetch.py extensions --dest /opt/netie/wheelhouse/duckdb-ext
  python deploy/wheelhouse/prefetch.py extras     --dest /opt/netie/wheelhouse/extras
  python deploy/wheelhouse/prefetch.py check      --dest /opt/netie/wheelhouse/duckdb-ext

``extensions`` installs httpfs, iceberg and delta into ``--dest`` with the same duckdb
version and platform the host will run (run it with the host's venv python). The
network needed is DuckDB's extension host, nothing else.
``extras`` downloads wheels for the connector extras declared in pyproject.toml
(sources, oracle, gauss, azure) from PyPI. It reads the extras from pyproject.toml, so
the bounds cannot drift from the install.
``check`` loads each extension from ``--dest`` with auto-install and auto-load off, so it
never downloads. It exits 1 on a miss.

Keep the output outside the repository: apps/api/Dockerfile copies deploy/wheelhouse
whole and wants exactly one cortex_contract wheel there.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXTENSIONS = ("httpfs", "iceberg", "delta")
EXTRAS = ("sources", "oracle", "gauss", "azure")


def extras_requirements(pyproject: Path, names: tuple[str, ...] = EXTRAS) -> list[str]:
    """The requirement strings of the named optional-dependency groups, de-duplicated."""
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    groups = data.get("project", {}).get("optional-dependencies", {})
    missing = [n for n in names if n not in groups]
    if missing:
        raise SystemExit(f"prefetch: pyproject.toml has no extra named {missing}")
    seen: dict[str, None] = {}
    for name in names:
        for req in groups[name]:
            seen.setdefault(req, None)
    return list(seen)


def fetch_extensions(dest: Path, names: tuple[str, ...] = EXTENSIONS) -> None:
    import duckdb

    dest.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:", config={"extension_directory": str(dest)})
    try:
        for name in names:
            con.execute(f"INSTALL {name}")
            print(f"installed {name} into {dest} (duckdb {duckdb.__version__})")
    finally:
        con.close()


def check_extensions(dest: Path, names: tuple[str, ...] = EXTENSIONS) -> int:
    import duckdb

    con = duckdb.connect(
        ":memory:",
        config={
            "extension_directory": str(dest),
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
        },
    )
    bad = 0
    try:
        for name in names:
            try:
                con.execute(f"LOAD {name}")
                print(f"ok   {name}")
            except Exception as exc:  # noqa: BLE001 - report each miss
                print(f"MISS {name}: {exc}", file=sys.stderr)
                bad += 1
    finally:
        con.close()
    return 1 if bad else 0


def fetch_extras(dest: Path) -> int:
    reqs = extras_requirements(ROOT / "pyproject.toml")
    dest.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--dest",
        str(dest),
        "--only-binary=:all:",
        *reqs,
    ]
    print("prefetch: " + " ".join(cmd))
    return subprocess.call(cmd)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("what", choices=("extensions", "extras", "check"))
    parser.add_argument("--dest", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.what == "extensions":
        fetch_extensions(args.dest)
        return check_extensions(args.dest)
    if args.what == "check":
        return check_extensions(args.dest)
    return fetch_extras(args.dest)


if __name__ == "__main__":
    raise SystemExit(main())
