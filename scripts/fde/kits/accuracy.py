"""K5 accuracy: ask a running DMS the engagement's held-out pack and count WRONG.

    DMS_FDE_KIT=1 python scripts/fde/kit.py accuracy --engagement acme/ [--split heldout]

Every question goes to ``POST {DMS}/v1/chat/ask``, the customer's ask path,
and the envelope is graded by ``eval_pack.grade_envelope`` (FDE-EVAL-PACK-01's
grader, #612), the one the armed FDE runner uses too:

* an envelope that fails ``assert_envelope_valid`` (E1-E14) is WRONG, so a figure
  the rendered text invents is caught, not only a wrong row;
* a demo fallback is WRONG, and a confident answer to a question the pack marks
  ``clarify`` or ``refuse`` is WRONG;
* a confident answer is graded tie-aware against gold (``LIMIT n`` ties, ``alt``
  readings as ``correct_alt``), cells to the cent. Anything else served is WRONG.

engagement.yaml::

    accuracy:
      questions: heldout/questions.yaml  # fde_scenarios format; keep it out of git
      answers: heldout/answers.json      # {question id: {"rows": [[...], ...]}}
      space_id: ""
      dms_url_env: DMS_API_BASE
      token_env: DMS_API_TOKEN
      max_wrong: 0
      splits:                            # optional; --split picks one and overrides
        dev: {questions: dev/questions.yaml, answers: dev/answers.json}

The report keeps the question id, verdict and reason only. Question text, SQL
and rows are not written. ``metrics.wrong`` is the integer
``upgrade --phase verify`` compares with the accepted report (K9.11, K9.12).
Cost is not measured here, so ``cost.source`` is ``unmeasured`` and the budget
kit does not project from it.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

_FDE = Path(__file__).resolve().parents[1]
if str(_FDE) not in sys.path:
    sys.path.insert(0, str(_FDE))

import report  # noqa: E402

KIT, STAGE = "accuracy", "K5"
SOURCE = "scripts/fde/kits/accuracy.py"
FLAG = "DMS_FDE_KIT"
ROOT = _FDE.parents[1]
UNMEASURED = "unmeasured"

CATALOGUE: tuple[tuple[str, str, str], ...] = (
    ("K5.01", "Held-out pack readable, every answerable question has gold", "high"),
    ("K5.02", "Every question got an answer envelope", "high"),
    ("K5.03", "Held-out WRONG at or under max_wrong", "critical"),
)
_SEVERITY = {cid: sev for cid, _t, sev in CATALOGUE}
_TITLE = {cid: title for cid, title, _s in CATALOGUE}
VERDICTS = ("CORRECT", "WRONG", "ABSTAIN", "RECONFIRM", "ERROR")
# (question, envelope, gold or None) -> (verdict, reason).
Grader = Callable[[dict[str, Any], dict[str, Any], dict[str, Any] | None], tuple[str, str]]

# (url, json body, headers, timeout) -> (status code, JSON body or {}). 0 means no answer.
Poster = Callable[[str, dict[str, Any], dict[str, str], float], tuple[int, dict[str, Any]]]


class ConfigError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _check(cid: str, status: str, evidence: dict[str, Any], fix: str = "") -> dict[str, Any]:
    return report.make_check(
        id=cid,
        title=_TITLE[cid],
        severity=_SEVERITY[cid],
        status=status,
        evidence=evidence,
        fix=fix,
        source=SOURCE,
    )


def _grader() -> Any:
    import eval_pack

    return eval_pack


def http_post(
    url: str, body: dict[str, Any], headers: dict[str, str], timeout: float
) -> tuple[int, dict[str, Any]]:
    import httpx

    try:
        resp = httpx.post(url, json=body, headers=headers, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": type(exc).__name__}
    if not resp.headers.get("content-type", "").startswith("application/json"):
        return resp.status_code, {}
    try:
        data = resp.json()
    except ValueError:
        return resp.status_code, {}
    return resp.status_code, data if isinstance(data, dict) else {}


def _engagement(ctx: Any) -> dict[str, Any]:
    data = getattr(ctx, "engagement", None)
    if isinstance(data, dict):
        return data
    from kits.engage import load

    _directory, loaded = load(Path(ctx.engagement_dir))
    return loaded


def _env_name(section: dict[str, Any], key: str, default: str) -> str:
    name = section.get(key)
    return name if isinstance(name, str) and name.isidentifier() else default


def section_for(data: dict[str, Any], split: str = "") -> dict[str, Any]:
    raw = data.get(KIT)
    base = dict(raw) if isinstance(raw, dict) else {}
    splits = base.pop("splits", None)
    if not split:
        return base
    chosen = splits.get(split) if isinstance(splits, dict) else None
    if not isinstance(chosen, dict):
        raise ConfigError("accuracy_split_unknown")
    return {**base, **chosen}


def _path(directory: Path, raw: Any) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(text)
    return path if path.is_absolute() else directory / path


def load_pack(
    directory: Path, section: dict[str, Any], refuse: frozenset[str]
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Questions, gold and problems. A problem is a reason code, never pack text."""
    import json

    import yaml

    q_path = _path(directory, section.get("questions"))
    a_path = _path(directory, section.get("answers"))
    if q_path is None or a_path is None:
        return [], {}, ["pack_unset"]
    problems: list[str] = []
    try:
        data = yaml.safe_load(q_path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError):
        return [], {}, ["questions_unreadable"]
    try:
        gold = json.loads(a_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], {}, ["answers_unreadable"]
    raw = data.get("questions") if isinstance(data, dict) else None
    questions = [dict(q) for q in raw or [] if isinstance(q, dict)]
    if not questions:
        problems.append("no_questions")
    if not isinstance(gold, dict):
        return questions, {}, [*problems, "answers_not_a_mapping"]
    seen: set[str] = set()
    for q in questions:
        q.setdefault("expect", "answer")
        qid = str(q.get("id") or "")
        if not qid or not str(q.get("question") or "").strip():
            problems.append("question_without_id_or_text")
        elif qid in seen:
            problems.append("duplicate_id")
        seen.add(qid)
        if q["expect"] in refuse:
            continue
        rows = (gold.get(qid) or {}).get("rows") if isinstance(gold.get(qid), dict) else None
        if not isinstance(rows, list):
            problems.append("answerable_without_gold")
    return questions, gold, sorted(set(problems))


