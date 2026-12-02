"""AUD-03. A run records raw output, a manifest, and SHA256SUMS.

Accuracy lines in docs/reports need that manifest's hash. A leaked pack
cannot be cited. The citation baseline only shrinks.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Day-1 bytes of scripts/verify/report_citation_baseline.ceiling.
CITATION_CEILING_SHA256 = "fd4ab0d977b37fbc485ba0fcacf9c3ad9fca6f0798db06b7c0d683fcb54434c3"


def _load(name: str):
    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


def test_record_and_citation_self_checks() -> None:
    record = _load("record_result")
    cite = _load("report_citation_gate")
    assert record.self_check() == 0
    assert cite.self_check() == 0


def test_52_pack_is_marked_leaked() -> None:
    record = _load("record_result")
    assert "curated_ceo_52" in record.leaked_pack_ids(ROOT)


def test_citation_ceiling_does_not_grow() -> None:
    cite = _load("report_citation_gate")
    ceiling = cite.CEILING_PATH.read_text(encoding="utf-8")
    allow = cite.ALLOWLIST_PATH.read_text(encoding="utf-8")
    assert cite.ceiling_sha256(ceiling) == CITATION_CEILING_SHA256
    assert cite._keys(allow) <= cite._keys(ceiling)
    assert cite.check() == []


def test_citation_commands_exit_clean() -> None:
    record = _load("record_result")
    cite = _load("report_citation_gate")
    assert record.main(["--self-check"]) == 0
    assert cite.main(["--check"]) == 0
