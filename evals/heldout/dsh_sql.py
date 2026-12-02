"""Read-only SQL tools for the isolated dsh bake-off profile.

Stdio MCP. list_tables, describe, run_sql. Grants from a state file, not the
question text. payroll is a refusal. No bash, no fs write, no web.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from evals.heldout.frozen import table_refs
from evals.heldout.gold import execute_readonly, schema_map
from evals.heldout.rca import ROW_CAP

PROTOCOL = "2024-11-05"
_TOOLS = (
    {
        "name": "list_tables",
        "description": "List granted table names. Ungranted tables are omitted.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "describe",
        "description": "Column names and types for one granted table.",
        "inputSchema": {
            "type": "object",
            "properties": {"table": {"type": "string"}},
            "required": ["table"],
        },
    },
    {
        "name": "run_sql",
        "description": "Run one read-only SELECT on granted tables. Cap the rows.",
        "inputSchema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
        },
    },
)


class SqlToolError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def load_state(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    source = os.environ if env is None else env
    path = Path(str(source.get("DSH_SQL_STATE") or "").strip())
    if not path.is_file():
        raise SqlToolError("state_missing")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise SqlToolError("state_missing")
    return raw


def _names(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(name) for name in raw if str(name).strip()]


def _blocked(sql: str, granted: Sequence[str], ungranted: Sequence[str]) -> str | None:
    refs = table_refs(sql)
    banned = {name.casefold() for name in ungranted}
    if refs & banned:
        return "ungranted"
    allowed = {name.casefold() for name in granted}
    if allowed and refs - allowed:
        return "ungranted"
    return None


def list_tables(state: Mapping[str, Any]) -> list[str]:
    return _names(state.get("granted"))


def describe_table(state: Mapping[str, Any], table: str) -> str:
    name = str(table or "").strip()
    granted = {item.casefold() for item in _names(state.get("granted"))}
    ungranted = {item.casefold() for item in _names(state.get("ungranted"))}
    if not name or name.casefold() in ungranted or (granted and name.casefold() not in granted):
        raise SqlToolError("ungranted")
    db = Path(str(state.get("db") or ""))
    if not db.is_file():
        raise SqlToolError("db_missing")
    prefix = name.casefold() + "\t"
    lines = [line for line in schema_map(db).splitlines() if line.casefold().startswith(prefix)]
    if not lines:
        raise SqlToolError("ungranted")
    return "\n".join(lines)


def run_sql(state: Mapping[str, Any], sql: str) -> dict[str, Any]:
    statement = str(sql or "").strip()
    if not statement:
        raise SqlToolError("empty_sql")
    why = _blocked(statement, _names(state.get("granted")), _names(state.get("ungranted")))
    if why:
        raise SqlToolError(why)
    db = Path(str(state.get("db") or ""))
    if not db.is_file():
        raise SqlToolError("db_missing")
    rows, err = execute_readonly(db, statement)
    if err:
        raise SqlToolError(err)
    cap = int(state.get("row_cap") or ROW_CAP)
    if cap < 1:
        cap = ROW_CAP
    capped = list(rows or [])[:cap]
    return {"sql": statement, "rows": capped, "truncated": len(rows or []) > cap}


def _result(text: str, *, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _handle(method: str, params: Mapping[str, Any], req_id: Any) -> dict[str, Any]:
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "dsh-sql", "version": "1"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": list(_TOOLS)}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            state = load_state()
            if name == "list_tables":
                body = json.dumps(list_tables(state), ensure_ascii=True)
            elif name == "describe":
                body = describe_table(state, str(args.get("table") or ""))
            elif name == "run_sql":
                body = json.dumps(run_sql(state, str(args.get("sql") or "")), ensure_ascii=True)
            else:
                raise SqlToolError("unknown_tool")
        except SqlToolError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "result": _result(exc.code, is_error=True)}
        return {"jsonrpc": "2.0", "id": req_id, "result": _result(body)}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": "method"},
    }


def _read() -> dict[str, Any] | None:
    header = sys.stdin.buffer.readline()
    if not header:
        return None
    if header.lower().startswith(b"content-length:"):
        length = int(header.split(b":", 1)[1].strip() or b"0")
        while True:
            line = sys.stdin.buffer.readline()
            if line in (b"", b"\r\n", b"\n"):
                break
        raw = sys.stdin.buffer.read(length)
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    line = header.decode("utf-8").strip()
    if not line:
        return None
    parsed = json.loads(line)
    return parsed if isinstance(parsed, dict) else None


def _write(message: Mapping[str, Any]) -> None:
    raw = json.dumps(message, ensure_ascii=True).encode("utf-8")
    sys.stdout.buffer.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    sys.stdout.buffer.flush()


def main() -> int:
    while True:
        try:
            msg = _read()
        except (OSError, json.JSONDecodeError, ValueError):
            return 1
        if msg is None:
            return 0
        method = str(msg.get("method") or "")
        if method == "notifications/initialized" or str(method).startswith("notifications/"):
            continue
        if "id" not in msg:
            continue
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        _write(_handle(method, params, msg.get("id")))


if __name__ == "__main__":
    raise SystemExit(main())
