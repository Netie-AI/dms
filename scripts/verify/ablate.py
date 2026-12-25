"""MEASURE-ABLATION-01: armed grade52 per flag, one flag at a time, with a lift table.

Each arm runs ``grade52.py --armed`` in a child process whose env has every
DMS_* flag unset, then the one flag under test set to the digit 1. A flag is a
DMS_* name whose value is exactly ``0`` or ``1``. Other DMS_* names (paths,
URLs, token files, timeouts in seconds) are configuration: they are kept and
recorded by name in the artifact, never by value.

Arms:
  ``off``            no flag.
  ``DMS_NAME``       that flag alone.
  ``ai-first``       ``grade52 --armed --ai-first``: grade52's own AI-first
                     profile, which presses Yes on every offer. It sets
                     ``AI_FIRST_FLAGS`` (DMS_RECONFIRM_RUN_HELD among them), so
                     it is a profile row, not a single-flag row, and is labelled so.
  ``DMS_A+DMS_B``    a profile: every named flag set to 1 together. The live
                     launcher is ``DMS_AI_FIRST+DMS_ASK_ENGINE_LAKE+DMS_QUALIFIER_AI``.
  ``DMS_NAME=0``     that flag set to the digit 0, alone or inside a profile
                     (``DMS_AI_FIRST+DMS_RULES_LEGACY=0``). A flag that is on
                     unless it is 0 (``DMS_RULES_LEGACY``) can only be measured
                     off this way: the scrub unsets it, which leaves it on.
                     ``=0`` is the only value accepted; ``=1`` is the bare name.

Eval exclusion (MEASURE-ARMED-01, dms#716): a scored run must not see its own
questions as saved examples. ``DMS_EVAL_QUESTION_HASHES_FILE`` must name a
readable file of sha256 lines, the checkout must read it
(``dms_executor.feedback_learn.question_hash`` exists), and every pack question
must be in it. Anything else refuses before the first ask. ``--dry-run-no-exclusion``
runs anyway and marks every row ``unquotable``.

Packs: ``c52`` (grade52's curated 52), ``fde`` (the in-repo FDE scenario
companies under ``tests/fde_scenarios``, run by ``foreign_armed.py --pack fde``,
which writes grade52's artifact shapes), or an external dir holding
``questions.yaml`` (``grade52 --pack``). ``ai-first`` is a grade52 profile and
is refused for ``fde``.

Repeats: ``--runs N`` runs each arm N times (``DIR/<pack>/<arm>/rK``) and the
table adds a noise band (min-max of correct over the repeats).

Spend: before each arm the OpenVault usage ledger (``GET /api/usage``) is read
for events since this run started. When the next arm's estimate would cross
``--budget-usd`` the run stops and says so. It never raises a cap. Events
with no USD field are priced at ``--usd-per-call`` and marked ``estimated``.

    python scripts/verify/ablate.py --flags off,DMS_QUALIFIER_AI,ai-first \
        --packs c52 --budget-usd 25 --out DIR [--checkout CLEAN_MAIN_CHECKOUT]

Writes ``DIR/ablation.json`` and ``DIR/ablation.md``. Each arm keeps its
grade52 artifacts in ``DIR/<pack>/<arm>/grade52``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
FLAG_VALUE = re.compile(r"^[01]$")
ARM_OFF = "off"
ARM_AI_FIRST = "ai-first"
EXCLUSION_ENV = "DMS_EVAL_QUESTION_HASHES_FILE"
_FLAG_NAME = re.compile(r"DMS_[A-Z0-9_]+")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
DEFAULT_USD_PER_CALL = 0.02
DEFAULT_USD_PER_ASK = 0.065  # hp3 ledger, issue dms#638
PACK_C52 = "c52"
PACK_FDE = "fde"
FDE_DIR = Path("tests") / "fde_scenarios"
_TIMEOUT_HINTS = ("deadline", "timeout", "timed_out")

Runner = Callable[[Sequence[str], Mapping[str, str], Path], int]
Usage = Callable[[float], dict[str, Any]]


def arm_env(base: Mapping[str, str], arm: str) -> dict[str, str]:
    """Every DMS_* flag unset, then each of ``arm``'s flags set (1, or 0 when
    written ``NAME=0``). Config is kept."""
    env = {
        name: value
        for name, value in base.items()
        if not (name.upper().startswith("DMS_") and FLAG_VALUE.match(value.strip()))
    }
    for name, value in arm_settings(arm):
        env[name] = value
    return env


def arm_settings(arm: str) -> list[tuple[str, str]]:
    """(name, value) per flag an arm sets: ``DMS_NAME`` is 1, ``DMS_NAME=0`` is 0.
    ``off`` and ``ai-first`` set none here."""
    if arm in (ARM_OFF, ARM_AI_FIRST):
        return []
    out: list[tuple[str, str]] = []
    for token in arm.split("+"):
        name, sep, value = token.partition("=")
        if not _FLAG_NAME.fullmatch(name) or (sep and value != "0"):
            raise SystemExit(f"ablate: not a flag name or NAME=0: {token}")
        out.append((name, "0" if sep else "1"))
    names = [name for name, _ in out]
    if len(set(names)) != len(names):
        raise SystemExit(f"ablate: a flag is named twice: {arm}")
    return out


def arm_flags(arm: str) -> list[str]:
    """The flag names an arm sets, whatever their value."""
    return [name for name, _ in arm_settings(arm)]


def arm_kind(arm: str) -> str:
    return "profile" if arm == ARM_AI_FIRST or "+" in arm else "flag"


_COVERAGE = """
import json, sys
from pathlib import Path
sys.path[:0] = [str(Path.cwd() / p) for p in
                ("packages/executor", "packages/core", "packages/cortex_client")]
