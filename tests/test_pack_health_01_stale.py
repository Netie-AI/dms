"""PACK-HEALTH-01 follow-up, rewritten for GOLD-LEAK-01.

Before GOLD-LEAK-01 the ask path loaded pack metrics from the scoring
fixture and cached them on file time and size; these tests pinned that a
deleted or edited fixture was dropped from that cache. The ask path no
longer reads the fixture at all, so the honest intent left is: ``/health``
follows the files on disk, and neither deleting nor editing the fixture
changes what an ask serves.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from dms_executor.envelope import assert_envelope_valid
from test_boot_crash_386 import _client, _Cortex, _flags_off, _mask

_REAL = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "curated_ceo"
_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_SKU_COUNT_Q = "How many SKUs do we have in inventory?"


def _install_real(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for name in ("questions.yaml", "oracles.yaml"):
        shutil.copyfile(_REAL / name, root / name)


def _write_synthetic(root: Path, question: str, *, mtime_ns: int) -> None:
    """One former score id with a synthetic phrase. Not a real pack question."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "questions.yaml").write_text(
        f'questions:\n  - id: cq_sku_count\n    question: "{question}"\n    expect: l0\n',
        encoding="utf-8",
    )
    (root / "oracles.yaml").write_text(
        "oracles:\n  cq_sku_count:\n    sql: SELECT COUNT(*) AS n FROM inventory\n",
        encoding="utf-8",
    )
    for name in ("questions.yaml", "oracles.yaml"):
        os.utime(root / name, ns=(mtime_ns, mtime_ns))


def _body(res: Any) -> dict[str, Any]:
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body, dict)
    assert_envelope_valid(body)
    return body


def _same_answer(left: dict[str, Any], right: dict[str, Any]) -> None:
    keep = ("badge", "abstained", "text", "rows", "sql_used", "route")
    assert {k: _mask(left.get(k)) for k in keep} == {k: _mask(right.get(k)) for k in keep}


def test_deleted_pack_changes_health_and_not_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import demo_pack

    root = tmp_path / "pack"
    _install_real(root)
    monkeypatch.setattr(demo_pack, "_score_fixture_dir", lambda: root)
    _flags_off(monkeypatch)
    client, exe = _client(_Cortex(), tmp_path / "wh.duckdb")
    try:
        ask = {"question": _SKU_COUNT_Q, "space_id": _SPACE}
        before = _body(client.post("/v1/chat/ask", json={**ask, "session_id": "ses_before"}))
        assert before["badge"] != "L1_GOVERNED_METRIC"
        assert client.get("/health").json()["gen_path_climb"]["pack"] == "curated_ceo"

        shutil.rmtree(root)

        health = client.get("/health")
        assert health.status_code == 200, health.text
        assert health.json()["gen_path_climb"]["pack"] == "absent"
        after = _body(client.post("/v1/chat/ask", json={**ask, "session_id": "ses_after"}))
        _same_answer(before, after)
        assert demo_pack.match_pack_phrase(_SKU_COUNT_Q) is None
    finally:
        exe.close()


def test_edited_pack_never_becomes_a_pack_phrase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import demo_pack

    root = tmp_path / "pack"
    monkeypatch.setattr(demo_pack, "_score_fixture_dir", lambda: root)
    _write_synthetic(root, "synthetic probe one", mtime_ns=1_000_000_000_000_000_000)
    assert demo_pack.match_pack_phrase("synthetic probe one") is None
    _write_synthetic(root, "synthetic probe number two", mtime_ns=1_000_000_002_000_000_000)
    assert demo_pack.match_pack_phrase("synthetic probe number two") is None
    assert demo_pack.curated_pack_status().name == "curated_ceo"
