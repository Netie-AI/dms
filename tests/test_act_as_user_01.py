"""User-acting smoke: fake API only. Does not call a live NAS."""

from __future__ import annotations

import importlib.util
import io
import json
import threading
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "cli_shim_act_as_user", ROOT / "tools" / "cli_shim" / "act_as_user.py"
)
assert _SPEC is not None and _SPEC.loader is not None
act = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(act)

_SHIM = importlib.util.spec_from_file_location(
    "cli_shim_server_for_demo", ROOT / "tools" / "cli_shim" / "server.py"
)
assert _SHIM is not None and _SHIM.loader is not None
shim = importlib.util.module_from_spec(_SHIM)
_SHIM.loader.exec_module(shim)


def _run(argv: list[str]) -> str:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = act.main(argv)
    assert code == 0
    return buf.getvalue()


def test_self_check_upload_ask_follow_up_visual() -> None:
    report = json.loads(_run(["--self-check"]))
    api = report["api"]
    assert api["ok"] is True
    assert api["space_id"] == "space-ops"
    names = [step["step"] for step in api["steps"]]
    assert names[:3] == ["health", "spaces", "upload"]
    assert "ask" in names
    assert "follow_up_1" in names
    assert names[-1] == "visual"
    visual = api["steps"][-1]
    assert visual["chart"] is True
    ask = next(step for step in api["steps"] if step["step"] == "ask")
    assert "warehouse" in ask["question"].lower()
    assert "stock" in ask["question"].lower()
    assert "bronze" not in ask["question"].lower()
    assert api["table"] == "stock"
    follow = next(step for step in api["steps"] if step["step"] == "follow_up_1")
    assert "1997" not in follow["question"]
    assert "warehouse" in follow["question"].lower() or "stock" in follow["question"].lower()
    assert "warehouse" in visual["question"].lower()
    assert "bronze" not in visual["question"].lower()
    assert api["issues"] == []


def test_pick_space_skips_finance_for_warehouse_ops() -> None:
    spaces = [
        {"id": "space-finance", "name": "Finance"},
        {"id": "space-ops", "name": "Warehouse Ops"},
        {"id": "space-nw", "name": "Northwind"},
    ]
    assert act._pick_space(spaces) == "space-ops"
    assert act._pick_space(spaces, space_name="Northwind") == "space-nw"
    assert act._pick_space(spaces, space_id="space-finance") == "space-finance"


def test_self_check_records_issues_on_failed_api() -> None:
    report = act.act_as_user("http://127.0.0.1:1", timeout=0.5)
    assert report["ok"] is False
    assert report["issues"]


def test_northwind_questions_are_the_built_in_set() -> None:
    assert act.DEMO_QUESTIONS[0].lower().startswith("who are the top 5")
    assert "1997" in act.DEMO_QUESTIONS[1]
    assert "discontinued" in act.DEMO_QUESTIONS[2].lower()
    assert "Chart" in act.VISUAL_QUESTION
    ops_q, ops_v = act._ask_pack("Warehouse Ops", "bronze.stock")
    assert all("bronze" not in q.lower() for q in ops_q)
    assert all("stock" in q.lower() for q in ops_q)
    assert "warehouse" in ops_v.lower()
    assert "bronze" not in ops_v.lower()
    nw_q, nw_v = act._ask_pack("Northwind", "stock")
    assert nw_q == act.DEMO_QUESTIONS
    assert nw_v == act.VISUAL_QUESTION
    assert act._public_table("bronze.stock") == "stock"
    assert act._public_table("stock") == "stock"


def test_ingest_timeout_retries_with_busy_message(monkeypatch) -> None:
    hits = {"n": 0}
    lines: list[str] = []

    def _fake(
        method: str,
        url: str,
        *,
        body: bytes | None = None,
        headers: dict | None = None,
        timeout: float = 180.0,
    ) -> tuple[int, dict]:
        if url.endswith("/health"):
            return 200, {"ok": True}
        if "/v1/spaces" in url:
            return 200, {"spaces": [{"id": "space-demo"}]}
        if "ingest-batch" in url:
            hits["n"] += 1
            if hits["n"] == 1:
                return 409, {"status": "busy, retrying", "code": "ingest_wait_timeout"}
            return 200, {"ingested": 1}
        if "/v1/chat/ask" in url:
            return 200, {
                "text": "Recorded answer.",
                "badge": "AI_SQL_RAN",
                "abstained": False,
                "session_id": "ses",
                "rows": [{"n": 1}],
                "chart": {"kind": "bar"},
            }
        return 404, {}

    monkeypatch.setattr(act, "_request", _fake)
    monkeypatch.setattr(act.time, "sleep", lambda _s: None)

    def _print(*args: object, **_kwargs: object) -> None:
        lines.append(" ".join(map(str, args)))

    monkeypatch.setattr("builtins.print", _print)
    report = act.act_as_user("http://127.0.0.1:9", timeout=1.0)
    assert hits["n"] == 2
    assert any("busy, retrying" in line for line in lines)
    upload = next(step for step in report["steps"] if step["step"] == "upload")
    assert upload["status"] == 200
    assert upload["retries"] == 1


def test_demo_questions_through_shim_are_full_and_timed(tmp_path: Path) -> None:
    path = tmp_path / "fake_cli"
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "q = sys.argv[-1]\n"
        "print(json.dumps({'content': 'Answer for: ' + q[-40:] + '.'}))\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    config = shim.ShimConfig(
        timeout_s=2.0,
        concurrency=1,
        queue_size=0,
        claude_bin=str(path),
        cursor_bin=str(path),
    )
    httpd = shim.serve(config, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        out = act.ask_shim(base, timeout=3.0)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert out["ok"] is True
    assert len(out["questions"]) == 3
    for row in out["questions"]:
        assert row["status"] == 200
        assert row["chars"] > 0
        assert row["cut_off"] is False
        assert row["latency_ms"] >= 0
