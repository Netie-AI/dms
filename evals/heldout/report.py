"""Score an arm against executed gold. The learn log never receives the sealed split.

Accuracy, intervals, and cost are displayed with rounding toward zero, so a
printed figure is never above the value that was computed. The word improved
is written only when the paired difference interval lies entirely above 0.
"""

from __future__ import annotations

import json
import math
import random
from collections.abc import Mapping, Sequence
from decimal import ROUND_DOWN, Decimal
from typing import Any

from evals.heldout.arms import DMS_ARMS, PLAIN_ARMS

_RULE = frozenset(
    {
        "compile",
        "l0",
        "l0_certified",
        "l1",
        "l1_governed_metric",
        "ladder",
        "ladder_rung",
        "oracle",
    }
)
_ONTO = frozenset({"ontology_compile", "ontology_plan", "ontology_ranking"})
_AI_ORIGIN = frozenset({"ai", "ai_cube_plan", "generate_sql", "model_sql"})
_AI_RUNG = frozenset(
    {"ai_cube_plan", "plan", "richer_context", "self_correct", "stronger-model", "stronger_tier"}
)
_LABELS = ("correct", "wrong", "abstain", "rule_fail", "error", "unattributed")
RECOMMEND = (
    "RECOMMEND dropping Cortex reasoning parts and keeping only connectors, "
    "grants, safe SQL execution, audit, and the OpenVault routing and security layer."
)


def path_of(env: Mapping[str, Any] | None) -> str:
    """ai, rule, abstain, or unattributed from envelope stamps. The question is not read."""
    if not isinstance(env, Mapping):
        return "unattributed"
    if env.get("abstained") is True or str(env.get("badge") or "") == "ABSTAIN":
        return "abstain"
    origin = str(env.get("plan_origin") or "").strip().lower()
    rung = str(env.get("ladder_rung") or "").strip().lower()
    source = str(env.get("plan_source") or "").strip().lower()
    badge = str(env.get("badge") or "").strip().lower()
    fields = (badge, origin, rung, source)
    onto_field = any(item in _ONTO or item.startswith("ontology_compile") for item in fields)
    rule_field = any(item in _RULE for item in fields)
    ai_plan = source == "ontology_plan" and origin in _AI_ORIGIN
    if ai_plan and badge not in _ONTO and rung not in _ONTO:
        onto_field = False
        if badge not in _RULE and rung not in _RULE and origin not in _RULE:
            rule_field = False
    if rule_field or onto_field:
        return "rule"
    model = str(env.get("served_model") or "").strip()
    retry = rung.startswith("error-fed-retry-") and rung.removeprefix("error-fed-retry-").isdigit()
    if model and (origin in _AI_ORIGIN or rung in _AI_RUNG or retry):
        return "ai"
    return "unattributed"


def judge(*, ex: int | None, path: str, errored: bool) -> str:
    """Held-out label. A rule-served match is a failure. An abstain is not correct."""
    if path == "abstain":
        return "abstain"
    if errored or ex is None:
        return "error"
    if ex == 0:
        return "wrong"
    if path == "rule":
        return "rule_fail"
    if path == "ai":
        return "correct"
    return "unattributed"


def show_rate(numerator: int, denominator: int, places: int = 4) -> str:
    """Decimal display that never rounds up. ``n/a`` when there is nothing to divide."""
    if denominator <= 0:
        return "n/a"
    quantum = Decimal(1).scaleb(-places)
    value = (Decimal(numerator) / Decimal(denominator)).quantize(quantum, rounding=ROUND_DOWN)
    return format(value, "f")


def show_unit(value: float, places: int = 4) -> str:
    quantum = Decimal(1).scaleb(-places)
    number = Decimal(str(value)).quantize(quantum, rounding=ROUND_DOWN)
    if number < 0:
        number = Decimal(0)
    return format(number, "f")


def show_ms(value: float | None) -> str:
    if value is None:
        return "n/a"
    return str(math.floor(value))


