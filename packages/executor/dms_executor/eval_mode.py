"""DMS_EVAL_MODE. Unset is off. The digit 1 only.

A benchmark or scorer process sets the flag so an ask cannot read or write
learned memory, the verified-query store, answer logs, or an answer cache.
Product flags such as ``DMS_LEARNED_MEMORY`` and ``DMS_VQ_RAG`` stay on in
the environment; this gate still blocks those stores.

Not a word rule. Not a serving change when the flag is off.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

FLAG = "DMS_EVAL_MODE"
# Flags that would otherwise read or write saved answers. PR #995 may add
# durable learned SQL on the same stores; keep the names even before it merges.
STORE_FLAGS = (
    "DMS_LEARNED_MEMORY",
    "DMS_VQ_RAG",
    "DMS_HELDOUT_MEMORY",
)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_EVAL_MODE`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(FLAG) or "").strip() == "1"


def arm(env: dict[str, str] | None = None) -> None:
    """Turn eval isolation on. Scorers call this before the first ask."""
    target = os.environ if env is None else env
    target[FLAG] = "1"


def blocks_memory(env: Mapping[str, str] | None = None) -> bool:
    """True when a learned or verified store must not be read or written."""
    return enabled(env)


class EvalIsolation(RuntimeError):
    """A store was reached while ``DMS_EVAL_MODE=1``."""