try:
    from dms_executor.feedback_learn import question_hash
except ImportError as exc:
    print(json.dumps({"reads_exclusion": False, "error": str(exc)})); raise SystemExit(0)
questions = json.loads(sys.argv[1])
print(json.dumps({"reads_exclusion": True,
                  "hashes": {qid: question_hash(text) for qid, text in questions.items()}}))
"""


def exclusion_check(
    env: Mapping[str, str],
    questions: Mapping[str, str],
    *,
    checkout: Path,
    python: str,
    hasher: Callable[[Mapping[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fail closed unless the eval exclusion is set, read by the product and complete."""
    raw = (env.get(EXCLUSION_ENV) or "").strip()
    if not raw:
        raise SystemExit(f"ablate: REFUSED {EXCLUSION_ENV} is not set (dms#716)")
    path = Path(raw)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"ablate: REFUSED {EXCLUSION_ENV} unreadable: {exc}") from exc
    lines = [line.strip().lower() for line in text.splitlines() if line.strip()]
    if not lines or not all(_HEX64.match(line) for line in lines):
        raise SystemExit(f"ablate: REFUSED {EXCLUSION_ENV} is empty or not sha256 lines")
    got = (hasher or _checkout_hasher(checkout, python))(questions)
    if not got.get("reads_exclusion"):
        raise SystemExit(
            "ablate: REFUSED the checkout does not read the eval exclusion "
            f"(dms#716 not in it): {got.get('error')}"
        )
    have = set(lines)
    missing = sorted(qid for qid, h in (got.get("hashes") or {}).items() if h not in have)
    if missing:
        raise SystemExit(
            f"ablate: REFUSED {len(missing)} pack questions are not in {EXCLUSION_ENV}: "
            + ", ".join(missing[:8])
        )
    import hashlib

    return {
        "file_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "n_hashes": len(have),
        "covered": len(questions),
    }