def percentile_floor(values: Sequence[float], pct: float) -> float | None:
    """Observed value at the floored rank. The index is not rounded up."""
    if not values:
        return None
    ordered = sorted(values)
    index = math.floor((len(ordered) - 1) * pct / 100)
    return float(ordered[index])


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Wilson score interval. None when n is 0."""
    if n <= 0:
        return None
    phat = k / n
    z2 = z * z
    denom = 1 + z2 / n
    center = (phat + z2 / (2 * n)) / denom
    margin = z * math.sqrt(phat * (1 - phat) / n + z2 / (4 * n * n)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def format_count_ci(k: int, n: int, *, places: int = 1) -> str:
    """``43/60, 95% CI 59.2-81.4`` as percents. Display never rounds up."""
    interval = wilson(k, n)
    if interval is None:
        return f"{k}/{n}, 95% CI n/a"
    quantum = Decimal(1).scaleb(-places)
    lo = (Decimal(str(interval[0])) * 100).quantize(quantum, rounding=ROUND_DOWN)
    hi = (Decimal(str(interval[1])) * 100).quantize(quantum, rounding=ROUND_DOWN)
    if lo < 0:
        lo = Decimal(0)
    if hi < 0:
        hi = Decimal(0)
    return f"{k}/{n}, 95% CI {format(lo, 'f')}-{format(hi, 'f')}"


def bootstrap_diff(
    left: Sequence[int],
    right: Sequence[int],
    *,
    seed: int = 0,
    reps: int = 2000,
) -> tuple[float, float, float] | None:
    """Paired mean(left - right) and a floored 95% bootstrap interval."""
    n = len(left)
    if n == 0 or len(right) != n:
        return None
    point = sum(a - b for a, b in zip(left, right)) / n
    rng = random.Random(seed)
    diffs = []
    for _ in range(reps):
        acc = 0
        for _ in range(n):
            j = rng.randrange(n)
            acc += left[j] - right[j]
        diffs.append(acc / n)
    diffs.sort()
    low = diffs[math.floor(0.025 * (reps - 1))]
    high = diffs[math.floor(0.975 * (reps - 1))]
    return point, low, high


def improved(bounds: tuple[float, float, float] | None) -> bool:
    """True only when the difference interval lies entirely above 0."""
    return bounds is not None and bounds[1] > 0


def cost_each(costs: Sequence[float | None], n: int) -> str:
    """Mean cost, rounded down. Unknown when any question has no cost."""
    if n <= 0 or len(costs) != n or any(item is None for item in costs):
        return "n/a"
    total = sum(Decimal(str(item)) for item in costs if item is not None)
    quantum = Decimal("0.000001")
    value = (total / Decimal(n)).quantize(quantum, rounding=ROUND_DOWN)
    return format(value, "f")


def tally(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts = {name: 0 for name in _LABELS}
    for row in rows:
        label = str(row.get("label") or "")
        if label in counts:
            counts[label] += 1
    n = len(rows)
    correct = counts["correct"]
    interval = wilson(correct, n)
    latencies = [float(row["ms"]) for row in rows if isinstance(row.get("ms"), (int, float))]
    costs: list[float | None] = []
    for row in rows:
        raw = row.get("cost")
        numeric = isinstance(raw, (int, float)) and not isinstance(raw, bool)
        costs.append(float(raw) if numeric else None)
    return {
        "n": n,
        "correct": correct,
        "wrong": counts["wrong"],
        "abstain": counts["abstain"],
        "rule_fail": counts["rule_fail"],
        "error": counts["error"],
        "unattributed": counts["unattributed"],
        "accuracy": show_rate(correct, n),
        "wilson95": None
        if interval is None
        else [show_unit(interval[0]), show_unit(interval[1])],
        "p50_ms": show_ms(percentile_floor(latencies, 50)),
        "p95_ms": show_ms(percentile_floor(latencies, 95)),
        "cost_per_question": cost_each(costs, n),
    }


def hits(rows: Sequence[Mapping[str, Any]]) -> list[int]:
    return [1 if row.get("label") == "correct" else 0 for row in rows]


def log_miss(handle: Any, row: Mapping[str, Any]) -> bool:
    """Append one open-split miss. A sealed id is refused and not written."""
    if row.get("split") != "open":
        return False
    if row.get("label") == "correct":
        return False
    payload = {
        "id": row.get("id"),
        "arm": row.get("arm"),
        "dataset": row.get("dataset"),
        "split": "open",
        "failure_class": row.get("label"),
        "question": row.get("question"),
        "produced_sql": row.get("produced_sql"),
        "gold_sql": row.get("gold_sql"),
    }
    handle.write(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n")
    return True


def decide(
    sealed_hits: Mapping[str, Sequence[int]],
    *,
    seed: int = 0,
    reps: int = 2000,
) -> dict[str, Any]:
    """Recommend the drop only when a plain arm beats every scored DMS arm on the seal.

    Beats means the paired interval of (plain - dms) lies entirely above 0.
    A missing DMS arm blocks the recommendation.
    """
    missing = [name for name in DMS_ARMS if name not in sealed_hits or not sealed_hits[name]]
    comparisons: list[dict[str, Any]] = []
    winners: list[str] = []
    for plain in PLAIN_ARMS + ("dbgpt",):
        left = sealed_hits.get(plain) or []
        if not left:
            continue
        beat_all = True
        for dms in DMS_ARMS:
            right = sealed_hits.get(dms) or []
            bounds = bootstrap_diff(left, right, seed=seed, reps=reps)
            line = {
                "plain": plain,
                "dms": dms,
                "diff": None if bounds is None else bounds[0],
                "low": None if bounds is None else bounds[1],
                "high": None if bounds is None else bounds[2],
                "improved": improved(bounds),
            }
            comparisons.append(line)
            if not line["improved"]:
                beat_all = False
        if beat_all and not missing:
            winners.append(plain)
    recommend = bool(winners) and not missing
    return {
        "recommend": recommend,
        "text": RECOMMEND if recommend else "no_recommendation",
        "winners": winners,
        "missing_dms": missing,
        "comparisons": comparisons,
    }


def render(report: Mapping[str, Any]) -> str:
    """Text report. The word improved appears only on a comparison that earned it."""
    lines: list[str] = []
    prior = report.get("prior_box") or {}
    if prior:
        lines.append(
            "prior_box n={n} plain_ex={plain_ex} dms_flags_off_ex={dms_flags_off_ex} "
            "status={status}".format(
                n=prior.get("n"),
                plain_ex=prior.get("plain_ex"),
                dms_flags_off_ex=prior.get("dms_flags_off_ex"),
                status=prior.get("status"),
            )
        )
    for name in report.get("skipped") or []:
        lines.append(f"skipped {name} hash_unpinned")
    missing = report.get("missing_secrets") or []
    if missing:
        lines.append("FAIL missing secrets: " + " ".join(str(name) for name in missing))
    for dataset, body in (report.get("sets") or {}).items():
        for arm, stats in (body.get("arms") or {}).items():
            lines.append(
                f"{dataset} {arm} correct={stats.get('correct')} wrong={stats.get('wrong')} "
                f"abstain={stats.get('abstain')} rule_fail={stats.get('rule_fail')} "
                f"error={stats.get('error')} n={stats.get('n')} "
                f"accuracy={stats.get('accuracy')} wilson95={stats.get('wilson95')} "
                f"p50_ms={stats.get('p50_ms')} p95_ms={stats.get('p95_ms')} "
                f"cost_per_question={stats.get('cost_per_question')}"
            )
    decision = report.get("decision") or {}
    for row in decision.get("comparisons") or []:
        text = (
            f"sealed {row.get('plain')} minus {row.get('dms')} "
            f"diff={row.get('diff')} ci95=[{row.get('low')},{row.get('high')}]"
        )
        if row.get("improved") is True:
            text += " improved"
        lines.append(text)
    per_arm = report.get("cost_by_arm") or {}
    if per_arm:
        for arm, spent in per_arm.items():
            lines.append(
                "cost_run {arm} serving={serving} judge={judge} total={total}".format(
                    arm=arm,
                    serving=spent.get("serving"),
                    judge=spent.get("judge"),
                    total=spent.get("total"),
                )
            )
    elif report.get("cost_run"):
        spent = report["cost_run"]
        lines.append(
            "cost_run serving={serving} judge={judge} total={total}".format(
                serving=spent.get("serving"),
                judge=spent.get("judge"),
                total=spent.get("total"),
            )
        )
    lines.append(str(decision.get("text") or "no_recommendation"))
    return "\n".join(lines)
