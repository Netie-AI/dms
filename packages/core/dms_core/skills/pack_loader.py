"""Generic skill-pack registry. Off unless ``DMS_SKILL_RUNNER`` is the digit 1.

Scans operator-supplied directories from ``DMS_SKILL_PACKS_DIR`` (comma- or
colon-separated). Each pack is a folder with optional ``README.md``,
``skills/<skill_id>/SKILL.md``, and ``connectors/*.json``. Nothing in this
module names a dataset, a warehouse, or a demo skill.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dms_core.skills.errors import SkillError
from dms_core.skills.validate import parse_frontmatter

FLAG = "DMS_SKILL_RUNNER"
PACKS_DIR_ENV = "DMS_SKILL_PACKS_DIR"

_SAFE_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}$")
_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_INSTRUCTION_CAP = 16_000
_TEXT_CAP = 4_000


def enabled() -> bool:
    """True only when ``DMS_SKILL_RUNNER`` is ``1`` after stripping. Unset is off."""
    return os.environ.get(FLAG, "0").strip() == "1"


@dataclass(frozen=True)
class SkillRecord:
    pack_id: str
    skill_id: str
    name: str
    description: str
    instructions_markdown: str
    declared_connectors: tuple[str, ...] = ()
    source_path: str = ""
    inputs: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()


@dataclass(frozen=True)
class PackRecord:
    pack_id: str
    name: str
    description: str
    source_path: str
    declared_connectors: tuple[str, ...] = ()
    skills: tuple[SkillRecord, ...] = field(default_factory=tuple)


class PackPathError(SkillError):
    """A pack or skill path left the allowed roots."""


def split_pack_dirs(raw: str | None = None) -> list[str]:
    """Split ``DMS_SKILL_PACKS_DIR`` on commas, then colons.

    Comma wins so a Windows drive letter can stay intact when the operator
    lists ``C:\\packs,D:\\more``. On POSIX, ``a:b`` is two roots.
    """
    text = (raw if raw is not None else os.environ.get(PACKS_DIR_ENV, "")).strip()
    if not text:
        return []
    chunks: list[str] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if os.name == "nt":
            chunks.append(part)
            continue
        chunks.extend(bit.strip() for bit in part.split(":") if bit.strip())
    return chunks


def _resolve_root(raw: str) -> Path | None:
    try:
        path = Path(raw).expanduser()
    except (OSError, ValueError):
        return None
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_dir():
        return None
    return resolved


def _inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve(strict=False).relative_to(root)
    except (ValueError, OSError, RuntimeError):
        return False
    return True


def _safe_id(value: str) -> str | None:
    text = (value or "").strip()
    if not _SAFE_ID.fullmatch(text):
        return None
    if text in {".", ".."}:
        return None
    return text


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", (value or "").strip().lower()).strip("-")
    return (cleaned[:80] or "pack")


def _read_text(path: Path, *, cap: int = _INSTRUCTION_CAP) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    if len(text) > cap:
        return text[:cap]
    return text


def _heading_sections(text: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current = "preamble"
    buf: list[str] = []
    title = ""
    for line in (text or "").splitlines():
        match = _HEADING.match(line)
        if match:
            if current:
                sections[current] = "\n".join(buf).strip()
            heading = match.group(2).strip()
            level = len(match.group(1))
            if level == 1 and not title:
                title = heading
                current = "preamble"
            else:
                current = heading.casefold()
            buf = []
            continue
        buf.append(line)
    sections[current] = "\n".join(buf).strip()
    if title:
        sections.setdefault("name", title)
    return sections


def _first_paragraph(text: str) -> str:
    for block in (text or "").split("\n\n"):
        line = " ".join(block.split())
        if line:
            return line[:1024]
    return ""


def _list_items(text: str) -> tuple[str, ...]:
    items: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped[:2] in {"- ", "* "}:
            items.append(stripped[2:].strip())
        elif stripped[:3] in {f"{i}. " for i in range(1, 10)} or (
            len(stripped) > 2 and stripped[0].isdigit() and stripped[1] == "."
        ):
            items.append(stripped.split(".", 1)[1].strip())
    return tuple(item for item in items if item)[:32]


def parse_skill_markdown(text: str, *, fallback_name: str) -> dict[str, Any]:
    """Name, description, inputs, and steps from frontmatter or headings."""
    meta: dict[str, str] = {}
    body = text or ""
    if body.lstrip().startswith("---"):
        try:
            meta, body = parse_frontmatter(body)
        except SkillError:
            meta = {}
            body = text or ""
    sections = _heading_sections(body)
    name = str(meta.get("name") or sections.get("name") or fallback_name).strip()
    description = " ".join(
        str(meta.get("description") or sections.get("description") or "").split()
    )
    if not description:
        description = _first_paragraph(sections.get("preamble") or body)
    inputs = _list_items(sections.get("inputs") or str(meta.get("inputs") or ""))
    steps = _list_items(sections.get("steps") or str(meta.get("steps") or ""))
    return {
        "name": name[:120] or fallback_name,
        "description": (description or name)[:1024],
        "instructions_markdown": (text or "")[:_INSTRUCTION_CAP],
        "inputs": inputs,
        "steps": steps,
    }


def _load_connectors(pack_root: Path) -> tuple[str, ...]:
    folder = pack_root / "connectors"
    if not folder.is_dir() or not _inside(pack_root, folder):
        return ()
    names: list[str] = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return ()
    for entry in entries:
        if entry.suffix.lower() != ".json":
            continue
        if not _inside(pack_root, entry):
            continue
        stem = _safe_id(entry.stem) or _slug(entry.stem)
        try:
            payload = json.loads(_read_text(entry, cap=_TEXT_CAP) or "{}")
        except json.JSONDecodeError:
            names.append(stem)
            continue
        if isinstance(payload, dict):
            for key in ("id", "name", "type"):
                raw = str(payload.get(key) or "").strip()
                token = _safe_id(raw) or (_slug(raw) if raw else "")
                if token:
                    names.append(token)
                    break
            else:
                names.append(stem)
        else:
            names.append(stem)
    # Preserve order, drop duplicates.
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
    return tuple(out)


def _load_skill(
    pack_root: Path,
    pack_id: str,
    skill_dir: Path,
    pack_connectors: tuple[str, ...],
) -> SkillRecord | None:
    if not _inside(pack_root, skill_dir):
        return None
    skill_id = _safe_id(skill_dir.name)
    if skill_id is None:
        return None
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file() or not _inside(pack_root, skill_md):
        return None
    parsed = parse_skill_markdown(_read_text(skill_md), fallback_name=skill_id)
    return SkillRecord(
        pack_id=pack_id,
        skill_id=skill_id,
        name=str(parsed["name"]),
        description=str(parsed["description"]),
        instructions_markdown=str(parsed["instructions_markdown"]),
        declared_connectors=pack_connectors,
        source_path=str(skill_md.resolve(strict=False)),
        inputs=tuple(parsed["inputs"]),
        steps=tuple(parsed["steps"]),
    )


def _load_pack(root: Path) -> PackRecord | None:
    pack_id = _safe_id(root.name) or _slug(root.name)
    readme = ""
    readme_path = root / "README.md"
    if readme_path.is_file() and _inside(root, readme_path):
        readme = _read_text(readme_path, cap=_TEXT_CAP)
    sections = _heading_sections(readme)
    name = str(sections.get("name") or root.name).strip()[:120] or pack_id
    description = _first_paragraph(sections.get("preamble") or readme) or name
    connectors = _load_connectors(root)
    skills_root = root / "skills"
    loaded: list[SkillRecord] = []
    if skills_root.is_dir() and _inside(root, skills_root):
        try:
            children = sorted(skills_root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            children = []
        for child in children:
            if not child.is_dir():
                continue
            record = _load_skill(root, pack_id, child, connectors)
            if record is not None:
                loaded.append(record)
    return PackRecord(
        pack_id=pack_id,
        name=name,
        description=description[:1024],
        source_path=str(root),
        declared_connectors=connectors,
        skills=tuple(loaded),
    )


def load_packs(roots: list[str] | None = None) -> tuple[PackRecord, ...]:
    """Scan pack roots. Unknown or unsafe paths are skipped, never followed out."""
    listed = roots if roots is not None else split_pack_dirs()
    packs: list[PackRecord] = []
    seen: set[str] = set()
    for raw in listed:
        root = _resolve_root(raw)
        if root is None:
            continue
        pack = _load_pack(root)
        if pack is None or pack.pack_id in seen:
            continue
        seen.add(pack.pack_id)
        packs.append(pack)
    return tuple(packs)


def get_skill(
    pack_id: str,
    skill_id: str,
    *,
    packs: tuple[PackRecord, ...] | None = None,
) -> SkillRecord:
    """Look up one skill from the registry. Rejects path-like ids."""
    pack_token = _safe_id(pack_id)
    skill_token = _safe_id(skill_id)
    if pack_token is None or skill_token is None:
        raise PackPathError("skill_path_rejected")
    registry = packs if packs is not None else load_packs()
    for pack in registry:
        if pack.pack_id != pack_token:
            continue
        for skill in pack.skills:
            if skill.skill_id == skill_token:
                return skill
    raise PackPathError("skill_not_found")


def packs_as_dicts(
    packs: tuple[PackRecord, ...] | None = None, *, public: bool = False
) -> list[dict[str, Any]]:
    registry = packs if packs is not None else load_packs()
    out: list[dict[str, Any]] = []
    for pack in registry:
        skills = []
        for skill in pack.skills:
            row: dict[str, Any] = {
                "pack_id": skill.pack_id,
                "skill_id": skill.skill_id,
                "name": skill.name,
                "description": skill.description,
                "declared_connectors": list(skill.declared_connectors),
                "inputs": list(skill.inputs),
                "steps": list(skill.steps),
            }
            if not public:
                row["source_path"] = skill.source_path
            skills.append(row)
        item: dict[str, Any] = {
            "pack_id": pack.pack_id,
            "name": pack.name,
            "description": pack.description,
            "declared_connectors": list(pack.declared_connectors),
            "skills": skills,
        }
        if not public:
            item["source_path"] = pack.source_path
        out.append(item)
    return out
