"""Go-live readiness report: Markdown plus JSON. Advisory until a human signs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dms_core.fde_kit.harness import Harness, prompt_for
from dms_core.fde_kit.stages import (
    REPORT_MD,
    calendar_from_engagement,
    dump_json,
    evidence_hash,
    read_json,
    resolve_path,
    stamp,
)


def _optional_file(engagement: dict[str, Any], base: Path, *keys: str) -> dict[str, Any] | None:
    cursor: Any = engagement
    for key in keys:
        if not isinstance(cursor, dict):
            return None
        cursor = cursor.get(key)
    if not isinstance(cursor, str) or not cursor.strip():
        return None
    path = resolve_path(base, cursor.strip())
    if not path.is_file():
        return None
    data = read_json(path)
    return data if isinstance(data, dict) else None


def _stage_status(artifact: dict[str, Any] | None) -> str:
    if not artifact:
        return "MISSING"
    return str(artifact.get("status") or "MISSING")


def _blockers(*artifacts: dict[str, Any] | None) -> list[str]:
    out: list[str] = []
    for item in artifacts:
        if not item:
            continue
        rows = item.get("blockers") or []
        if isinstance(rows, list):
            out.extend(str(row) for row in rows)
    return out


def render_md(report: dict[str, Any]) -> str:
    rec = report.get("recommendation") if isinstance(report.get("recommendation"), dict) else {}
    verdict = str((rec or {}).get("verdict") or "no-go")
    lines = [
        "# Go-live readiness report",
        "",
        f"Engagement: {report.get('customer', '')}",
        f"Advisory verdict: {verdict}",
        "A named human signs. This recommendation is advisory.",
        "",
        "## Stages",
        "",
        "| stage | status | evidence_sha256 |",
        "|---|---|---|",
    ]
    for name, row in (report.get("stages") or {}).items():
        if not isinstance(row, dict):
            continue
        lines.append(f"| {name} | {row.get('status', '')} | {row.get('evidence_sha256', '')} |")
    lines.extend(["", "## Blockers", ""])
    blockers = report.get("blockers") or []
    if not blockers:
        lines.append("None.")
    else:
        for item in blockers:
            lines.append(f"- {item}")
    lines.extend(["", "## Calendar", ""])
    for span in report.get("calendar") or []:
        if not isinstance(span, dict):
            continue
        days = span.get("days") or []
        day_s = ", ".join(str(day) for day in days)
        lines.append(f"- Days {day_s}: {span.get('stage')} - {span.get('title')}")
    lines.extend(["", "## AI judgements", ""])
    for item in report.get("ai_judgements") or []:
        if not isinstance(item, dict):
            continue
        prov = item.get("provenance") or {}
        lines.append(
            f"- {item.get('task')}: hop={prov.get('hop')} "
            f"provider={prov.get('provider')} fallback={prov.get('fallback_used')}"
        )
    sign = (rec or {}).get("human_signoff") or {}
    lines.extend(
        [
            "",
            "## Human sign-off",
            "",
            f"Name: {sign.get('name') or '(unsigned)'}",
            f"Role: {sign.get('role') or ''}",
            f"Signed at: {sign.get('signed_at') or ''}",
            "",
            "## Reasons",
            "",
        ]
    )
    for reason in (rec or {}).get("reasons") or []:
        lines.append(f"- {reason}")
    if not (rec or {}).get("reasons"):
        lines.append("None recorded.")
    lines.append("")
    return "\n".join(lines)


def run_report(
    engagement: dict[str, Any],
    artifacts: dict[str, dict[str, Any]],
    harness: Harness,
    *,
    base: Path,
    secrets: list[str],
    out_dir: Path,
) -> dict[str, Any]:
    inventory = artifacts.get("inventory")
    profile = artifacts.get("profile")
    readiness = artifacts.get("readiness")
    drill = artifacts.get("drill")
    insights = _optional_file(engagement, base, "insights", "checks")
    uat = _optional_file(engagement, base, "uat", "notes")

    blockers = _blockers(inventory, profile, readiness, drill)
    if insights is None:
        blockers.append("report:insights_missing")
    if uat is None:
        blockers.append("report:uat_missing")

    stages = {
        name: {
            "status": _stage_status(artifacts.get(name)),
            "evidence_sha256": (artifacts.get(name) or {}).get("evidence_sha256", ""),
        }
        for name in ("inventory", "profile", "readiness", "drill")
    }
    calendar = [
        {"days": list(span.days), "stage": span.stage, "title": span.title}
        for span in calendar_from_engagement(engagement)
    ]
    approvals = []
    if readiness:
        approvals = list(readiness.get("steward_approvals_recorded") or [])

    ai_payload = {
        "instruction": (
            "Recommend go or no-go for customer go-live. Advisory only. "
            "A named human signs. Prefer no-go when any blocker is present."
        ),
        "blockers": blockers,
        "stages": stages,
        "test_suite": (readiness or {}).get("test_suite"),
        "drill": (drill or {}).get("status"),
        "insights_present": insights is not None,
        "uat_present": uat is not None,
    }
    judged = harness.complete(prompt_for("go_no_go", ai_payload), task="go_no_go")
    reasons: list[str] = []
    ai_verdict = "no-go"
    if isinstance(judged.data, dict):
        ai_verdict = str(judged.data.get("verdict") or "no-go").strip().lower()
        raw_reasons = judged.data.get("reasons") or []
        if isinstance(raw_reasons, list):
            reasons = [str(item) for item in raw_reasons]
    verdict = "no-go" if blockers else ("go" if ai_verdict == "go" else "no-go")
    if blockers and "deterministic_blockers" not in "".join(reasons):
        reasons = [f"blocked:{item}" for item in blockers] + reasons

    body: dict[str, Any] = {
        "stage": "report",
        "status": "PASS" if verdict == "go" and not blockers else "BLOCKED",
        "customer": str(engagement.get("name") or ""),
        "tenant_id": str(engagement.get("tenant_id") or ""),
        "steward": str(engagement.get("steward") or ""),
        "blockers": blockers,
        "stages": stages,
        "calendar": calendar,
        "steward_signoffs": approvals,
        "insights": {
            "present": insights is not None,
            "status": None if insights is None else insights.get("status"),
        },
        "uat": {
            "present": uat is not None,
            "open_items": None if uat is None else uat.get("open_items"),
        },
        "ai_judgements": [
            {
                "task": (artifacts.get(name) or {}).get("ai", {}).get("task"),
                "provenance": (artifacts.get(name) or {}).get("ai", {}).get("provenance"),
            }
            for name in ("profile", "readiness")
            if (artifacts.get(name) or {}).get("ai")
        ]
        + [{"task": "go_no_go", "provenance": judged.provenance.to_dict()}],
        "recommendation": {
            "verdict": verdict,
            "advisory": True,
            "reasons": reasons,
            "human_signoff": {
                "name": None,
                "role": "customer_steward_or_sponsor",
                "signed_at": None,
            },
        },
        "flag": "DMS_FDE_DEPLOY_KIT",
    }
    stamped = stamp(body)
    stages["report"] = {
        "status": stamped["status"],
        "evidence_sha256": stamped["evidence_sha256"],
    }
    stamped["stages"] = stages
    stamped["evidence_sha256"] = evidence_hash(
        {key: value for key, value in stamped.items() if key != "evidence_sha256"}
    )
    dump_json(out_dir / "report.json", stamped, secrets)
    markdown = render_md(stamped)
    (out_dir / REPORT_MD).write_text(markdown, encoding="utf-8")
    return stamped