def _checkout_hasher(checkout: Path, python: str) -> Callable[[Mapping[str, str]], dict[str, Any]]:
    def run(questions: Mapping[str, str]) -> dict[str, Any]:
        proc = subprocess.run(  # noqa: S603 - argv built here, no shell
            [python, "-c", _COVERAGE, json.dumps(dict(questions))],
            cwd=str(checkout),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        try:
            return json.loads(proc.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            return {"reads_exclusion": False, "error": (proc.stderr or "no output")[-300:]}

    return run


def pack_questions(checkout: Path, pack: str, companies: Sequence[str] = ()) -> dict[str, str]:
    """id -> question text for c52, fde (every company, or only ``companies``), or an
    external questions.yaml dir."""
    import yaml

    if pack == PACK_FDE:
        out: dict[str, str] = {}
        files = sorted((checkout / FDE_DIR).glob("*/questions.yaml"))
        if not files:
            raise SystemExit(f"ablate: no FDE packs under {checkout / FDE_DIR}")
        if companies:
            have = {file.parent.name for file in files}
            unknown = sorted(set(companies) - have)
            if unknown:
                raise SystemExit(f"ablate: unknown FDE company {unknown}; have {sorted(have)}")
            files = [file for file in files if file.parent.name in companies]
        for file in files:
            for qid, text in _questions(yaml.safe_load(file.read_text(encoding="utf-8"))).items():
                if qid in out:
                    raise SystemExit(f"ablate: FDE question id repeats: {qid}")
                out[qid] = text
        return out
    path = (
        checkout / "tests" / "fixtures" / "curated_ceo" / "questions.yaml"
        if pack == PACK_C52
        else Path(pack) / "questions.yaml"
    )
    return _questions(yaml.safe_load(path.read_text(encoding="utf-8")))


def _questions(data: Any) -> dict[str, str]:
    return {
        str(q["id"]): str(q["question"])
        for q in (data or {}).get("questions") or []
        if isinstance(q, Mapping) and q.get("id") and q.get("question")
    }


def config_names(env: Mapping[str, str]) -> list[str]:
    """DMS_* names kept as configuration. Names only, never values."""
    return sorted(n for n in env if n.upper().startswith("DMS_") and not FLAG_VALUE.match(env[n]))


def grade_argv(
    python: str, checkout: Path, arm: str, pack: str, companies: Sequence[str] = ()
) -> list[str]:
    # The armed scrub pops DMS_AI_FIRST; an arm that sets it to 1 keeps it on.
    keep = ["--keep-ai-first"] if "DMS_AI_FIRST" in arm.split("+") else []
    if pack == PACK_FDE:
        if arm == ARM_AI_FIRST:
            raise SystemExit("ablate: ai-first is a grade52 profile; it does not run on fde")
        argv = [python, str(checkout / "scripts" / "verify" / "foreign_armed.py"), "--pack", "fde"]
        if companies:
            argv += ["--companies", ",".join(companies)]
        return argv + keep
    argv = [python, str(checkout / "scripts" / "verify" / "grade52.py"), "--armed"]
    argv += ["--layout", "copy-only"]
    if arm == ARM_AI_FIRST:
        argv.append("--ai-first")
    argv += keep
    if pack != PACK_C52:
        argv += ["--pack", pack]
    return argv


def _subprocess_runner(argv: Sequence[str], env: Mapping[str, str], cwd: Path) -> int:
    log = Path(env["TMPDIR"]) / "grade52.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w", encoding="utf-8") as fh:
        proc = subprocess.run(  # noqa: S603 - argv built here, no shell
            list(argv),
            env=dict(env),
            cwd=str(cwd),
            stdout=fh,
            stderr=subprocess.STDOUT,
            check=False,
        )
    return proc.returncode


def ledger_usage(openvault_url: str, usd_per_call: float) -> Usage:
    def read(since: float) -> dict[str, Any]:
        import httpx

        try:
            res = httpx.get(
                openvault_url.rstrip("/") + "/api/usage",
                params={"since": since, "limit": 1000},
                timeout=5.0,
            )
            res.raise_for_status()
            events = res.json().get("events")
        except Exception as exc:  # noqa: BLE001 - the class name is the record
            return {"read": "failed", "reason": type(exc).__name__, "usd": None}
        return price_events(events if isinstance(events, list) else [], since, usd_per_call)

    return read


def price_events(events: Sequence[Any], since: float, usd_per_call: float) -> dict[str, Any]:
    """USD for ledger events since ``since``. A missing USD field is priced and marked."""
    usd = 0.0
    calls = priced = 0
    tokens = 0
    for event in events:
        if not isinstance(event, Mapping):
            continue
        created = event.get("created_at")
        if isinstance(created, (int, float)) and created < since:
            continue
        calls += 1
        tokens += int(event.get("total_tokens") or 0)
        # est_cost_usd is OpenVault's priced-policy figure (VM, 2026-12-02 on).
        for key in ("cost_usd", "est_cost_usd", "usd", "usage_usd"):
            value = event.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                usd += float(value)
                break
        else:
            if int(event.get("status") or 0) == 200:
                usd += usd_per_call
                priced += 1
    return {
        "read": "ok",
        "calls": calls,
        "tokens": tokens,
        "usd": round(usd, 4),
        "estimated_calls": priced,
    }


AI_LANE_REFUSAL = "ai_lane_not_reached"
FAILED_CAPTURE = "grade52.armed.failed.jsonl"
REGRADED = "grade52.regraded.json"
# Runs in the checkout under test, so the grade is that commit's own grader.
_REGRADE = """
import json, subprocess, sys
sys.path.insert(0, "scripts/verify")
import grade52
cap, dest = sys.argv[1], sys.argv[2]
lines = open(cap, encoding="utf-8").read().splitlines()
head, recs = json.loads(lines[0]), [json.loads(x) for x in lines[1:]]
rep = grade52.grade_envelopes(recs, mode=grade52.MODE_ARMED)
keys = ("n", "graded", "correct", "wrong", "reconfirm", "clarify", "abstain",
        "refusal_ok", "refusal_wrong", "gold_broken", "empty_gold")
sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
slim = [{k: c.get(k) for k in ("id", "bucket", "reason", "abstain_code", "served_route",
         "serve_path")} for c in rep["cases"]]
out = {k: rep.get(k) for k in keys}
out.update(dms_sha=sha, cortex_sha=head.get("cortex_sha"), split=grade52.route_split(rep["cases"]),
           refused_by_grade52=head.get("reason"), cases=slim)
open(dest, "w", encoding="utf-8").write(json.dumps(out, indent=2, sort_keys=True, default=str))
"""


def preflight_refused(arm_dir: Path) -> bool:
    """grade52 refused before the first question (Cortex down, FreeRoute unarmed)."""
    log = arm_dir / "grade52.log"
    if not log.is_file():
        return False
    return "grade52 armed: REFUSED" in log.read_text(encoding="utf-8", errors="replace")


def failed_header(art: Path) -> dict[str, Any] | None:
    path = art / FAILED_CAPTURE
    if not path.is_file():
        return None
    first = path.read_text(encoding="utf-8").split("\n", 1)[0]
    head = json.loads(first) if first.strip() else None
    return head if isinstance(head, dict) else None


def regrade_ai_refusal(art: Path, checkout: Path, python: str, expected_n: int) -> bool:
    """Grade a full capture grade52 refused only because no answer came from model SQL.

    ai=0 is a measurement (no model-served answer), not a broken stack. Any
    other refusal, or a short capture, stays NOT GRADED.
    """
    head = failed_header(art)
    if not head or AI_LANE_REFUSAL not in str(head.get("reason") or ""):
        return False
    if head.get("n_captured") != expected_n:
        return False
    proc = subprocess.run(  # noqa: S603 - fixed code, paths as argv
        [python, "-c", _REGRADE, str(art / FAILED_CAPTURE), str(art / REGRADED)],
        cwd=str(checkout),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0 and (art / REGRADED).is_file()


def _p50(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def summarize(arm_dir: Path) -> dict[str, Any]:
    """One row from grade52's own artifact and capture. No re-grading here."""
    art = arm_dir / "grade52"
    report_path = art / "grade52.json"
    refused = None
    if not report_path.is_file():
        report_path = art / REGRADED
        if not report_path.is_file():
            return {"graded": False}
    report = json.loads(report_path.read_text(encoding="utf-8"))
    refused = report.get("refused_by_grade52")
    cases = report.get("cases") or []
    yes = report.get("yes") or {}
    seconds: list[float] = []
    capture = art / "grade52.armed.jsonl"
    if not capture.is_file():
        capture = art / FAILED_CAPTURE
    reasons: dict[str, str] = {}
    if capture.is_file():
        for line in capture.read_text(encoding="utf-8").splitlines()[1:]:
            record = json.loads(line) or {}
            seconds_total = _total_seconds(record.get("timings") or {})
            if seconds_total is not None:
                seconds.append(seconds_total)
            reason = _reason_code(record.get("env") or {})
            if reason:
                reasons[str(record.get("id"))] = reason
    codes = [
        reasons.get(str(c.get("id")), "")
        or ("" if c.get("abstain_code") == "generated" else str(c.get("abstain_code") or ""))
        for c in cases
        if c.get("bucket") not in ("CORRECT", "CORRECT_AFTER_YES")
    ]
    return {
        "graded": True,
        "dms_sha": report.get("dms_sha"),
        "cortex_sha": report.get("cortex_sha"),
        "n": report.get("n"),
        "correct": report.get("correct"),
        "wrong": report.get("wrong"),
        "correct_after_yes": sum(1 for c in cases if c.get("bucket") == "CORRECT_AFTER_YES"),
        "yes_pressed": yes.get("pressed"),
        "refusal_wrong": report.get("refusal_wrong"),
        "reconfirm": report.get("reconfirm"),
        "clarify": report.get("clarify"),
        "abstain": report.get("abstain"),
        "split": report.get("split"),
        "p50_s": _p50(seconds),
        "timeouts": sum(1 for code in codes if any(h in code.casefold() for h in _TIMEOUT_HINTS)),
        "by_code": _code_counts(codes),
        **({"refused_by_grade52": AI_LANE_REFUSAL} if refused else {}),
    }


def _total_seconds(timings: Mapping[str, Any]) -> float | None:
    spans = timings.get("spans_ms")
    if isinstance(spans, Mapping) and isinstance(spans.get("total"), (int, float)):
        return float(spans["total"]) / 1000.0
    total = timings.get("total_s")
    return float(total) if isinstance(total, (int, float)) else None


def _reason_code(env: Mapping[str, Any]) -> str:
    """``reconfirm.reason_code`` then ``abstain_reason``, cut at the first colon."""
    reconfirm = env.get("reconfirm")
    raw = reconfirm.get("reason_code") if isinstance(reconfirm, Mapping) else None
    if not (isinstance(raw, str) and raw.strip()):
        raw = env.get("abstain_reason")
    if not (isinstance(raw, str) and raw.strip()):
        return ""
    head = raw.strip().split(":", 1)[0].strip()
    return head if " " not in head else raw.strip()


def _code_counts(codes: Sequence[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for code in codes:
        if code:
            out[code] = out.get(code, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def run(
    arms: Sequence[str],
    packs: Sequence[str],
    out: Path,
    *,
    budget_usd: float,
    checkout: Path,
    python: str,
    usage: Usage,
    runner: Runner = _subprocess_runner,
    asks_per_arm: int = 52,
    usd_per_ask: float = DEFAULT_USD_PER_ASK,
    base_env: Mapping[str, str] | None = None,
    preflight_retries: int = 2,
    retry_wait_s: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
    runs: int = 1,
    exclusion: Mapping[str, Any] | None = None,
    asks_by_pack: Mapping[str, int] | None = None,
    companies: Sequence[str] = (),
) -> dict[str, Any]:
    """``exclusion`` is ``exclusion_check``'s stamp. None means a dry run: unquotable."""
    started = time.time()
    base = dict(os.environ if base_env is None else base_env)
    rows: list[dict[str, Any]] = []
    stopped: str | None = None
    plan = [(pack, arm, k) for pack in packs for arm in arms for k in range(1, runs + 1)]
    for pack, arm, k in plan:
        spent = usage(started)
        so_far = float(spent.get("usd") or 0.0)
        n_asks = (asks_by_pack or {}).get(pack, asks_per_arm)
        estimate = n_asks * usd_per_ask
        if so_far + estimate > budget_usd:
            stopped = (
                f"budget: spent {so_far:.2f} + next arm est {estimate:.2f} "
                f"> {budget_usd:.2f} USD before {pack}/{arm}" + (f" r{k}" if runs > 1 else "")
            )
            break
        arm_dir = out / _slug(pack) / _slug(arm)
        if runs > 1:
            arm_dir = arm_dir / f"r{k}"
        env = arm_env(base, arm)
        env["TMPDIR"] = str(arm_dir)
        env.pop("RUNNER_TEMP", None)
        t0 = time.time()
        art = arm_dir / "grade52"
        done = (art / "grade52.json").is_file() or (art / REGRADED).is_file()
        if done:
            code = 0  # resume: this arm already ran; its artifact is reused
        else:
            code = runner(grade_argv(python, checkout, arm, pack, companies), env, checkout)
            for _ in range(preflight_retries):
                # A refused preflight asked nothing. A flapping stack gets two more tries.
                if not preflight_refused(arm_dir):
                    break
                sleep(retry_wait_s)
                code = runner(grade_argv(python, checkout, arm, pack, companies), env, checkout)
            if not (art / "grade52.json").is_file():
                regrade_ai_refusal(art, checkout, python, n_asks)
        after = usage(t0)
        row = {
            "pack": PACK_C52 if pack == PACK_C52 else Path(pack).name,
            "arm": arm,
            "kind": arm_kind(arm),
            "repeat": k,
            "quotable": exclusion is not None,
            "exit": code,
            "seconds": round(time.time() - t0, 1),
            "usd": after.get("usd"),
            "ov_calls": after.get("calls"),
            "usd_estimated_calls": after.get("estimated_calls"),
            **summarize(arm_dir),
        }
        rows.append(row)
        print(json.dumps({k: row.get(k) for k in _MD_KEYS}, default=str), flush=True)
        if not row.get("graded"):
            # A refused preflight (Cortex down, key refused) refuses every arm after it.
            stopped = f"not graded: {pack}/{arm} exit={code}; see its grade52.log"
            break
    body = {
        "exclusion": dict(exclusion) if exclusion is not None else None,
        "runs": runs,
        "noise": noise_band(rows),
        "budget_usd": budget_usd,
        "spent": usage(started),
        "stopped": stopped,
        "config_kept": config_names(base),
        "rows": rows,
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "ablation.json").write_text(
        json.dumps(body, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8"
    )
    (out / "ablation.md").write_text(render_md(body), encoding="utf-8")
    return body


_MD_KEYS = (
    "pack",
    "arm",
    "correct",
    "wrong",
    "correct_after_yes",
    "refusal_wrong",
    "reconfirm",
    "split",
    "p50_s",
    "timeouts",
    "usd",
)


def noise_band(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per pack and arm: correct over the graded repeats, and its min-max band."""
    groups: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        if row.get("graded") and isinstance(row.get("correct"), int):
            groups.setdefault((str(row["pack"]), str(row["arm"])), []).append(row["correct"])
    return [
        {
            "pack": pack,
            "arm": arm,
            "repeats": len(vals),
            "correct": vals,
            "min": min(vals),
            "max": max(vals),
            "band": max(vals) - min(vals),
        }
        for (pack, arm), vals in groups.items()
    ]


def _slug(text: str) -> str:
    # A pack is a directory: use its last part whichever separator it was written with.
    name = text.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)


def render_md(body: Mapping[str, Any]) -> str:
    lines = [
        "| pack | arm | correct | WRONG | after Yes | refusal_wrong | reconfirm "
        "| ai/rule/unattr/abstain | p50 s | timeouts | USD | sha |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in body["rows"]:
        split = row.get("split") or {}
        parts = "/".join(
            str(split.get(key, "-")) for key in ("ai", "rule", "unattributed", "abstain")
        )
        label = f"{row['arm']} (profile)" if row.get("kind") == "profile" else row["arm"]
        if (body.get("runs") or 1) > 1:
            label += f" r{row.get('repeat')}"
        if not row.get("quotable", True):
            label += " [dry run: no eval exclusion, unquotable]"
        if row.get("refused_by_grade52"):
            label += " [ai=0, grade52 refused; graded from capture]"
        if not row.get("graded"):
            label += f" NOT GRADED exit={row.get('exit')}"
        lines.append(
            f"| {row['pack']} | {label} | {row.get('correct', '-')} | {row.get('wrong', '-')} "
            f"| {row.get('correct_after_yes', '-')} | {row.get('refusal_wrong', '-')} "
            f"| {row.get('reconfirm', '-')} | {parts} | {row.get('p50_s', '-')} "
            f"| {row.get('timeouts', '-')} | {row.get('usd', '-')} "
            f"| {str(row.get('dms_sha') or '')[:8]} |"
        )
    noise = [n for n in body.get("noise") or [] if n.get("repeats", 0) > 1]
    if noise:
        lines += [
            "",
            "| pack | arm | repeats | correct per run | band (max-min) |",
            "|---|---|---|---|---|",
        ]
        for n in noise:
            lines.append(
                f"| {n['pack']} | {n['arm']} | {n['repeats']} "
                f"| {', '.join(map(str, n['correct']))} | {n['band']} |"
            )
    exc = body.get("exclusion")
    lines += [
        "",
        (
            f"Eval exclusion: {EXCLUSION_ENV} sha256 {str(exc.get('file_sha256'))[:12]}, "
            f"{exc.get('n_hashes')} hashes, {exc.get('covered')} pack questions covered."
            if isinstance(exc, Mapping)
            else "Eval exclusion: NONE. Dry run; no figure here is quotable."
        ),
    ]
    if body.get("stopped"):
        lines += ["", f"Stopped: {body['stopped']}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--flags", required=True, help="comma list: off, DMS_NAME, DMS_NAME=0, A+B, ai-first"
    )
    parser.add_argument("--packs", default=PACK_C52, help="c52, fde and/or external pack dirs")
    parser.add_argument("--runs", type=int, default=1, help="repeats per arm (noise band)")
    parser.add_argument(
        "--companies", default="", help="fde only: comma list of companies (default: all)"
    )
    parser.add_argument(
        "--dry-run-no-exclusion",
        action="store_true",
        help=f"run without {EXCLUSION_ENV}; every row is marked unquotable",
    )
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--usd-per-call", type=float, default=DEFAULT_USD_PER_CALL)
    parser.add_argument("--usd-per-ask", type=float, default=DEFAULT_USD_PER_ASK)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)
    if not 1 <= args.runs <= 5:
        raise SystemExit("ablate: --runs must be 1..5")
    if args.budget_usd <= 0:
        raise SystemExit("ablate: --budget-usd must be above 0")
    ov = (os.environ.get("OPENVAULT_URL") or "").strip()
    if not ov:
        print("ablate: OPENVAULT_URL is required to read spend", file=sys.stderr)
        return 2
    arms = [item.strip() for item in args.flags.split(",") if item.strip()]
    for arm in arms:
        arm_env({}, arm)  # refuses a non-flag name before any run
    packs = [item.strip() for item in args.packs.split(",") if item.strip()]
    if PACK_FDE in packs and ARM_AI_FIRST in arms:
        raise SystemExit("ablate: ai-first is a grade52 profile; it does not run on fde")
    companies = [item.strip() for item in args.companies.split(",") if item.strip()]
    if companies and PACK_FDE not in packs:
        raise SystemExit("ablate: --companies needs the fde pack")
    checkout = args.checkout.resolve()
    exclusion: dict[str, Any] | None = None
    by_pack = {pack: pack_questions(checkout, pack, companies) for pack in packs}
    if not args.dry_run_no_exclusion:
        questions = {qid: text for qs in by_pack.values() for qid, text in qs.items()}
        exclusion = exclusion_check(os.environ, questions, checkout=checkout, python=args.python)
    body = run(
        arms,
        packs,
        args.out,
        budget_usd=args.budget_usd,
        checkout=checkout,
        python=args.python,
        usage=ledger_usage(ov, args.usd_per_call),
        usd_per_ask=args.usd_per_ask,
        runs=args.runs,
        exclusion=exclusion,
        asks_by_pack={pack: len(qs) for pack, qs in by_pack.items()},
        companies=companies,
    )
    print(render_md(body))
    return 0 if not body.get("stopped") else 3


if __name__ == "__main__":
    raise SystemExit(main())
