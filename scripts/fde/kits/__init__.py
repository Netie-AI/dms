"""Kit registry. Pipeline stages register here. Later kits add one module."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Ctx = Any
Runner = Callable[[Ctx], dict[str, Any]]


@dataclass(frozen=True)
class KitSpec:
    name: str
    stage: str
    run: Runner
    catalogue: tuple[tuple[str, str, str], ...]
    requires_flag: str = ""
    #: False for a kit that runs once per engagement through its module's ``main``
    #: (``kit.py <verb>``). ``kit.py run`` and ``--stage all`` leave it out.
    pipeline: bool = True


_order: list[str] = []
_by_name: dict[str, KitSpec] = {}
_loaded = False


def register(spec: KitSpec) -> None:
    if spec.name not in _by_name:
        _order.append(spec.name)
    _by_name[spec.name] = spec


def load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    from kits import pipeline

    pipeline.register_kits()
    folder = Path(__file__).parent
    for path in sorted(folder.glob("*.py")):
        if path.stem in {"__init__", "pipeline"}:
            continue
        importlib.import_module(f"kits.{path.stem}")


def ordered(*, pipeline_only: bool = False) -> list[KitSpec]:
    load()
    specs = [_by_name[name] for name in _order]
    return [spec for spec in specs if spec.pipeline] if pipeline_only else specs


def get(name: str) -> KitSpec | None:
    load()
    return _by_name.get(name)
