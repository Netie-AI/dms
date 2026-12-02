"""Write one eval run under results/ with a manifest and SHA256SUMS.

AUD-03. The manifest records the command, git sha, model ids, timestamp,
pack id, whether the pack was held out, and how many answers were rule-served.
A pack whose manifest says ``leaked: true`` is copied onto the run as
``leaked``. Raw outputs are stored beside the manifest. The manifest binds
each raw file's sha256, and the git sha is ``git rev-parse HEAD``. The run
directory is a real directory under ``results/``. A raw file the leak gate
would load as a pack, or scan as runtime, is refused. SHA256SUMS covers
every file except itself, and a path in it cannot leave the run.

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
    """Full HEAD. One trailing newline is the rev-parse terminator, not part of the sha."""
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    text = proc.stdout
    if text.endswith("\n"):
        text = text[:-1]
    if (
        proc.returncode != 0
        or len(text) != 40
        or any(char not in "0123456789abcdef" for char in text)
    ):
        raise ValueError("record_result: git sha is not a full rev-parse HEAD")
    return text


def prepare_git(root: Path) -> None:
    """One commit so a self-check has a real HEAD. Not used on a product checkout."""
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "record-result@example.com"],
        cwd=root,
        check=True,
    )
    subprocess.run(["git", "config", "user.name", "record-result"], cwd=root, check=True)
    marker = root / ".record-result-self-check"
    marker.write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", ".record-result-self-check"], cwd=root, check=True)
    subprocess.run(
        ["git", "commit", "-m", "record-result self-check"],
        cwd=root,
        check=True,
        capture_output=True,
    )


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


def _confined(out: Path, name: str) -> Path | None:
    """A listed path that stays inside the run. ``..`` and a symlink do not."""
    if not name or "\\" in name or name.startswith("/"):
        return None
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        return None
    cursor = out
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    try:
        resolved = (out / rel).resolve()
        resolved.relative_to(out.resolve())
    except ValueError:
        return None
    return resolved


def verify_tree(out: Path) -> list[str]:
    """Empty when SHA256SUMS, the manifest's file hashes, and the bytes agree."""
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
        path = _confined(out, name)
        if path is None:
            errors.append(f"SHA256SUMS path escapes the run: {name}")
            continue
        listed[name] = digest
        if not path.is_file():
            errors.append(f"listed file missing: {name}")
            continue
        actual = sha256_file(path)
        if actual != digest:
            errors.append(f"hash mismatch: {name}")
    on_disk = {
        path.relative_to(out).as_posix()
        for path in out.rglob("*")
        if path.is_file() and path.name != SUMS_NAME and not path.is_symlink()
    }
    for name in sorted(on_disk - set(listed)):
        errors.append(f"file missing from SHA256SUMS: {name}")
    if MANIFEST_NAME not in listed:
        errors.append("manifest.json missing from SHA256SUMS")
    manifest_path = out / MANIFEST_NAME
    bound: dict[str, str] = {}
    if manifest_path.is_file():
        try:
            body = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            body = None
        files = body.get("files") if isinstance(body, dict) else None
        if not isinstance(files, dict):
            errors.append("manifest has no file hashes")
        else:
            for key, value in files.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    errors.append("manifest file hashes are not strings")
                    continue
                bound[key] = value
    else:
        errors.append("manifest has no file hashes")
    for name, digest in bound.items():
        path = _confined(out, name)
        if path is None or not path.is_file():
            errors.append(f"manifest file missing: {name}")
            continue
        if sha256_file(path) != digest:
            errors.append(f"manifest file hash does not match bytes: {name}")
    for name in sorted(on_disk):
        if name.startswith("raw/") and name not in bound:
            errors.append(f"raw file missing from manifest: {name}")
    return errors


def _require_under_results(out: Path, root: Path) -> None:
    results = root / "results"
    if results.is_symlink():
        raise ValueError("record_result: results/ must not be a symlink")
    if results.exists() and not results.is_dir():
        raise ValueError("record_result: results/ must be a real directory")
    results.mkdir(exist_ok=True)
    if results.is_symlink() or not results.is_dir():
        raise ValueError("record_result: results/ must be a real directory")
    if out.is_symlink():
        raise ValueError("record_result: out must not be a symlink")
    try:
        rel = out.resolve().relative_to(results.resolve())
    except ValueError:
        raise ValueError("record_result: out must be under results/") from None
    if not rel.parts or ".." in rel.parts:
        raise ValueError("record_result: out must be under results/")
    cursor = results
    for part in rel.parts[:-1]:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError("record_result: symlink under results/")


def _refuse_leak_source(root: Path, dest: Path) -> None:
    """A raw file the leak gate would load as a pack, or scan as runtime, is refused."""
    from eval_leak_gate import _SKIP_WALK, DATA_SUFFIXES, PACK_DIRS, SCAN_DIRS, SCAN_SUFFIXES

    try:
        rel = dest.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("record_result: raw output would leave the repo") from exc
    if _SKIP_WALK.intersection(rel.parts):
        return
    suffix = dest.suffix.lower()
    if rel.parts and rel.parts[0] in SCAN_DIRS and suffix in SCAN_SUFFIXES:
        raise ValueError("record_result: raw output would land in runtime code")
    for _pack_id, relative in PACK_DIRS:
        prefix = Path(relative).parts
        if rel.parts[: len(prefix)] == prefix and suffix in DATA_SUFFIXES:
            raise ValueError("record_result: raw output would land in an eval pack")
    if "spider" in dest.name.lower() and suffix in DATA_SUFFIXES:
        raise ValueError("record_result: raw output would be loaded as an eval pack")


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
    timestamp: str | None = None,
) -> Path:
    if not command:
        raise ValueError("command")
    if not pack_id:
        raise ValueError("pack_id")
    if isinstance(rule_served, bool) or not isinstance(rule_served, int) or rule_served < 0:
        raise ValueError("rule_served")
    root = ROOT if root is None else root
    _require_under_results(out, root)
    planned: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for src in raw_paths:
        name = src.name
        if not name or name in {".", ".."} or "/" in name or "\\" in name or name in seen:
            raise ValueError(f"duplicate raw name: {name}")
        seen.add(name)
        dest = out / "raw" / name
        _refuse_leak_source(root, dest)
        planned.append((src, name))
    sha = git_sha(root)
    out.mkdir(parents=True, exist_ok=False)
    raw_dir = out / "raw"
    raw_dir.mkdir()
    files: dict[str, str] = {}
    for src, name in planned:
        dest = raw_dir / name
        dest.write_bytes(src.read_bytes())
        files[f"raw/{name}"] = sha256_file(dest)
    manifest = {
        "command": command,
        "files": files,
        "git_sha": sha,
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
        prepare_git(root)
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
        if body.get("git_sha") != git_sha(root):
            problems.append("git_sha was not HEAD")
        if body.get("files") != {"raw/grade.txt": sha256_file(out / "raw" / "grade.txt")}:
            problems.append("manifest does not bind the raw file")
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
