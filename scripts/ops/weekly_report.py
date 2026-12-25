"""Ask the saved weekly questions and keep each answer as an Excel file.

    python scripts/ops/weekly_report.py questions.txt out/ --space SPACE_ID

One question per line; blank lines and lines starting with # are skipped. The
answers come from the running DMS, through the same gates as the chat. A question
DMS does not answer is listed as not answered: nothing is filled in. Run it from
cron or Task Scheduler for a report every Monday. Set DMS_URL (default
http://127.0.0.1:8000) and, when sign-in is on, DMS_TOKEN.
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

Post = Callable[[str, dict[str, Any]], bytes]


def http_post(path: str, body: dict[str, Any]) -> bytes:
    base = os.environ.get("DMS_URL", "http://127.0.0.1:8000").rstrip("/")
    headers = {"Content-Type": "application/json"}
    if token := os.environ.get("DMS_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(base + path, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=180) as response:
        return bytes(response.read())


def run(questions: list[str], out: Path, space: str, post: Post, today: date) -> Path:
    folder = out / today.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"# Weekly report, {today.isoformat()}", ""]
    for number, question in enumerate(questions, 1):
        try:
            asked = {"question": question, "space_id": space, "session_id": f"weekly-{today}"}
            envelope = json.loads(post("/v1/chat/ask", asked))
            text = str(envelope.get("answer") or envelope.get("text") or "")
            if envelope.get("abstained") or not envelope.get("rows"):
                lines += [f"## {number}. {question}", "", f"NOT ANSWERED. {text}", ""]
                continue
            name = f"{number:02d}.xlsx"
            (folder / name).write_bytes(post("/v1/chat/export.xlsx", {"envelope": envelope}))
            lines += [f"## {number}. {question}", "", text, "", f"Rows: {name}", ""]
        except (OSError, ValueError) as exc:
            lines += [f"## {number}. {question}", "", f"NOT ANSWERED. {type(exc).__name__}", ""]
    report = folder / "report.md"
    report.write_text("\n".join(lines), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("questions", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--space", required=True)
    args = parser.parse_args()
    wanted = [
        line.strip()
        for line in args.questions.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    print(run(wanted, args.out, args.space, http_post, date.today()))


if __name__ == "__main__":
    main()
