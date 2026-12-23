"""Ontology readiness and held-out test-suite gates.

Does not import ``dms_core.onto_readiness``. An optional JSON report from
that lane is accepted as an input. WRONG > 0 is a blocker. Steward
approvals are recorded, never created here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from dms_core.fde_kit.harness import Harness, prompt_for
from dms_core.fde_kit.stages import FdeKitInputError, read_json, resolve_path, stamp


def _load_optional(engagement: dict[str, Any], base: Path, *keys: str) -> dict[str, Any] | None:
    cursor: Any = engagement
    for key in keys:
        if not isinstance(cursor, dict):
            return None
        cursor = cursor.get(key)
    if not isinstance(cursor, str) or not cursor.strip():
        return None
    path = resolve_path(base, cursor.strip())
    if not path.is_file():
        raise FdeKitInputError("fde_kit_prior_missing")
    data = read_json(path)
    if not isinstance(data, dict):
        raise FdeKitInputError("fde_kit_input_invalid")
    return data


def _counts(results: dict[str, Any] | None) -> dict[str, int]:
    if not results:
        return {"pass": 0, "wrong": 0, "abstain": 0, "ask_back": 0, "n": 0}
    wrong = results.get("wrong", results.get("WRONG", 0))
    passed = results.get("pass", results.get("correct", 0))
    abstain = results.get("abstain", 0)
    ask_back = results.get("ask_back", results.get("askback", 0))
    try:
        wrong_n = int(wrong)
        pass_n = int(passed)
        abstain_n = int(abstain)
        ask_n = int(ask_back)
    except (TypeError, ValueError) as exc:
        raise FdeKitInputError("fde_kit_input_invalid") from exc
    n = int(results.get("n") or pass_n + wrong_n + abstain_n + ask_n)
    return {"pass": pass_n, "wrong": wrong_n, "abstain": abstain_n, "ask_back": ask_n, "n": n}


def _items(proposal: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    if not proposal:
        return []
    raw = proposal.get(key) or []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _approved_names(approvals: dict[str, Any] | None) -> set[str]:
    names: set[str] = set()
    if not approvals:
        return names
    rows = approvals.get("approvals") or []
    if not isinstance(rows, list):
        return names
    for row in rows:
        if not isinstance(row, dict):
            continue
        decision = str(row.get("decision") or "").strip().lower()
        if decision not in {"approve", "approved"}:
            continue
        item = str(row.get("item") or row.get("name") or "").strip()
        if item:
            names.add(item)
    return names


def _link_decided(approvals: dict[str, Any] | None, link_id: str) -> bool:
    if not approvals:
        return False
    rows = approvals.get("approvals") or []
    if not isinstance(rows, list):
        return False
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = str(row.get("item") or row.get("name") or "").strip()
        if item == link_id:
            return True
    return False


def run_readiness(
    engagement: dict[str, Any],
    inventory: dict[str, Any],
    harness: Harness,
    *,
    base: Path,
) -> dict[str, Any]:
    proposal = _load_optional(engagement, base, "readiness", "ontology_proposal")
    results = _load_optional(engagement, base, "readiness", "test_results")
    approvals = _load_optional(engagement, base, "readiness", "steward_approvals")
    onto_report = _load_optional(engagement, base, "readiness", "onto_readiness_report")

    inventoried = {
        str(entity.get("name") or "")
        for source in inventory.get("sources") or []
        if isinstance(source, dict)
        for entity in source.get("entities") or []
        if isinstance(entity, dict) and entity.get("name")
    }
    objects = _items(proposal, "objects")
    measures = _items(proposal, "measures")
    links = _items(proposal, "links")
    covered = {
        str(item.get("entity") or item.get("name") or "")
        for item in objects
        if item.get("entity") or item.get("name")
    }
    uncovered = sorted(name for name in inventoried if name and name not in covered)

    approved = _approved_names(approvals)
    unapproved = []
    for item in objects + measures:
        ident = str(item.get("name") or "")
        if ident and ident not in approved:
            unapproved.append(ident)

    unresolved: list[dict[str, Any]] = []
    for link in links:
        status = str(link.get("status") or "").strip().lower()
        ident = str(link.get("id") or link.get("name") or "")
        if not ident:
            left = str(link.get("from") or "")
            right = str(link.get("to") or "")
            ident = f"{left}->{right}"
        if status in {"unverified", "proposed", ""} and not _link_decided(approvals, ident):
            unresolved.append(
                {
                    "id": ident,
                    "from": link.get("from"),
                    "to": link.get("to"),
                    "reason": link.get("reason") or "",
                }
            )

    counts = _counts(results)
    blockers: list[str] = []
    if proposal is None:
        blockers.append("readiness:ontology_proposal_missing")
    if results is None:
        blockers.append("readiness:test_results_missing")
    if counts["wrong"] > 0:
        blockers.append("readiness:wrong")
    if uncovered:
        blockers.append("readiness:uncovered_entities")
    if unapproved:
        blockers.append("readiness:unapproved_items")
    if unresolved:
        blockers.append("readiness:unresolved_links")

    onto_status = None
    if onto_report is not None:
        onto_status = onto_report.get("status") or onto_report.get("verdict")

    prompt = prompt_for(
        "readiness_judgement",
        {
            "instruction": (
                "Judge whether this Space is ready for held-out asking. "
                "Use the counts and gaps. Do not invent extra entities."
            ),
            "uncovered_entities": uncovered,
            "unapproved_items": unapproved,
            "unresolved_links": unresolved,
            "test_counts": counts,
            "onto_readiness_status": onto_status,
        },
    )
    judged = harness.complete(prompt, task="readiness_judgement")
    summary = ""
    if isinstance(judged.data, dict):
        summary = str(judged.data.get("summary") or "")

    status = "BLOCKED" if blockers else "PASS"
    return stamp(
        {
            "stage": "readiness",
            "status": status,
            "blockers": blockers,
            "coverage": {
                "inventoried": sorted(inventoried),
                "covered": sorted(name for name in covered if name),
                "uncovered": uncovered,
            },
            "unapproved_items": unapproved,
            "unresolved_links": unresolved,
            "steward_approvals_recorded": sorted(approved),
            "test_suite": counts,
            "onto_readiness_status": onto_status,
            "ai": {
                "task": "readiness_judgement",
                "summary": summary,
                "provenance": judged.provenance.to_dict(),
            },
        }
    )
