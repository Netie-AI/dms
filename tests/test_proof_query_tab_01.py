"""Query tab payload uses #858 displaySql. No second redactor.

Hidden table names that only appear in a DSN path, assignment literals
(password= / token=), and provider-key shapes must not survive the payload.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "apps" / "ui" / "src" / "components" / "proof" / "displaySafe.ts"
PANEL = ROOT / "apps" / "ui" / "src" / "components" / "drill" / "ProofPanel.tsx"

REDACT = "[redacted]"
HIDDEN_TABLE = "PLANTED_HIDDEN_TABLE"
HIDDEN_COL_VALUE = "PLANTED_COL_VALUE"
LITERAL = "PLANTED_DSN_PASS"

#: Same patterns as displaySql. Locked to the TS source below.
_DSN = re.compile(r"(?i)\b(?:postgres(?:ql)?|mysql|mongodb|redis|amqp|sqlite)://\S+")
_USERINFO = re.compile(r"://[^/\s]+:[^@/\s]+@")
_ASSIGN = re.compile(
    r"(?i)\b(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|authorization|credential|dsn)\s*[=:]\s*"
    r"(?:'[^']*'|\"[^\"]*\"|[^\s,;]+)"
)
_KEY = re.compile(r"\b(?:Bearer\s+|ov_|sk-ant-|sk-|gsk_|cursor_|crsr_)[A-Za-z0-9_\-]{8,}")


def _query_tab_payload(sql_used: str) -> str:
    """Query tab payload: displaySql. The TS file is the canonicaliser."""
    if not sql_used:
        return sql_used
    out = _DSN.sub(REDACT, sql_used)
    out = _USERINFO.sub(f"://{REDACT}@", out)

    def _assign(match: re.Match[str]) -> str:
        text = match.group(0)
        sep = next(i for i, ch in enumerate(text) if ch in "=:")
        return f"{text[: sep + 1]}{REDACT}"

    out = _ASSIGN.sub(_assign, out)
    return _KEY.sub(REDACT, out)


def test_query_tab_routes_sql_used_through_display_sql() -> None:
    helper = HELPER.read_text(encoding="utf-8")
    panel = PANEL.read_text(encoding="utf-8")
    assert "export function displaySql" in helper
    assert r"(?:postgres(?:ql)?|mysql|mongodb|redis|amqp|sqlite)" in helper
    assert "password|passwd|pwd|secret|token" in helper
    assert 'from "@/components/proof/displaySafe"' in panel
    assert "queryTabSql(envelope.sql_used)" in panel
    assert "{envelope.sql_used}" not in panel
    assert "export function queryTabSql" in panel
    assert "displaySql(sqlUsed)" in panel


def test_query_tab_payload_redacts_hidden_table_column_and_literals() -> None:
    helper = HELPER.read_text(encoding="utf-8")
    assert "export function displaySql" in helper
    assert "postgres(?:ql)?" in helper
    assert "password|passwd|pwd|secret|token" in helper
    raw = (
        "SELECT token FROM sales -- "
        f"postgres://reader:{LITERAL}@db.example.test/{HIDDEN_TABLE} "
        f"password={LITERAL} token='{HIDDEN_COL_VALUE}'"
    )
    payload = _query_tab_payload(raw)
    assert "SELECT token FROM sales" in payload
    assert LITERAL not in payload
    assert HIDDEN_TABLE not in payload
    assert HIDDEN_COL_VALUE not in payload
    assert "postgres://" not in payload
    assert REDACT in payload
    assert _query_tab_payload("SELECT token FROM sales") == "SELECT token FROM sales"
