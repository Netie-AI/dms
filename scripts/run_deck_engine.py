"""Serve the in-repo deck engine (GET /skills, POST /compose, /check, /render).

No provider keys. No model calls. Numbers are copied from the evidence body.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_CORE = ROOT / "packages" / "core"
if str(_CORE) not in sys.path:
    sys.path.insert(0, str(_CORE))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="In-repo DMS deck engine HTTP service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args(argv)
    import uvicorn
    from dms_core.deck_engine_local import app

    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
