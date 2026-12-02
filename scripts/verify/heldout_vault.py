"""CI entry for the held-out vault. Gold stays under evals/heldout.

  python scripts/verify/heldout_vault.py self-check
  DMS_HELDOUT_VAULT=1 python scripts/verify/heldout_vault.py nightly --dest DIR
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.heldout.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
