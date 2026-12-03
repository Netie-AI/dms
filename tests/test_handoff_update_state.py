"""Offline tests for scripts/handoff/update_state.py helpers. No GitHub, no network."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "handoff_update_state",
    Path(__file__).resolve().parents[1] / "scripts" / "handoff" / "update_state.py",
)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

SGT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 2, 14, 0, tzinfo=SGT)

LOG = "\n".join(
    [
        "- 2026-12-02 01:00 SGT | author=lead | near its weekly Grok Bot usage limit (100% used)",
        "- 2026-12-01 20:00 SGT | author=lead | dms#1 draft at abcd1234",
        "- 2026-12-02 09:00 SGT | author=claude | closeout: nothing open",
        "not a log line",
    ]
)


def test_parse_log_skips_bad_lines() -> None:
    assert len(mod.parse_log(LOG)) == 3


def test_usage_alert_is_not_work() -> None:
    entries = mod.parse_log(LOG)
    hrs = mod.silent_hours(entries, "lead", NOW)
    assert hrs is not None and round(hrs) == 18


def test_silent_hours_none_without_entries() -> None:
    assert mod.silent_hours([], "claude", NOW) is None


def test_closeout_detected_for_today_only() -> None:
    entries = mod.parse_log(LOG)
    assert mod.has_closeout(entries, "2026-12-02")
    assert not mod.has_closeout(entries, "2026-12-01")


def test_pr_ticket_link() -> None:
    assert mod.pr_links_ticket("Refs #12")
    assert mod.pr_links_ticket("Closes Netie-AI/dms#12")
    assert not mod.pr_links_ticket("no ticket here")
    assert not mod.pr_links_ticket("")


def test_lint_flags_ip_host_secret_dash_and_missing_goal() -> None:
    text = "host 10.1.2.3 and studio.example.com and gho_" + "a" * 24 + " and a \u2014 dash"
    found = mod.lint_text("STATE.md", text)
    joined = "\n".join(found)
    assert "IPv4" in joined and "hostname studio.example.com" in joined
    assert "key-shaped" in joined and "em or en dash" in joined and "missing the GOAL" in joined


def test_lint_allows_public_site_but_not_its_subdomain() -> None:
    clean = mod.lint_text("CONTRACT.md", "see https://github.com/Netie-AI/dms and netie.ai")
    assert clean == []
    assert mod.lint_text("CONTRACT.md", "studio.netie.ai")


def test_lint_passes_goal_block() -> None:
    assert mod.lint_text("STATE.md", mod.GOAL_MARK) == []


def test_handoff_folder_is_clean_outside_legacy() -> None:
    root = Path(__file__).resolve().parents[1] / "handoff"
    for path in root.glob("*.md"):
        if path.name in mod.LEGACY:
            continue
        assert mod.lint_text(path.name, path.read_text(encoding="utf-8")) == [], path.name


def test_state_restates_goal() -> None:
    root = Path(__file__).resolve().parents[1] / "handoff"
    assert mod.GOAL_MARK in (root / "STATE.md").read_text(encoding="utf-8")
