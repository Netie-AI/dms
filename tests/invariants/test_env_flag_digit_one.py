"""CI guard: DMS env flag parsers in packages/ and apps/ accept only digit 1.

INVARIANT-CHANGE: add scan that blocks new true/yes/on env flag parsers outside
``dms_core.env_flag`` (flags-digit-one).
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_SCAN_ROOTS = (_ROOT / "packages", _ROOT / "apps")
_ALLOW = frozenset({_ROOT / "packages" / "core" / "dms_core" / "env_flag.py"})
_BAD_PATTERNS = (
    re.compile(r'frozenset\(\s*\{\s*"1"\s*,\s*"true"'),
    re.compile(r'in\s+\{\s*"1"\s*,\s*"true"'),
)


def test_no_multi_token_env_flag_parsers() -> None:
  """New flag parsers must use ``dms_core.env_flag`` or ``== \"1\"`` only."""
  hits: list[str] = []
  for root in _SCAN_ROOTS:
    for path in root.rglob("*.py"):
      if path in _ALLOW:
        continue
      text = path.read_text(encoding="utf-8")
      for pattern in _BAD_PATTERNS:
        if pattern.search(text):
          hits.append(f"{path.relative_to(_ROOT)}:{pattern.pattern}")
          break
  assert not hits, "multi-token env flag parsers:\n" + "\n".join(sorted(hits))