"""Where the time of each question went: model calls against everything else.

Run in the rig after asking questions one at a time (REHEARSAL_PARALLEL=1).
Also times a trivial model call, which is what the CLI shim costs before any
thinking; a direct provider API does not start a program per call.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

WORK = Path("/work")


def trivial_call(upstream: str) -> float:
    body = {"model": "claude", "messages": [{"role": "user", "content": "Reply with: ok"}]}
    request = urllib.request.Request(
        upstream + "/v1/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json"},
    )
    started = time.time()
    with urllib.request.urlopen(request, timeout=180) as response:
        response.read()
    return round(time.time() - started, 1)


def main(ids: list[str]) -> None:
    state = json.loads((WORK / "state.json").read_text())
    calls = [json.loads(line) for line in (WORK / "lane.jsonl").read_text().splitlines()]
    for row in state.get("demo", []):
        if row["id"] not in ids:
            continue
        lo, hi = row["at"], row["at"] + row["seconds"]
        mine = [c["s"] for c in calls if lo <= c.get("at", 0) <= hi]
        print(row["id"], "total", row["seconds"], "calls", mine,
              "rest", round(row["seconds"] - sum(mine), 1))
    print("trivial call", [trivial_call(os.environ["REHEARSAL_SHIM"]) for _ in range(3)])


if __name__ == "__main__":
    main(sys.argv[1:])
