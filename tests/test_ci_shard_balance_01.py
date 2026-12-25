"""CI-SHARD-BALANCE-01 (F-TBD-98): the pytest shards are split by measured duration.

Every third file left the shards at 7.1, 23.6 and 21.4 min of pytest on main
7f988e72, and PR heads hit the 30 min job cap at 94-96%. The balancer puts every
collected file in exactly one shard, longest first, each to the least-loaded
shard, and keeps pytest's order inside a shard. ``ci_pytest_shard.sh verify``
still proves on every CI run that the shards collect exactly the suite.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "ci_pytest_balance", ROOT / "scripts" / "ci_pytest_balance.py"
)
assert _spec and _spec.loader
balance = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(balance)


def _shard_count() -> int:
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))[
        "jobs"
    ]
    shards = jobs["pytest"]["strategy"]["matrix"]["shard"]
    n = len(shards)
    assert shards == list(range(1, n + 1)), shards
    return n


def test_every_file_is_in_exactly_one_shard_in_pytest_order() -> None:
    files = [f"tests/test_{i:03d}.py" for i in range(40)]
    weights = {f: float((i * 37) % 11 + 1) for i, f in enumerate(files)}
    weights.pop(files[5])  # a new file with no measurement still runs
    shards = balance.assign(files + [files[3]], 4, weights)
    flat = [f for shard in shards for f in shard]
    assert sorted(flat) == sorted(files)
    assert len(flat) == len(set(flat))
    for shard in shards:
        assert shard == sorted(shard, key=files.index)
    assert balance.assign(files, 4, weights) == balance.assign(files, 4, weights)


def test_the_measured_durations_balance_the_configured_shards() -> None:
    weights = balance.load_weights()
    assert weights, "scripts/ci_test_durations.json is missing or empty"
    n = _shard_count()
    files = sorted(weights)
    loads = [sum(weights[f] for f in shard) for shard in balance.assign(files, n, weights)]
    ideal = sum(weights.values()) / n
    assert max(loads) <= max(1.1 * ideal, max(weights.values())), (loads, ideal)


def test_the_workflow_runs_and_verifies_the_same_number_of_shards() -> None:
    n = _shard_count()
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.findall(r"ci_pytest_shard\.sh files \$\{\{ matrix\.shard \}\} (\d+)", text) == [
        str(n)
    ]
    assert re.findall(r"ci_pytest_shard\.sh verify (\d+)", text) == [str(n)]
    assert f"pytest (shard ${{{{ matrix.shard }}}} of {n})" in text
