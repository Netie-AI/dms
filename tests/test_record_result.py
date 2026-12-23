"""AUD-03. A run records raw output, a manifest, and SHA256SUMS.

Accuracy lines in docs/reports need that manifest's hash. A leaked pack
cannot be cited. The citation baseline only shrinks.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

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


def _git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    (root / "README").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "README"], cwd=root, check=True)
    subprocess.run(
        ["git", "commit", "-m", "t"],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _write(record, root: Path, out: Path, raw: Path):
    return record.write_run(
        out,
        command="grade",
        pack_id="other",
        held_out=False,
        rule_served=0,
        model_ids=["stub"],
        raw_paths=[raw],
        root=root,
        timestamp="2026-12-02T00:00:00+00:00",
    )


def test_sums_rewrite_does_not_keep_a_cited_manifest(tmp_path: Path) -> None:
    """Raw bytes are bound by the manifest. Rewriting SHA256SUMS cannot hide an edit."""
    record = _load("record_result")
    cite = _load("report_citation_gate")
    _git_repo(tmp_path)
    (tmp_path / "results").mkdir()
    raw = tmp_path / "grade.txt"
    raw.write_text("stub output\n", encoding="utf-8")
    out = _write(record, tmp_path, tmp_path / "results" / "run1", raw)
    manifest = out / "manifest.json"
    body = json.loads(manifest.read_text(encoding="utf-8"))
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    assert body["files"]["raw/grade.txt"] == hashlib.sha256(b"stub output\n").hexdigest()
    (out / "raw" / "grade.txt").write_text("tampered\n", encoding="utf-8")
    record.write_sums(out)
    assert record.verify_tree(out)
    reports = tmp_path / "docs" / "reports"
    reports.mkdir(parents=True)
    (reports / "good.md").write_text(
        f"correct=2 on [run](results/run1/manifest.json) `{digest}`\n",
        encoding="utf-8",
    )
    messages = cite.violations(tmp_path, allow_text="", ceiling_text="")
    assert any("does not verify" in message for message in messages)


def test_git_sha_is_rev_parse_head(tmp_path: Path) -> None:
    """The manifest sha is HEAD. A caller cannot stamp another one, or unknown."""
    record = _load("record_result")
    (tmp_path / "results").mkdir()
    raw = tmp_path / "grade.txt"
    raw.write_text("stub output\n", encoding="utf-8")
    out = tmp_path / "results" / "run1"
    with pytest.raises(SystemExit):
        record.main(
            [
                "--out",
                str(out),
                "--command",
                "grade",
                "--pack-id",
                "other",
                "--held-out",
                "no",
                "--rule-served",
                "0",
                "--root",
                str(tmp_path),
                "--git-sha",
                "a" * 40,
                "--raw",
                str(raw),
            ]
        )
    with pytest.raises(ValueError, match="git sha"):
        _write(record, tmp_path, out, raw)
    _git_repo(tmp_path)
    wrote = _write(record, tmp_path, out, raw)
    body = json.loads((wrote / "manifest.json").read_text(encoding="utf-8"))
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert body["git_sha"] == head[:-1]
    assert len(body["git_sha"]) == 40


def test_recorded_run_stays_out_of_the_leak_scan(tmp_path: Path) -> None:
    """A run cannot land in runtime code, or where the leak gate loads a pack."""
    record = _load("record_result")
    _git_repo(tmp_path)
    raw = tmp_path / "grade.txt"
    raw.write_text("stub output\n", encoding="utf-8")
    packages = tmp_path / "packages"
    packages.mkdir()
    (tmp_path / "results").symlink_to(packages, target_is_directory=True)
    with pytest.raises(ValueError, match="results"):
        _write(record, tmp_path, tmp_path / "results" / "run1", raw)
    assert not (packages / "run1").exists()
    (tmp_path / "results").unlink()
    (tmp_path / "results").mkdir()
    spider = tmp_path / "spider_toy.json"
    question = "canary leak question zeta quadrature nine nine one seven three"
    spider.write_text(json.dumps([{"question": question}]), encoding="utf-8")
    with pytest.raises(ValueError, match="eval pack"):
        _write(record, tmp_path, tmp_path / "results" / "run1", spider)
    assert not (tmp_path / "results" / "run1").exists()


def test_sha256sums_path_cannot_escape(tmp_path: Path) -> None:
    record = _load("record_result")
    _git_repo(tmp_path)
    (tmp_path / "results").mkdir()
    raw = tmp_path / "grade.txt"
    raw.write_text("stub output\n", encoding="utf-8")
    out = _write(record, tmp_path, tmp_path / "results" / "run1", raw)
    outside = tmp_path / "outside.txt"
    outside.write_text("nope\n", encoding="utf-8")
    digest = hashlib.sha256(b"nope\n").hexdigest()
    sums = out / "SHA256SUMS"
    escaped = sums.read_text(encoding="utf-8") + f"{digest}  ../outside.txt\n"
    sums.write_text(escaped, encoding="utf-8")
    errors = record.verify_tree(out)
    assert any("escapes" in error for error in errors)
