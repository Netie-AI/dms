"""Assign pytest's test files to N CI shards by measured duration (F-TBD-98, CI-SHARD-BALANCE-01).

    python scripts/ci_pytest_balance.py K N < files.txt   print the files of shard K (1..N)

``files.txt`` is the de-duplicated file list ``pytest tests/ --collect-only``
reports, in pytest's order (``scripts/ci_pytest_shard.sh`` builds it). Every
file goes to exactly one shard: the longest first, each to the shard with the
least measured time so far (ties to the lower shard). A file with no
measurement weighs the median, so a new or renamed file still runs; it just
balances less well until the durations are refreshed. Each shard prints its
files in pytest's order. Nothing is deselected, and ``ci_pytest_shard.sh
verify`` still proves the shards together collect exactly the suite.

Durations come from ``scripts/ci_test_durations.json`` (seconds per file).
A stale file costs balance, never coverage.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

DURATIONS = Path(__file__).with_name("ci_test_durations.json")


def load_weights(path: Path = DURATIONS) -> dict[str, float]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    seconds = raw.get("seconds", {}) if isinstance(raw, dict) else {}
    return {str(k): float(v) for k, v in seconds.items()}


def assign(files: list[str], n: int, weights: dict[str, float]) -> list[list[str]]:
    """Every file in exactly one of ``n`` shards, each shard in pytest's order."""
    if n < 1:
        raise ValueError("n must be at least 1")
    files = list(dict.fromkeys(files))
    known = [weights[f] for f in files if f in weights]
    default = statistics.median(known) if known else 1.0
    position = {f: i for i, f in enumerate(files)}
    loads = [0.0] * n
    shard_of: dict[str, int] = {}
    for f in sorted(files, key=lambda f: (-weights.get(f, default), position[f])):
        k = min(range(n), key=lambda i: (loads[i], i))
        shard_of[f] = k
        loads[k] += weights.get(f, default)
    return [[f for f in files if shard_of[f] == k] for k in range(n)]


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: ci_pytest_balance.py K N < files.txt", file=sys.stderr)
        return 2
    k, n = int(argv[1]), int(argv[2])
    if not 1 <= k <= n:
        print(f"shard {k} is not in 1..{n}", file=sys.stderr)
        return 2
    files = [line.strip() for line in sys.stdin if line.strip()]
    for f in assign(files, n, load_weights())[k - 1]:
        print(f)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
