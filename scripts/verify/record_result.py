"""Write one eval run under results/ with a manifest and SHA256SUMS.

AUD-03. The manifest records the command, git sha, model ids, timestamp,
pack id, whether the pack was held out, and how many answers were rule-served.
A pack whose manifest says ``leaked: true`` is copied onto the run as
``leaked``. Raw outputs are stored beside the manifest. SHA256SUMS covers
every file except itself.

No serving flag. ``--held-out`` is the exact word ``yes`` or ``no``.

    python scripts/verify/record_result.py --self-check
    python scripts/verify/record_result.py --out results/<id> --command ... \\
        --pack-id <id> --held-out no --rule-served N --model-id <id> --raw <file>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_NAME = "manifest.json"
SUMS_NAME = "SHA256SUMS"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_sha(root: Path) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return "unknown"
    return proc.stdout.strip()


def leaked_pack_ids(root: Path) -> set[str]:
    """Pack ids whose manifest says leaked: true. Those are not accuracy."""
    found: set[str] = set()
    for folder in (root / "tests" / "fixtures", root / "tests" / "fde_scenarios"):
        if not folder.is_dir():
            continue
        for path in folder.rglob("manifest.yaml"):
            if "eval_leak_gate" in path.parts:
                continue
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict) or data.get("leaked") is not True:
                continue
            pack_id = data.get("pack_id")
            if isinstance(pack_id, str) and pack_id:
                found.add(pack_id)
    return found


def parse_held_out(value: str) -> bool:
    if value == "yes":
        return True
    if value == "no":
        return False
    raise SystemExit("record_result: --held-out must be yes or no")


def write_sums(out: Path) -> None:
    files = [path for path in out.rglob("*") if path.is_file() and path.name != SUMS_NAME]
    lines = []
    for path in sorted(files, key=lambda item: item.relative_to(out).as_posix()):
        rel = path.relative_to(out).as_posix()
        lines.append(f"{sha256_file(path)}  {rel}")
    (out / SUMS_NAME).write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def verify_tree(out: Path) -> list[str]:
    """Empty when SHA256SUMS matches every other file and lists no extra."""
    sums_path = out / SUMS_NAME
    if not sums_path.is_file():
        return ["SHA256SUMS missing"]
    listed: dict[str, str] = {}
    errors: list[str] = []
    for raw in sums_path.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        digest, sep, name = raw.partition("  ")
        if not sep or len(digest) != 64:
            errors.append(f"bad SHA256SUMS line: {name or raw}")
            continue
        listed[name] = digest
        path = out / name
        if not path.is_file():
            errors.append(f"listed file missing: {name}")
            continue
        actual = sha256_file(path)
        if actual != digest:
            errors.append(f"hash mismatch: {name}")
    on_disk = {
        path.relative_to(out).as_posix()
        for path in out.rglob("*")
        if path.is_file() and path.name != SUMS_NAME
    }
    for name in sorted(on_disk - set(listed)):
        errors.append(f"file missing from SHA256SUMS: {name}")
    if MANIFEST_NAME not in listed:
        errors.append("manifest.json missing from SHA256SUMS")
    return errors


def write_run(
    out: Path,
    *,
    command: str,
    pack_id: str,
    held_out: bool,
    rule_served: int,
    model_ids: list[str],
    raw_paths: list[Path],
    root: Path | None = None,
    git_sha_value: str | None = None,
    timestamp: str | None = None,
) -> Path:
    if not command:
        raise ValueError("command")
    if not pack_id:
        raise ValueError("pack_id")
    if isinstance(rule_served, bool) or not isinstance(rule_served, int) or rule_served < 0:
        raise ValueError("rule_served")
    root = ROOT if root is None else root
    out.mkdir(parents=True, exist_ok=False)
    raw_dir = out / "raw"
    raw_dir.mkdir()
    for src in raw_paths:
        dest = raw_dir / src.name
        if dest.exists():
            raise ValueError(f"duplicate raw name: {src.name}")
        dest.write_bytes(src.read_bytes())
    manifest = {
        "command": command,
        "git_sha": git_sha(root) if git_sha_value is None else git_sha_value,
        "held_out": held_out,
        "leaked": pack_id in leaked_pack_ids(root),
        "model_ids": list(model_ids),
        "pack_id": pack_id,
        "rule_served_count": rule_served,
        "timestamp": timestamp if timestamp is not None else datetime.now(UTC).isoformat(),
    }
    (out / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    write_sums(out)
    return out


def self_check() -> int:
    import tempfile

    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pack = root / "tests" / "fixtures" / "curated_ceo"
        pack.mkdir(parents=True)
        (pack / "manifest.yaml").write_text(
            "pack_id: curated_ceo_52\nleaked: true\n",
            encoding="utf-8",
        )
        raw = root / "grade.txt"
        raw.write_text("stub output\n", encoding="utf-8")
        out = root / "results" / "run1"
        write_run(
            out,
            command="python scripts/verify/grade52.py --main",
            pack_id="curated_ceo_52",
            held_out=False,
            rule_served=0,
            model_ids=["stub"],
            raw_paths=[raw],
            root=root,
            git_sha_value="abc123",
            timestamp="2026-12-02T00:00:00+00:00",
        )
        body = json.loads((out / MANIFEST_NAME).read_text(encoding="utf-8"))
        if body.get("leaked") is not True:
            problems.append("leaked pack was recorded leaked false")
        if body.get("held_out") is not False:
            problems.append("held_out no was not false")
        if body.get("rule_served_count") != 0:
            problems.append("rule_served_count was not stored")
        if body.get("model_ids") != ["stub"]:
            problems.append("model_ids were not stored")
        if body.get("git_sha") != "abc123":
            problems.append("git_sha was not stored")
        if verify_tree(out):
            problems.append("fresh tree did not verify")
        raw_out = out / "raw" / "grade.txt"
        raw_out.write_text("tampered\n", encoding="utf-8")
        if not verify_tree(out):
            problems.append("tampered raw still verified")
        other = root / "results" / "held"
        write_run(
            other,
            command="held",
            pack_id="not-a-pack",
            held_out=True,
            rule_served=1,
            model_ids=[],
            raw_paths=[],
            root=root,
            git_sha_value="def456",
            timestamp="2026-12-02T00:00:01+00:00",
        )
        held_body = json.loads((other / MANIFEST_NAME).read_text(encoding="utf-8"))
        if held_body.get("held_out") is not True or held_body.get("leaked") is not False:
            problems.append("held-out yes or unleaked pack was stored wrong")
    if problems:
        print("\n".join(problems))
        return 1
    print("record_result self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--command")
    parser.add_argument("--pack-id")
    parser.add_argument("--held-out", choices=("yes", "no"))
    parser.add_argument("--rule-served", type=int)
    parser.add_argument("--model-id", action="append", default=[])
    parser.add_argument("--raw", type=Path, action="append", default=[])
    parser.add_argument("--git-sha")
    parser.add_argument("--timestamp")
    parser.add_argument("--root", type=Path)
    args = parser.parse_args(argv)
    if args.self_check:
        return self_check()
    if args.out is None or args.command is None or args.pack_id is None or args.held_out is None:
        raise SystemExit("record_result: --out --command --pack-id --held-out are required")
    if args.rule_served is None:
        raise SystemExit("record_result: --rule-served is required")
    write_run(
        args.out,
        command=args.command,
        pack_id=args.pack_id,
        held_out=parse_held_out(args.held_out),
        rule_served=args.rule_served,
        model_ids=list(args.model_id),
        raw_paths=list(args.raw),
        root=args.root,
        git_sha_value=args.git_sha,
        timestamp=args.timestamp,
    )
    errors = verify_tree(args.out)
    if errors:
        print("\n".join(errors))
        return 1
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
