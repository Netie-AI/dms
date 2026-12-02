"""Fail when docs/reports cites an accuracy number without a results manifest.

AUD-03. A line in ``docs/reports/**/*.md`` is an accuracy citation when it has
a percent, a fraction, or a ``name=number`` score (accuracy, correct, wrong,
ai, rule, rule_served, held_out). The line, or the next line, must point at
``results/<id>/manifest.json`` and include the sha256 of that file.

A manifest with ``leaked: true``, or a pack id marked leaked, cannot be cited.

``report_citation_baseline.txt`` is the temporary list of lines that already
cite a number. It may only shrink. A key that is not in the day-1 ceiling
fails. A key whose line is gone must be removed.

    python scripts/verify/report_citation_gate.py --check
    python scripts/verify/report_citation_gate.py --self-check
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = Path(__file__).with_name("report_citation_baseline.txt")
CEILING_PATH = Path(__file__).with_name("report_citation_baseline.ceiling")

# Citation shape for a report. Not a question phrase and not an answer path.
CLAIM_RE = re.compile(
    r"\d+(?:\.\d+)?\s*%"
    r"|\b\d+\s*/\s*\d+\b"
    r"|\b(?:accuracy|correct|wrong|ai|rule|rule_served|held_out)\s*[:=]\s*\d+"
)
MANIFEST_RE = re.compile(r"(?<![\w./-])results/([A-Za-z0-9._-]+)/manifest\.json")
HASH_RE = re.compile(r"\b([0-9a-f]{64})\b")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ceiling_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _keys(text: str) -> set[str]:
    found = set()
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            found.add(line)
    return found


def claim_key(path: str, line: str) -> str:
    return path + "\t" + sha256_bytes(line.encode("utf-8"))


def _report_lines(root: Path) -> list[tuple[str, int, str]]:
    folder = root / "docs" / "reports"
    if not folder.is_dir():
        return []
    rows = []
    for path in sorted(folder.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            rows.append((rel, number, line))
    return rows


def _manifest_link(line: str, nxt: str) -> tuple[str | None, str | None]:
    window = line + "\n" + nxt
    match = MANIFEST_RE.search(window)
    hashes = HASH_RE.findall(window)
    run_id = match.group(1) if match else None
    digest = hashes[-1] if hashes else None
    return run_id, digest


def violations(
    root: Path,
    *,
    allow_text: str,
    ceiling_text: str,
) -> list[str]:
    from record_result import leaked_pack_ids, verify_tree

    allow = _keys(allow_text)
    ceiling = _keys(ceiling_text)
    leaked = leaked_pack_ids(root)
    messages: list[str] = []
    for key in sorted(allow - ceiling):
        messages.append(f"citation baseline key is not in the day-1 ceiling: {key}")
    lines = _report_lines(root)
    claim_keys: set[str] = set()
    for index, (rel, number, line) in enumerate(lines):
        if not CLAIM_RE.search(line):
            continue
        key = claim_key(rel, line)
        claim_keys.add(key)
        nxt = lines[index + 1][2] if index + 1 < len(lines) and lines[index + 1][0] == rel else ""
        run_id, digest = _manifest_link(line, nxt)
        manifest_path = None if run_id is None else root / "results" / run_id / "manifest.json"
        leaked_hit = False
        if manifest_path is not None and manifest_path.is_file():
            body = json.loads(manifest_path.read_text(encoding="utf-8"))
            pack_id = body.get("pack_id")
            if body.get("leaked") is True or (isinstance(pack_id, str) and pack_id in leaked):
                leaked_hit = True
        if leaked_hit:
            messages.append(f"leaked pack cannot be cited as an accuracy number: {rel}:{number}")
            continue
        if key in allow:
            continue
        if run_id is None or digest is None or manifest_path is None or not manifest_path.is_file():
            messages.append(f"accuracy number has no results manifest: {rel}:{number}")
            continue
        actual = sha256_bytes(manifest_path.read_bytes())
        if actual != digest:
            messages.append(f"results manifest hash does not match: {rel}:{number}")
            continue
        if verify_tree(manifest_path.parent):
            messages.append(f"results tree does not verify: {rel}:{number}")
    for key in sorted(allow - claim_keys):
        messages.append(f"citation baseline line is gone; remove it: {key}")
    return messages


def check(root: Path | None = None) -> list[str]:
    root = ROOT if root is None else root
    return violations(
        root,
        allow_text=ALLOWLIST_PATH.read_text(encoding="utf-8"),
        ceiling_text=CEILING_PATH.read_text(encoding="utf-8"),
    )


def self_check() -> int:
    import tempfile

    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        reports = root / "docs" / "reports"
        reports.mkdir(parents=True)
        pack = root / "tests" / "fixtures" / "curated_ceo"
        pack.mkdir(parents=True)
        (pack / "manifest.yaml").write_text(
            "pack_id: curated_ceo_52\nleaked: true\n",
            encoding="utf-8",
        )
        bare = reports / "bare.md"
        bare.write_text("The run scored 43/52.\n", encoding="utf-8")
        bare_msgs = violations(root, allow_text="", ceiling_text="")
        if not any("no results manifest" in message for message in bare_msgs):
            problems.append("a bare fraction was accepted")
        # Grandfather, then show growth and a stale line.
        line = "The run scored 43/52."
        key = claim_key("docs/reports/bare.md", line)
        ok = violations(root, allow_text=key + "\n", ceiling_text=key + "\n")
        if ok:
            problems.append("a baselined line was rejected: " + "; ".join(ok))
        grown = violations(root, allow_text=key + "\nextra\tkey\n", ceiling_text=key + "\n")
        if not any("not in the day-1 ceiling" in message for message in grown):
            problems.append("baseline growth was accepted")
        gone = "docs/reports/gone.md\tabc\n"
        stale = violations(root, allow_text=gone, ceiling_text=gone)
        if not any("remove it" in message for message in stale):
            problems.append("a stale baseline line was kept")
        from record_result import prepare_git, write_run

        prepare_git(root)
        raw = root / "out.txt"
        raw.write_text("x\n", encoding="utf-8")
        run = root / "results" / "run1"
        write_run(
            run,
            command="grade",
            pack_id="other",
            held_out=True,
            rule_served=2,
            model_ids=["stub"],
            raw_paths=[raw],
            root=root,
            timestamp="2026-12-02T00:00:00+00:00",
        )
        digest = sha256_bytes((run / "manifest.json").read_bytes())
        good = reports / "good.md"
        good.write_text(
            f"correct=2 on [run](results/run1/manifest.json) `{digest}`\n",
            encoding="utf-8",
        )
        bare.write_text("No score here.\n", encoding="utf-8")
        linked = violations(root, allow_text="", ceiling_text="")
        if linked:
            problems.append("a matching manifest was rejected: " + "; ".join(linked))
        bad = reports / "bad.md"
        bad_line = "ai=1 [run](results/run1/manifest.json) `" + ("0" * 64) + "`\n"
        bad.write_text(bad_line, encoding="utf-8")
        wrong = violations(root, allow_text="", ceiling_text="")
        if not any("hash does not match" in message for message in wrong):
            problems.append("a wrong hash was accepted")
        leaked_run = root / "results" / "leakedrun"
        write_run(
            leaked_run,
            command="grade",
            pack_id="curated_ceo_52",
            held_out=False,
            rule_served=1,
            model_ids=["stub"],
            raw_paths=[],
            root=root,
            timestamp="2026-12-02T00:00:01+00:00",
        )
        leaked_digest = sha256_bytes((leaked_run / "manifest.json").read_bytes())
        (reports / "leaked.md").write_text(
            f"rule=1 [run](results/leakedrun/manifest.json) `{leaked_digest}`\n",
            encoding="utf-8",
        )
        banned = violations(root, allow_text="", ceiling_text="")
        if not any("leaked pack" in message for message in banned):
            problems.append("a leaked pack citation was accepted")
    if problems:
        print("\n".join(problems))
        return 1
    print("report_citation_gate self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--self-check" in args:
        return self_check()
    messages = check()
    if messages:
        print("\n".join(messages))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
