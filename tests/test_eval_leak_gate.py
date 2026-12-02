"""AUD-02. A planted leak fails. The runtime allowlist only shrinks.

The ceiling hash is the day-1 key set. Adding a key changes it.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Day-1 ceiling of scripts/verify/eval_leak_allowlist.ceiling.
CEILING_SHA256 = "19413ee7559c1a99dec2be0292382438b64fb99ce336bda45d8c99e80af4da07"


def _load(name: str):
    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


def test_planted_leak_is_caught() -> None:
    gate = _load("eval_leak_gate")
    assert gate.prove_fixtures() == []


def test_repo_leaks_match_the_allowlist_and_the_ceiling_does_not_grow() -> None:
    gate = _load("eval_leak_gate")
    hits = gate.scan_runtime()
    allow = gate.ALLOWLIST_PATH.read_text(encoding="utf-8")
    ceiling = gate.CEILING_PATH.read_text(encoding="utf-8")
    assert gate.ceiling_sha256(ceiling) == CEILING_SHA256
    assert gate.violations(hits, allow_text=allow, ceiling_text=ceiling) == []
    assert {hit.key for hit in hits} <= gate.ceiling_keys(ceiling)
    assert len(hits) == len(gate.allowlist_keys(allow))


def test_a_new_leak_allowlist_key_is_rejected() -> None:
    gate = _load("eval_leak_gate")
    hits = gate.scan_runtime()
    allow = gate.ALLOWLIST_PATH.read_text(encoding="utf-8")
    ceiling = gate.CEILING_PATH.read_text(encoding="utf-8")
    extra = allow + "packages/planted.py\tquestion\texact\t" + ("ab" * 32) + "\n"
    messages = gate.violations(hits, allow_text=extra, ceiling_text=ceiling)
    assert any("not in the day-1 ceiling" in message for message in messages)
    assert any("remove it" in message for message in messages)


def test_check_exits_clean() -> None:
    gate = _load("eval_leak_gate")
    assert gate.main(["--check"]) == 0


def test_spider_file_is_loaded_when_present(tmp_path: Path) -> None:
    gate = _load("eval_leak_gate")
    question = "canary leak question zeta quadrature nine nine one seven three"
    sql = "select canary_zeta from quadrature_table where marker = 99173"
    payload = [{"question": question, "query": sql}]
    (tmp_path / "spider_toy.json").write_text(json.dumps(payload), encoding="utf-8")
    needles = gate.load_needles(tmp_path)
    assert any(item.pack_id == "spider" and item.kind == "question" for item in needles)
    assert any(item.pack_id == "spider" and item.kind == "sql" for item in needles)


def test_gate_scripts_do_not_read_environment_flags() -> None:
    for name in ("eval_leak_gate.py", "record_result.py", "report_citation_gate.py"):
        text = (ROOT / "scripts" / "verify" / name).read_text(encoding="utf-8")
        assert "os.environ" not in text
