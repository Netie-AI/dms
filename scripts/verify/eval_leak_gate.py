"""Fail when eval text shows up in runtime code, or the phrase allowlist grows.

AUD-02. Needles are the question, the gold SQL, and the answer string from the
52 pack, the FDE pack, and BIRD or Spider files when those files are in the
tree. A needle matches a non-test runtime file when the normalised text is a
substring, or when the share of its word n-grams in that file is at or above
``NGRAM_THRESHOLD``. Normalised means lowercase with whitespace collapsed.

Today's hits are ``eval_leak_allowlist.txt``. That file may only shrink. A new
hit fails. A line that is no longer a hit must be removed. The day-1 key set
is ``eval_leak_allowlist.ceiling`` and must not gain a key.

The same command fails when ``word_rule_allowlist.txt`` grows. That is the
phrase-match allowlist. It already ratchets down; this gate refuses a bigger
one too.

No serving flag. Output is path, kind, match, and a sha256. The needle text
stays out of the log.

    python scripts/verify/eval_leak_gate.py --self-check
    python scripts/verify/eval_leak_gate.py --check
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = Path(__file__).with_name("eval_leak_allowlist.txt")
CEILING_PATH = Path(__file__).with_name("eval_leak_allowlist.ceiling")
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "eval_leak_gate"

# Word 4-grams. A needle with fewer than MIN_FUZZY_GRAMS grams is exact-only.
NGRAM_N = 4
NGRAM_THRESHOLD = 0.8
MIN_FUZZY_GRAMS = 4
# Shorter than this is not distinctive (a count, a token, a cell).
MIN_NEEDLE_CHARS = 24
# ponytail: one read of the whole file. A larger runtime file fails closed
# rather than being skipped. Upgrade is a windowed scan.
MAX_BYTES = 5_000_000

SCAN_DIRS = ("packages", "apps", "deploy", "alembic")
SCAN_SUFFIXES = {".py", ".yaml", ".yml", ".json", ".toml", ".sql", ".ini", ".cfg", ".conf"}
DATA_SUFFIXES = {".yaml", ".yml", ".json", ".jsonl"}
QUESTION_KEYS = frozenset({"question", "utterance"})
SQL_KEYS = frozenset({"sql", "gold_sql", "query", "SQL"})
ANSWER_KEYS = frozenset({"answer", "gold_answer", "expected_answer"})
PACK_DIRS = (
    ("curated_ceo_52", "tests/fixtures/curated_ceo"),
    ("fde", "tests/fde_scenarios"),
    ("bird", "tests/fixtures/bird_minidev"),
)
_SKIP_WALK = frozenset({".git", "__pycache__", "node_modules", ".venv", "eval_leak_gate"})


@dataclass(frozen=True)
class Needle:
    pack_id: str
    kind: str
    normalized: str
    digest: str


@dataclass(frozen=True)
class Hit:
    path: str
    kind: str
    match: str
    digest: str

    @property
    def key(self) -> str:
        return f"{self.path}\t{self.kind}\t{self.match}\t{self.digest}"


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


def digest_of(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def word_ngrams(text: str, n: int = NGRAM_N) -> set[str]:
    words = text.split(" ")
    if len(words) < n:
        return set()
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def _needle(pack_id: str, kind: str, raw: str) -> Needle | None:
    if not isinstance(raw, str):
        return None
    normalized = normalize(raw)
    if len(normalized) < MIN_NEEDLE_CHARS:
        return None
    return Needle(pack_id, kind, normalized, digest_of(normalized))


def _walk(node: object, pack_id: str, out: list[Needle]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            kind = None
            if key in QUESTION_KEYS:
                kind = "question"
            elif key in SQL_KEYS:
                kind = "sql"
            elif key in ANSWER_KEYS:
                kind = "answer"
            if kind is not None:
                item = _needle(pack_id, kind, value)
                if item is not None:
                    out.append(item)
            else:
                _walk(value, pack_id, out)
    elif isinstance(node, list):
        for item in node:
            _walk(item, pack_id, out)


def _load_data(path: Path) -> object:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        rows = []
        for line in text.splitlines():
            stripped = line.strip()
            if stripped:
                rows.append(json.loads(stripped))
        return rows
    if path.suffix.lower() == ".json":
        return json.loads(text)
    return yaml.safe_load(text)


def _data_files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    files = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        if _SKIP_WALK.intersection(path.parts):
            continue
        if path.suffix.lower() in DATA_SUFFIXES:
            files.append(path)
    return files


def _spider_files(root: Path) -> list[Path]:
    found = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if _SKIP_WALK.intersection(path.parts):
            continue
        if "spider" not in path.name.lower():
            continue
        if path.suffix.lower() not in DATA_SUFFIXES:
            continue
        found.append(path)
    return found


def load_needles(root: Path | None = None) -> list[Needle]:
    """Distinct needles. The same string in one pack is one needle."""
    root = ROOT if root is None else root
    raw: list[Needle] = []
    for pack_id, relative in PACK_DIRS:
        for path in _data_files(root / relative):
            _walk(_load_data(path), pack_id, raw)
    for path in _spider_files(root):
        _walk(_load_data(path), "spider", raw)
    seen: set[tuple[str, str, str]] = set()
    needles: list[Needle] = []
    for item in raw:
        key = (item.pack_id, item.kind, item.digest)
        if key in seen:
            continue
        seen.add(key)
        needles.append(item)
    return needles


def _match_file(text: str, needles: list[Needle]) -> list[tuple[Needle, str]]:
    hay = normalize(text)
    if len(hay) < MIN_NEEDLE_CHARS:
        return []
    found: list[tuple[Needle, str]] = []
    hay_grams: set[str] | None = None
    for needle in needles:
        if needle.normalized in hay:
            found.append((needle, "exact"))
            continue
        grams = word_ngrams(needle.normalized)
        if len(grams) < MIN_FUZZY_GRAMS:
            continue
        if hay_grams is None:
            hay_grams = word_ngrams(hay)
        if len(grams & hay_grams) / len(grams) >= NGRAM_THRESHOLD:
            found.append((needle, "ngram"))
    return found


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def scan_paths(root: Path, files: list[Path], needles: list[Needle]) -> list[Hit]:
    """Hits in ``files``. Exact wins when the same needle is also an n-gram."""
    best: dict[tuple[str, str, str], Hit] = {}
    for path in files:
        if path.stat().st_size > MAX_BYTES:
            raise RuntimeError(f"runtime file too large to scan: {_rel(root, path)}")
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError:
            raise RuntimeError(f"runtime file is not utf-8: {_rel(root, path)}") from None
        rel = _rel(root, path)
        for needle, match in _match_file(text, needles):
            slot = (rel, needle.kind, needle.digest)
            hit = Hit(rel, needle.kind, match, needle.digest)
            current = best.get(slot)
            if current is None or (current.match != "exact" and match == "exact"):
                best[slot] = hit
    return sorted(best.values(), key=lambda item: item.key)


def runtime_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in SCAN_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix.lower() not in SCAN_SUFFIXES:
                continue
            files.append(path)
    return files


def scan_runtime(root: Path | None = None, needles: list[Needle] | None = None) -> list[Hit]:
    root = ROOT if root is None else root
    loaded = load_needles(root) if needles is None else needles
    return scan_paths(root, runtime_files(root), loaded)


def _key_lines(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def allowlist_keys(text: str) -> set[str]:
    return set(_key_lines(text))


def ceiling_keys(text: str) -> set[str]:
    return set(_key_lines(text))


def ceiling_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def violations(hits: list[Hit], *, allow_text: str, ceiling_text: str) -> list[str]:
    """New hits, a bigger allowlist, and stale lines that must come out."""
    allow = allowlist_keys(allow_text)
    ceiling = ceiling_keys(ceiling_text)
    found = {hit.key for hit in hits}
    messages: list[str] = []
    for key in sorted(allow - ceiling):
        messages.append(f"eval leak allowlist key is not in the day-1 ceiling: {key}")
    for key in sorted(found - allow):
        messages.append(f"new eval leak: {key}")
    for key in sorted(allow - found):
        messages.append(f"eval leak allowlist line is gone from the tree; remove it: {key}")
    return messages


def render_allowlist(hits: list[Hit]) -> str:
    header = (
        "# Eval leaks found in runtime code. This file may only shrink.\n"
        "# Do not add a key. Remove a line when that leak is gone.\n"
        "# Columns: path, kind, match, sha256. No question text.\n"
    )
    body = "\n".join(hit.key for hit in sorted(hits, key=lambda item: item.key))
    return header + body + ("\n" if body else "")


def render_ceiling(hits: list[Hit]) -> str:
    keys = sorted({hit.key for hit in hits})
    return "\n".join(keys) + ("\n" if keys else "")


def phrase_violations() -> list[str]:
    """The question-text rule allowlist. Growth fails. Shrink is a deletion."""
    import rule_inventory

    sites = rule_inventory.scan_roots()
    messages = rule_inventory.violations(
        sites,
        allow_text=rule_inventory.ALLOWLIST_PATH.read_text(encoding="utf-8"),
        ceiling_text=rule_inventory.CEILING_PATH.read_text(encoding="utf-8"),
    )
    return [f"phrase-match allowlist: {message}" for message in messages]


def phrase_site_count() -> int:
    import rule_inventory

    return len(rule_inventory.scan_roots())


def check(root: Path | None = None) -> list[str]:
    root = ROOT if root is None else root
    hits = scan_runtime(root)
    messages = violations(
        hits,
        allow_text=ALLOWLIST_PATH.read_text(encoding="utf-8"),
        ceiling_text=CEILING_PATH.read_text(encoding="utf-8"),
    )
    if root.resolve() == ROOT.resolve():
        messages.extend(phrase_violations())
    return messages


def prove_fixtures() -> list[str]:
    """The planted pack must fail a gate that has not grandfathered it."""
    problems: list[str] = []
    pack = FIXTURE_DIR / "pack.yaml"
    needles: list[Needle] = []
    _walk(_load_data(pack), "canary", needles)
    exact = scan_paths(FIXTURE_DIR, [FIXTURE_DIR / "runtime_exact.py"], needles)
    fuzzy = scan_paths(FIXTURE_DIR, [FIXTURE_DIR / "runtime_fuzzy.py"], needles)
    low = scan_paths(FIXTURE_DIR, [FIXTURE_DIR / "runtime_low.py"], needles)

    def _has(hits: list[Hit], kind: str, match: str) -> bool:
        return any(hit.kind == kind and hit.match == match for hit in hits)

    if not _has(exact, "question", "exact"):
        problems.append("planted exact question was not caught")
    if not _has(exact, "sql", "exact"):
        problems.append("planted exact sql was not caught")
    if not _has(exact, "answer", "exact"):
        problems.append("planted exact answer was not caught")
    if _has(fuzzy, "question", "exact"):
        problems.append("fuzzy plant matched as an exact substring")
    if not _has(fuzzy, "question", "ngram"):
        problems.append("planted fuzzy question was not caught")
    if low:
        problems.append("low-overlap plant was flagged")
    fresh = violations(exact, allow_text="", ceiling_text="")
    if not any(message.startswith("new eval leak:") for message in fresh):
        problems.append("empty allowlist did not fail the planted leak")
    grown = "packages/planted.py\tquestion\texact\t" + ("ab" * 32) + "\n"
    growth = violations(exact, allow_text=grown, ceiling_text="")
    if not any("not in the day-1 ceiling" in message for message in growth):
        problems.append("allowlist growth was not rejected")
    blob = "\n".join(fresh + growth)
    if "canary leak question" in blob or "quadrature_table" in blob:
        problems.append("needle text was written into the gate output")
    import rule_inventory

    sites = rule_inventory.scan_roots()
    allow = rule_inventory.ALLOWLIST_PATH.read_text(encoding="utf-8")
    ceiling = rule_inventory.CEILING_PATH.read_text(encoding="utf-8")
    extra = allow + "packages/planted.py:2\tin\tf\t'planted' in question\t#1\n"
    phrase = rule_inventory.violations(sites, allow_text=extra, ceiling_text=ceiling)
    if not any("not in the day-1 ceiling" in message for message in phrase):
        problems.append("phrase-match allowlist growth was not rejected")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--self-check" in args:
        problems = prove_fixtures()
        problems.extend(check())
        if problems:
            print("\n".join(problems))
            return 1
        hits = scan_runtime()
        print(
            f"fixtures=ok needles={len(load_needles())} leaks={len(hits)} "
            f"phrase_sites={phrase_site_count()}"
        )
        return 0
    if "--check" in args:
        hits = scan_runtime()
        messages = check()
        print(f"needles={len(load_needles())} leaks={len(hits)} phrase_sites={phrase_site_count()}")
        if messages:
            print("\n".join(messages))
            return 1
        print("OK")
        return 0
    hits = scan_runtime()
    print(f"leaks={len(hits)}")
    for hit in hits:
        print(hit.key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