def run(
    ctx: Any,
    *,
    post: Poster | None = None,
    split: str = "",
    grade: Grader | None = None,
) -> dict[str, Any]:
    """One accuracy report. Writes nothing; ``main`` writes the run folder."""
    data = _engagement(ctx)
    directory = Path(ctx.engagement_dir)
    doc = report.new_report(
        kit=KIT,
        stage=STAGE,
        engagement=str(data.get("name") or directory.name),
        tenant_id=str(data.get("tenant_id") or ""),
        flags={FLAG: "1" if os.environ.get(FLAG) == "1" else "off"},
    )
    doc["cost"] = {"ov_calls": 0, "usd": 0.0, "source": UNMEASURED}
    section = section_for(data, split or str(getattr(ctx, "split", "") or ""))
    grader = _grader()
    grade = grade or grader.grade_envelope
    questions, gold, problems = load_pack(directory, section, grader.REFUSE_EXPECT)
    if problems == ["pack_unset"]:
        report.add_check(
            doc,
            _check(
                "K5.01",
                "SKIPPED",
                {"reason": "accuracy.questions or accuracy.answers unset"},
                "Point accuracy.questions and accuracy.answers at the held-out pack. "
                "A skipped accuracy run is not PASS.",
            ),
        )
        return report.finish(doc)
    if problems:
        report.add_check(
            doc,
            _check(
                "K5.01",
                "FAIL",
                {"problems": problems, "questions": len(questions)},
                "Fix the pack. Every answerable question needs gold rows.",
            ),
        )
        return report.finish(doc)
    report.add_check(doc, _check("K5.01", "PASS", {"questions": len(questions)}))

    space_id = str(section.get("space_id") or "").strip()
    url_env = _env_name(section, "dms_url_env", "DMS_API_BASE")
    base = str(os.environ.get(url_env) or "").strip().rstrip("/")
    if not base or not space_id:
        reason = f"{url_env} unset" if not base else "accuracy.space_id unset"
        report.add_check(
            doc,
            _check("K5.02", "SKIPPED", {"reason": reason}, "Set it and rerun. Not PASS."),
        )
        return report.finish(doc)

    headers: dict[str, str] = {}
    token = os.environ.get(_env_name(section, "token_env", "DMS_API_TOKEN")) or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    timeout = section.get("timeout_s")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        timeout = 120.0
    tally = dict.fromkeys(VERDICTS, 0)
    correct_alt = 0
    cases: list[dict[str, Any]] = []
    send = post or http_post
    for q in questions:
        status, env = send(
            f"{base}/v1/chat/ask",
            {"question": q["question"], "space_id": space_id},
            headers,
            float(timeout),
        )
        if status == 0 or (status >= 400 and not env.get("badge")):
            verdict, why = "ERROR", f"http_{status}" if status else str(env.get("error") or "")
        else:
            verdict, why = grade(q, env, gold.get(str(q["id"])))
        correct_alt += verdict == "CORRECT" and why == "correct_alt"
        tally[verdict] += 1
        cases.append({"id": str(q["id"]), "verdict": verdict, "reason": str(why)[:120]})

    answered = tally["CORRECT"] + tally["WRONG"]
    doc["metrics"] = {
        "questions": len(questions),
        "answered": answered,
        "correct": tally["CORRECT"],
        "correct_alt": correct_alt,
        "wrong": tally["WRONG"],
        "abstain": tally["ABSTAIN"],
        "reconfirm": tally["RECONFIRM"],
        "error": tally["ERROR"],
        "cases": cases,
    }
    if tally["ERROR"]:
        report.add_check(
            doc,
            _check(
                "K5.02",
                "FAIL",
                {"error": tally["ERROR"], "questions": len(questions)},
                "Some questions got no envelope. Run inspect, fix DMS, then rerun.",
            ),
        )
    else:
        report.add_check(doc, _check("K5.02", "PASS", {"questions": len(questions)}))
    cap = section.get("max_wrong", 0)
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
        cap = 0
    evidence = {"wrong": tally["WRONG"], "max_wrong": cap, "answered": answered}
    if tally["WRONG"] > cap:
        report.add_check(
            doc,
            _check(
                "K5.03",
                "FAIL",
                evidence,
                "DMS stated a number that does not match gold. Read the WRONG cases "
                "in this report before anyone sees an answer.",
            ),
        )
    else:
        report.add_check(doc, _check("K5.03", "PASS", evidence))
    return report.finish(doc)


