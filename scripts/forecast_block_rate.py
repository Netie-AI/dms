"""How often a forecast ask in the real chat loop gives a Forecast block. Run by hand.

Not in CI and not a test: every ask goes through a running DMS API, its model loop
and whatever model OpenVault routes to, so each ask can cost money. Point it only at
a server whose model calls you may spend, never at a paid service by accident.

The server needs ``DMS_ML_STUDIO=1`` and ``DMS_STUDIO_WORKFLOWS=1``. Each ask is
``POST /v1/chat/ask``. An ask "gave a block" when its answer was served (not
abstained) and carries ``forecast_request``: that is exactly when the chat page draws
the Forecast block. With ``--run`` the block's run is started too, and the outcome of
each run is counted: a forecast line, no line (no model beat the baseline, a right
answer), or refused.

    python scripts/forecast_block_rate.py --base-url http://127.0.0.1:8000 \\
        --space <space id> --times 10
    python scripts/forecast_block_rate.py --base-url ... --asks-file asks.json --run

``asks.json`` is a list of ``{"question": "...", "space_id": "..."}``; ``space_id``
falls back to ``--space``. Without it, the five default asks below are used. A bearer
token, when the server needs one, is read from the environment variable named by
``--token-env`` (default ``DMS_TOKEN``) and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections.abc import Mapping
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_ASKS = (
    "Forecast net revenue for the next 3 months",
    "What will monthly sales be over the next 6 months?",
    "Project revenue for each of the coming 3 months",
    "预测未来三个月的净收入",
    "Ramalkan hasil bersih untuk 3 bulan akan datang",
)


def gave_block(env: Mapping[str, Any]) -> bool:
    """The chat page draws the Forecast block for this answer."""
    request = env.get("forecast_request")
    return env.get("abstained") is not True and isinstance(request, Mapping) and bool(request)


def _call(
    method: str, url: str, token: str, body: Mapping[str, Any] | None = None, timeout: float = 300
) -> tuple[int, Any]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    req = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310 - the operator sets the base
            raw, status = resp.read(), int(resp.status)
    except HTTPError as exc:
        raw, status = exc.read(), int(exc.code)
    except (URLError, TimeoutError) as exc:
        return 0, {"error": type(exc).__name__}
    try:
        return status, json.loads(raw or b"{}")
    except ValueError:
        return status, {"error": "not_json"}


def _run_outcome(base: str, token: str, env: Mapping[str, Any], space: str, question: str) -> str:
    req = env["forecast_request"]
    status, got = _call(
        "POST",
        f"{base}/v1/studio/ml/forecasts",
        token,
        {
            "question": question,
            "space_id": space,
            "sql": req["sql"],
            "month_column": req["month_column"],
            "value_column": req["value_column"],
            "months_ahead": req["months_ahead"],
        },
    )
    if status != 202:
        return f"start_http_{status}"
    run_id = got.get("run_id", "")
    for _ in range(400):
        status, doc = _call("GET", f"{base}/v1/studio/ml/runs/{run_id}?space_id={space}", token)
        if status != 200:
            return f"read_http_{status}"
        if doc.get("status") not in {"queued", "running"}:
            out = (doc.get("output") or {}).get("status")
            if out == "forecast":
                return "line"
            if out == "no_better_than_baseline":
                return "no_line"
            return f"refused:{(doc.get('output') or {}).get('reason')}"
        time.sleep(0.5)
    return "run_open"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", required=True, help="DMS API base, e.g. http://127.0.0.1:8000")
    parser.add_argument("--space", default="", help="Space id for asks that name none")
    parser.add_argument("--asks-file", default="", help="JSON list of {question, space_id}")
    parser.add_argument("--times", type=int, default=10, help="How many times each ask is sent")
    parser.add_argument("--run", action="store_true", help="Also start each block's run")
    parser.add_argument("--token-env", default="DMS_TOKEN")
    args = parser.parse_args(argv)
    if args.asks_file:
        with open(args.asks_file, encoding="utf-8") as handle:
            asks = [
                (str(a["question"]), str(a.get("space_id") or args.space)) for a in json.load(handle)
            ]
    else:
        asks = [(q, args.space) for q in DEFAULT_ASKS]
    if any(not space for _q, space in asks):
        parser.error("every ask needs a Space: pass --space or space_id in the asks file")
    base = args.base_url.rstrip("/")
    token = os.environ.get(args.token_env, "")
    total = blocks = 0
    outcomes: dict[str, int] = {}
    for question, space in asks:
        got = 0
        for _ in range(args.times):
            status, env = _call(
                "POST", f"{base}/v1/chat/ask", token, {"question": question, "space_id": space}
            )
            total += 1
            if status == 200 and isinstance(env, dict) and gave_block(env):
                got += 1
                if args.run:
                    outcome = _run_outcome(base, token, env, space, question)
                    outcomes[outcome] = outcomes.get(outcome, 0) + 1
            elif status != 200:
                outcomes[f"ask_http_{status}"] = outcomes.get(f"ask_http_{status}", 0) + 1
        blocks += got
        print(f"{got}/{args.times} gave a block: {question}")
    print(f"total: {blocks}/{total} asks gave a Forecast block")
    if outcomes:
        print("outcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(outcomes.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
