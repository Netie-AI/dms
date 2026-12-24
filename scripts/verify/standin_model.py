"""STAND-IN MODEL for install checks. Not an AI: fixed replies for the sample stock file.

It proves the install path (sign-in, vault, routing, SQL, envelope), never answer quality.

    python3 scripts/verify/standin_model.py 11500
"""

from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SQL = "SELECT warehouse, SUM(qty) AS total_qty FROM {t} GROUP BY warehouse ORDER BY warehouse"
FIGURES = [15, 200, 245]


def call(name: str, args: dict) -> dict:
    function = {"name": name, "arguments": json.dumps(args)}
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function", "function": function}],
    }


def reply(messages: list, tools: list[str]) -> dict:
    table = re.search(r"bronze\.netie_sample_stock\w*", json.dumps(messages))
    if tools == ["list_quantities"]:
        return call("list_quantities", {"quantities": FIGURES})
    if tools == ["return_answer"]:
        answer = "Stock quantity by warehouse: JHB {f1}, KL1 {f2}, SHA {f3}."
        args = {"direct_answer": answer, "figures": FIGURES, "caveats": "none"}
        return call("return_answer", {**args, "chart_hint": "none", "explanation": ""})
    if "run_sql" in tools and table and not any(m.get("role") == "tool" for m in messages):
        return call("run_sql", {"sql": SQL.format(t=table.group(0))})
    return {"role": "assistant", "content": "ok"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def send(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self.send({"data": [{"id": "stand-in"}]})

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        tools = [t["function"]["name"] for t in request.get("tools") or []]
        message = reply(request.get("messages", []), tools)
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        self.send(
            {"id": "x", "object": "chat.completion", "model": "stand-in",
             "choices": [choice], "usage": usage}
        )  # fmt: skip


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
