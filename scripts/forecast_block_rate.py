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

    python scripts/forecast_block_rate.py --base-url ... --space <space id> \\
        --questions-file more.txt --save /tmp/forecast_asks.json --run

``asks.json`` is a list of ``{"question": "...", "space_id": "..."}``; ``space_id``
falls back to ``--space``. Without it, the five default asks below are used.
``--questions-file`` adds further questions, one a line, asked in ``--space``. A bearer
token, when the server needs one, is read from the environment variable named by
``--token-env`` (default ``DMS_TOKEN``) and never printed.

The block's run is started with the body the chat page sends, ``year_column`` included
when the answer names one. The script prints how many model calls the server counted.
``--save`` writes one JSON file: for each ask the question, the text the person reads,
the rows, the model calls, the seconds and the run's outcome. It holds no key, no
server address, no Space id, no user and no session. The rows are stored as the server
served them, so point it at invented data only.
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


def run_body(env: Mapping[str, Any], space: str, question: str) -> dict[str, Any]:
    """The body the chat page sends to start the block's run, ``year_column`` and all."""
    req = env["forecast_request"]
    body: dict[str, Any] = {
        "question": question,
        "space_id": space,
        "sql": req["sql"],
        "month_column": req["month_column"],
        "value_column": req["value_column"],
        "months_ahead": req["months_ahead"],
    }
    if req.get("year_column"):
        # The month in two columns: the page sends the year's column too.
        body["year_column"] = req["year_column"]
    return body


def model_calls(env: Mapping[str, Any]) -> int | None:
    """How many model calls the server counted for this answer, None when it said nothing."""
    calls = env.get("model_calls")
    return calls if isinstance(calls, int) and not isinstance(calls, bool) else None


def record(
    question: str, env: Mapping[str, Any], seconds: float, run: str | None = None
) -> dict[str, Any]:
    """What is kept of one ask: what the person reads, the rows, the model calls, the time.

    Nothing else from the answer: no server address, no token, no Space, no user, no
    session and no audit id.
    """
    rows = env.get("rows")
    out: dict[str, Any] = {
        "question": question,
        "text": env.get("text") if isinstance(env.get("text"), str) else "",
        "rows": rows if isinstance(rows, list) else [],
        "abstained": env.get("abstained") is True,
        "gave_block": gave_block(env),
        "model_calls": model_calls(env),
        "seconds": round(seconds, 3),
    }
    if run is not None:
        out["run"] = run
    return out


def read_questions(path: str) -> list[str]:
    """Further questions, one a line. Blank lines and lines starting with ``#`` are skipped."""
    with open(path, encoding="utf-8") as handle:
        lines = [line.strip() for line in handle]
    return [line for line in lines if line and not line.startswith("#")]


def _run_outcome(base: str, token: str, env: Mapping[str, Any], space: str, question: str) -> str:
    status, got = _call(
        "POST", f"{base}/v1/studio/ml/forecasts", token, run_body(env, space, question)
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
    parser.add_argument(
        "--questions-file",
        default="",
        help="Further questions, one a line, asked in --space after the others",
    )
    parser.add_argument(
        "--save",
        default="",
        help="Write every ask (question, text, rows, model calls, seconds) to this JSON file",
    )
    args = parser.parse_args(argv)
    if args.asks_file:
        with open(args.asks_file, encoding="utf-8") as handle:
            asks = [
                (str(a["question"]), str(a.get("space_id") or args.space)) for a in json.load(handle)
            ]
    else:
        asks = [(q, args.space) for q in DEFAULT_ASKS]
    if args.questions_file:
        asks += [(q, args.space) for q in read_questions(args.questions_file)]
    if any(not space for _q, space in asks):
        parser.error("every ask needs a Space: pass --space or space_id in the asks file")
    base = args.base_url.rstrip("/")
    token = os.environ.get(args.token_env, "")
    total = blocks = calls = uncounted = 0
    outcomes: dict[str, int] = {}
    kept: list[dict[str, Any]] = []
    for question, space in asks:
        got = 0
        for _ in range(args.times):
            started = time.monotonic()
            status, env = _call(
                "POST", f"{base}/v1/chat/ask", token, {"question": question, "space_id": space}
            )
            seconds = time.monotonic() - started
            total += 1
            if not isinstance(env, dict):
                env = {}
            counted = model_calls(env)
            if counted is None:
                uncounted += 1
            else:
                calls += counted
            outcome: str | None = None
            if status == 200 and gave_block(env):
                got += 1
                if args.run:
                    outcome = _run_outcome(base, token, env, space, question)
                    outcomes[outcome] = outcomes.get(outcome, 0) + 1
            elif status != 200:
                outcomes[f"ask_http_{status}"] = outcomes.get(f"ask_http_{status}", 0) + 1
            kept.append(record(question, env if status == 200 else {}, seconds, outcome))
        blocks += got
        print(f"{got}/{args.times} gave a block: {question}")
    print(f"total: {blocks}/{total} asks gave a Forecast block")
    said = f"model calls: {calls}"
    if uncounted:
        said += f" ({uncounted} asks did not say how many)"
    print(said)
    if outcomes:
        print("outcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(outcomes.items())))
    if args.save:
        doc = {
            "asks": kept,
            "total_asks": total,
            "blocks": blocks,
            "model_calls": calls,
            "asks_without_a_count": uncounted,
        }
        with open(args.save, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=False, indent=2, default=str)
            handle.write("\n")
        print(f"saved {len(kept)} asks to {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