def _secrets(section: dict[str, Any]) -> list[str]:
    value = os.environ.get(_env_name(section, "token_env", "DMS_API_TOKEN")) or ""
    return [value] if value else []


class _Ctx:
    def __init__(self, engagement_dir: Path, engagement: dict[str, Any], split: str) -> None:
        self.engagement_dir = engagement_dir
        self.engagement = engagement
        self.split = split


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fde-accuracy", description="K5 held-out accuracy")
    ap.add_argument("--engagement", required=True)
    ap.add_argument("--split", default="")
    args = ap.parse_args(argv)
    if os.environ.get(FLAG) != "1":
        print("fde_kit_disabled", file=sys.stderr)
        return 2
    from kits.engage import EngageError, load

    try:
        directory, data = load(Path(args.engagement))
        section = section_for(data, args.split)
    except (EngageError, ConfigError) as exc:
        print(exc.code, file=sys.stderr)
        return 2
    doc = run(_Ctx(directory, data, args.split))
    from datetime import UTC, datetime

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = directory / "runs" / f"{stamp}-{KIT}"
    suffix = 2
    while run_dir.exists():
        run_dir = directory / "runs" / f"{stamp}-{KIT}-{suffix}"
        suffix += 1
    secrets = _secrets(section)
    report.write_report(run_dir, doc, secrets)
    report.scrub_tree(run_dir, secrets)
    print(f"[{doc['status']}] {run_dir}")
    return {"PASS": 0, "BLOCKED": 3}.get(str(doc["status"]), 1)


if __name__ == "__main__":
    raise SystemExit(main())
