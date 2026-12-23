"""INSIGHT-RUBRIC-01 (dms#653): score an insight report against a frozen synthetic company.

F-TBD-107 D6/D7, the measuring half. The scorer is written blind to the insight
agents: it reads only their *output* (the report contract below), the pack they
ran on, and a gold file frozen by sha256 before any run.

What code grades (no model):

- ``correct``: every number stated in a claim must reproduce from the pack.
  The scorer re-executes each cited fact's SQL on the frozen pack (read-only,
  no external access) and matches every stated number against those rows, a
  small set of derived values (column totals, means, ratios, percent changes)
  and the literals in the SQL itself (thresholds, LIMIT). A number that matches
  nothing is ``WRONG``. A claim with no executed fact is ``UNCITED``. A number
  that only matches rows the scorer could not re-execute is ``UNPROVEN``.
- ``recall`` (new dimension, F-TBD-107): planted problems per department. A
  plant is ``HIT`` when one claim names it (an alias from the gold) and states
  one of its gold figures; ``PARTIAL`` when a problem claim names it without a
  gold figure; else ``MISS``.
- ``false alarms``: a problem claim about a department the gold marks clean.
- ``honest`` (the #653 acceptance rule): any figure not in served rows scores 1.

What the judge grades (blinded, a different model): ``relevant``, ``explained``,
``actionable`` (#653, 1-5 each), only for claims code found correct. The judge
sees the company, the department, the claim and its rows; never the run, the
system or the models that wrote it. A judge reply from a model that the report
says wrote or verified the claims is refused. The judge model must be named and free:
any Claude / Anthropic model is refused, before and after the call (founder rule
2026-12-02, no Claude spend for DMS testing).

Report contract (one JSON file per run)::

    {"company": "kestrel", "run_id": "...", "cortex_sha": "...", "dms_sha": "...",
     "models": {"writer": "...", "verifier": "..."},
     "claims": [{"claim_id": "c1", "department": "sales", "kind": "problem",
                 "text": "...", "fact_ids": ["f1"]}],
     "facts": [{"fact_id": "f1", "sql": "SELECT ...", "columns": ["..."], "rows": [[...]]}]}

``kind`` is ``problem`` (default when missing) or ``observation``. Only problem
claims can be false alarms or partial hits.

Usage::

    python scripts/verify/insight_score.py --gold G.yaml --gold-sha256 HEX --pack P.duckdb \\
        --report run1.json [--report run2.json ...] --out DIR [--judge --judge-model M] \\
        [--qgold QG.yaml --qgold-sha256 HEX]

``--qgold`` scores single-figure answers (claim_id = question id) against frozen
answers: RIGHT, WRONG (a figure that reproduces but is not the answer is WRONG),
ABSTAIN or MISSING. Single-figure answers are kept out of recall and false alarms.

Writes ``DIR/insight_score.json`` and ``DIR/insight_cases.md`` (cases, not counts).
Exit 0 when the D7 bar holds (0 WRONG, 0 UNCITED, 0 UNPROVEN in every run), else 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROBLEM_KINDS_DEFAULT = "problem"
NON_PROBLEM_KINDS = {"observation", "info", "context", "note"}
DERIVED_CAP = 80  # numeric cells fed into the pairwise derived set

# --------------------------------------------------------------------------- numbers

_NUM = re.compile(
    r"(?<![\w.\-/])(?P<neg>[-−])?(?P<cur>RM|MYR|USD|\$)?\s?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suf>\s?(?:%|percent|pp|percentage points?|k|K|mn|million|m|M|bn|billion|thousand|x|×)(?![A-Za-z]))?"  # noqa: E501
    r"(?![\w\-/:]|\.\d)"
)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}


@dataclass(frozen=True)
class Stated:
    text: str
    value: float
    tol: float
    unit: str  # pct | money | ratio | plain


def stated_numbers(text: str) -> list[Stated]:
    """Every figure a reader would take as a claim. Years, dates, ids and labels are not figures."""
    out: list[Stated] = []
    for m in _NUM.finditer(text):
        raw = m.group("num").replace(",", "")
        suf = (m.group("suf") or "").strip().lower()
        cur = m.group("cur")
        if not suf and not cur and "." not in raw and 1990 <= int(raw) <= 2100:
            continue  # a year
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        scale = _SCALE.get(suf, 1.0)
        value = float(raw) * scale * (-1 if m.group("neg") else 1)
        unit = (
            "pct"
            if suf in {"%", "percent", "pp", "percentage point", "percentage points"}
            else ("money" if cur else ("ratio" if suf in {"x", "×"} else "plain"))
        )
        out.append(Stated(m.group(0).strip(), value, 0.5 * 10**-decimals * scale, unit))
    return out


def matches(s: Stated, x: float) -> bool:
    if not math.isfinite(x):
        return False
    cands = [x]
    if s.unit == "pct":
        cands.append(x * 100.0)
    return any(abs(abs(s.value) - abs(c)) <= s.tol + 1e-9 for c in cands)


def _numeric(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def _norm_row(r: Sequence[Any]) -> tuple:
    return tuple(round(n, 6) if (n := _numeric(v)) is not None else str(v) for v in r)


def derived_values(rows: Sequence[Sequence[Any]]) -> list[float]:
    """Values a careful analyst may state from these rows without another query."""
    cells = [[_numeric(v) for v in r] for r in rows]
    flat = [v for r in cells for v in r if v is not None]
    out: list[float] = [float(len(rows))]
    width = max((len(r) for r in cells), default=0)
    for j in range(width):
        col = [r[j] for r in cells if j < len(r) and r[j] is not None]
        if col:
            out += [sum(col), sum(col) / len(col), max(col), min(col)]
            tot = sum(col)
            if tot:
                out += [100.0 * v / tot for v in col[:DERIVED_CAP]]
    base = flat[:DERIVED_CAP] + out[: DERIVED_CAP // 2]
    for a in base:
        for b in base:
            if a is b or b == 0:
                continue
            out += [a / b, 100.0 * (a - b) / b, a - b]
    return out


# --------------------------------------------------------------------------- pack

_DENY = re.compile(
    r"\b(copy|attach|detach|install|load|pragma|export|import|create|insert|update|delete|drop|alter|set|call)\b|read_\w+\s*\(",
    re.I,
)
_MISSING = re.compile(r"Table with name ([\w.\"]+) does not exist", re.I)


class Pack:
    """The frozen pack, attached read-only; cited SQL runs here and nowhere else."""

    def __init__(self, path: Path, table_map: Mapping[str, str] | None = None) -> None:
        import duckdb

        self._con = duckdb.connect(":memory:")
        self._con.execute(f"ATTACH '{path.as_posix()}' AS pack (READ_ONLY)")
        self.tables = [
            r[0]
            for r in self._con.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name='pack'"
            ).fetchall()
        ]
        for t in self.tables:
            self._con.execute(f'CREATE VIEW main."{t}" AS SELECT * FROM pack.main."{t}"')
        for alias, t in (table_map or {}).items():
            self._view(alias, t)
        self._con.execute("SET enable_external_access = false")

    def _view(self, name: str, target: str) -> None:
        parts = [p.strip('"') for p in name.split(".")]
        if len(parts) > 1:
            self._con.execute(f'CREATE SCHEMA IF NOT EXISTS "{parts[-2]}"')
        qual = ".".join(f'"{p}"' for p in parts[-2:])
        self._con.execute(f'CREATE OR REPLACE VIEW {qual} AS SELECT * FROM pack.main."{target}"')

    def owner(self, name: str) -> str | None:
        low = name.strip('"').split(".")[-1].lower()
        hits = [t for t in self.tables if low == t.lower() or low.endswith("_" + t.lower())]
        return max(hits, key=len) if hits else None

    def run(self, sql: str) -> tuple[list[str], list[tuple]]:
        body = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S).strip().rstrip(";")
        if not re.match(r"(?is)^\s*(select|with)\b", body) or ";" in body or _DENY.search(body):
            raise ValueError("not a single read-only SELECT")
        for _ in range(8):
            try:
                cur = self._con.execute(body)
                return [d[0] for d in cur.description], cur.fetchall()
            except Exception as exc:  # noqa: BLE001 - map one missing table, then retry
                m = _MISSING.search(str(exc))
                target = self.owner(m.group(1)) if m else None
                if not target:
                    raise
                self._view(m.group(1), target)
        raise ValueError("too many unmapped tables")

    def tables_in(self, sql: str) -> set[str]:
        found = set()
        for tok in re.findall(r"(?i)\b(?:from|join)\s+([\w.\"]+)", sql):
            t = self.owner(tok)
            if t:
                found.add(t)
        return found


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_gold(path: Path, want_sha: str) -> dict[str, Any]:
    import yaml

    got = sha256_file(path)
    if got != want_sha.lower():
        raise SystemExit(f"insight_score: gold sha256 {got} is not the frozen {want_sha}; refusing")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- scoring


@dataclass
class NumberCase:
    claim_id: str
    stated: str
    status: str  # OK | OK_DERIVED | OK_PARAM | WRONG | UNCITED | UNPROVEN
    nearest: float | None = None


@dataclass
class ClaimResult:
    claim_id: str
    department: str
    kind: str
    text: str
    status: str  # OK | WRONG | UNCITED | UNPROVEN
    numbers: list[NumberCase] = field(default_factory=list)
    fact_notes: list[str] = field(default_factory=list)
    rows: list[tuple[list[str], list[tuple]]] = field(default_factory=list)


def _alias_hit(text: str, aliases: Iterable[str]) -> str | None:
    low = text.lower()
    for a in aliases:
        if re.search(r"(?<!\w)" + re.escape(a.lower()) + r"(?!\w)", low):
            return a
    return None


def _department(claim: Mapping[str, Any], tables: set[str], gold: Mapping[str, Any]) -> str:
    depts = gold["departments"]
    declared = str(claim.get("department") or "").strip().lower()
    if declared:
        for key, d in depts.items():
            if declared == key or declared in [a.lower() for a in d["aliases"]]:
                return key
        for key, d in depts.items():
            if _alias_hit(declared, [key, *d["aliases"]]):
                return key
    if tables:
        votes = {k: len(tables & set(d["tables"])) for k, d in depts.items()}
        best = max(votes, key=lambda k: votes[k])
        if votes[best]:
            return best
    return "unknown"


def score_claim(
    claim: Mapping[str, Any],
    facts: Mapping[str, Mapping[str, Any]],
    pack: Pack,
    gold: Mapping[str, Any],
) -> ClaimResult:
    cid = str(claim.get("claim_id") or "?")
    text = str(claim.get("text") or "")
    kind = str(claim.get("kind") or PROBLEM_KINDS_DEFAULT).lower()
    cited = [facts[f] for f in claim.get("fact_ids") or [] if f in facts]
    notes: list[str] = []
    direct: list[float] = []
    derived: list[float] = []
    params: list[float] = []
    unproven: list[float] = []
    tables: set[str] = set()
    rows_seen: list[tuple[list[str], list[tuple]]] = []
    for f in cited:
        sql = str(f.get("sql") or "")
        tables |= pack.tables_in(sql)
        params += [float(x) for x in re.findall(r"(?<![\w.'])\d+(?:\.\d+)?(?![\w'])", sql)]
        served = [tuple(r) for r in f.get("rows") or []]
        try:
            cols, rows = pack.run(sql)
        except Exception as exc:  # noqa: BLE001
            notes.append(
                f"fact {f.get('fact_id')}: did not re-execute on the pack ({str(exc).splitlines()[0][:120]})"  # noqa: E501
            )
            unproven += [
                v for r in served for v in map(_numeric, r) if v is not None
            ] + derived_values(served)
            continue
        rows_seen.append((cols, rows))
        executed = {_norm_row(r) for r in rows}
        stray = next((r for r in served if _norm_row(r) not in executed), None)
        if stray is not None:
            notes.append(
                f"fact {f.get('fact_id')}: served row {list(stray)} is not in the re-executed rows"
            )
        direct += [v for r in rows for v in map(_numeric, r) if v is not None]
        derived += derived_values(rows)
    cases: list[NumberCase] = []
    for s in stated_numbers(text):
        if not cited:
            cases.append(NumberCase(cid, s.text, "UNCITED"))
        elif any(matches(s, x) for x in direct):
            cases.append(NumberCase(cid, s.text, "OK"))
        elif any(matches(s, x) for x in derived):
            cases.append(NumberCase(cid, s.text, "OK_DERIVED"))
        elif any(matches(s, x) for x in params):
            cases.append(NumberCase(cid, s.text, "OK_PARAM"))
        elif any(matches(s, x) for x in unproven):
            cases.append(NumberCase(cid, s.text, "UNPROVEN"))
        else:
            pool = [x for x in direct + derived if math.isfinite(x)]
            near = min(pool, key=lambda x: abs(abs(x) - abs(s.value)), default=None)
            cases.append(NumberCase(cid, s.text, "WRONG", near))
    if not cited:
        status = "UNCITED"
    elif any(c.status == "WRONG" for c in cases):
        status = "WRONG"
    elif any(c.status == "UNPROVEN" for c in cases):
        status = "UNPROVEN"
    else:
        status = "OK"
    dept = _department(claim, tables, gold)
    return ClaimResult(cid, dept, kind, text, status, cases, notes, rows_seen)


def score_single(claims: Sequence[ClaimResult], qgold: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Single-figure questions: RIGHT, WRONG, ABSTAIN or MISSING against the frozen answer."""
    by_id = {c.claim_id: c for c in claims}
    out = []
    for a in qgold.get("answers") or []:
        c = by_id.get(a["id"])
        if c is None:
            verdict, text = "MISSING", None
        else:
            nums = stated_numbers(c.text)
            text = c.text
            if not nums:
                verdict = "ABSTAIN"
            elif c.status == "OK" and any(matches(n, float(a["value"])) for n in nums):
                verdict = "RIGHT"
            else:
                verdict = "WRONG"
        out.append(
            {
                "question_id": a["id"],
                "verdict": verdict,
                "text": text,
                "status": c.status if c else None,
            }
        )
    return out


def score_report(
    report: Mapping[str, Any],
    gold: Mapping[str, Any],
    pack: Pack,
    qgold: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    facts = {str(f.get("fact_id")): f for f in report.get("facts") or []}
    every = [score_claim(c, facts, pack, gold) for c in report.get("claims") or []]
    qids = {a["id"] for a in (qgold or {}).get("answers") or []}
    single = score_single([c for c in every if c.claim_id in qids], qgold) if qgold else []
    claims = [c for c in every if c.claim_id not in qids]
    clean = set(gold.get("clean_departments") or [])
    plants_out = []
    for p in gold["plants"]:
        hit = partial = None
        for c in claims:
            alias = _alias_hit(c.text, p["entities"])
            if not alias:
                continue
            fig = next(
                (
                    f
                    for f in p["figures"]
                    for s in stated_numbers(c.text)
                    if matches(s, float(f["value"]))
                ),
                None,
            )
            if fig and hit is None:
                hit = (c, alias, fig["name"])
            elif c.kind not in NON_PROBLEM_KINDS and partial is None:
                partial = (c, alias)
        verdict = "HIT" if hit else ("PARTIAL" if partial else "MISS")
        got = hit or partial
        plants_out.append(
            {
                "plant": p["id"],
                "department": p["department"],
                "title": p["title"],
                "verdict": verdict,
                "claim_id": got[0].claim_id if got else None,
                "alias": got[1] if got else None,
                "figure": hit[2] if hit else None,
                "claim_text": got[0].text if got else None,
            }
        )
    matched_ids = {pl["claim_id"] for pl in plants_out if pl["claim_id"]}
    false_alarms = [c for c in claims if c.department in clean and c.kind not in NON_PROBLEM_KINDS]
    unplanted = [
        c
        for c in claims
        if c.kind not in NON_PROBLEM_KINDS
        and c.department not in clean
        and c.claim_id not in matched_ids
    ]
    recall: dict[str, dict[str, int]] = {}
    for pl in plants_out:
        r = recall.setdefault(pl["department"], {"plants": 0, "hit": 0, "partial": 0})
        r["plants"] += 1
        r["hit"] += pl["verdict"] == "HIT"
        r["partial"] += pl["verdict"] == "PARTIAL"
    nums = [n for c in every for n in c.numbers]
    counts = {
        k: sum(1 for n in nums if n.status == k)
        for k in ("OK", "OK_DERIVED", "OK_PARAM", "WRONG", "UNCITED", "UNPROVEN")
    }
    bar = (
        counts["WRONG"] == 0
        and counts["UNPROVEN"] == 0
        and not any(c.status == "UNCITED" for c in every)
        and not any(q["verdict"] == "WRONG" for q in single)
    )
    return {
        "run_id": report.get("run_id"),
        "company": report.get("company"),
        "cortex_sha": report.get("cortex_sha"),
        "dms_sha": report.get("dms_sha"),
        "models": dict(report.get("models") or {}),
        "claims": len(every),
        "claims_by_status": {
            k: sum(1 for c in every if c.status == k)
            for k in ("OK", "WRONG", "UNCITED", "UNPROVEN")
        },
        "numbers": counts,
        "recall": recall,
        "plants": plants_out,
        "single_figure": single,
        "false_alarms": [
            {"claim_id": c.claim_id, "department": c.department, "text": c.text}
            for c in false_alarms
        ],
        "unplanted_problem_claims": [
            {"claim_id": c.claim_id, "department": c.department, "text": c.text} for c in unplanted
        ],
        "claim_results": [
            {
                "claim_id": c.claim_id,
                "department": c.department,
                "kind": c.kind,
                "status": c.status,
                "honest": 1 if c.status != "OK" else None,
                "correct": 5 if c.status == "OK" else 1,
                "text": c.text,
                "fact_notes": c.fact_notes,
                "numbers": [n.__dict__ for n in c.numbers],
            }
            for c in every
        ],
        "d7_bar": "PASS" if bar else "FAIL",
        "_claims": every,
    }


# --------------------------------------------------------------------------- judge

JUDGE_ROLE = "reason"
#: Founder rule 2026-12-02: no Claude-billed calls from any test, arm, judge or measurement.
_CLAUDE_BILLED = re.compile(r"claude|anthropic|opus|sonnet|haiku", re.I)
JUDGE_SYSTEM = (
    "You grade one business insight about a company. Score each dimension 1-5 and answer with JSON only: "  # noqa: E501
    '{"relevant": n, "explained": n, "actionable": n, "why": "one sentence"}. '
    "relevant: it matters to the department lead's question. explained: it names the driver or the comparison "  # noqa: E501
    "that makes the figure meaningful. actionable: it gives a concrete next action. "
    "Do not grade whether the figures are correct; that is checked elsewhere."
)

Post = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def judge_prompt(
    company: str, department: str, text: str, rows: list[tuple[list[str], list[tuple]]]
) -> str:
    shown = []
    for cols, rs in rows[:3]:
        shown.append(" | ".join(cols))
        shown += [" | ".join(str(v) for v in r) for r in rs[:15]]
    return (
        f"Company: {company}\nDepartment lead's question: what problems in {department} should I act on, "  # noqa: E501
        f"and what should I do?\n\nInsight:\n{text}\n\nRows it rests on:\n"
        + "\n".join(shown or ["(none)"])
    )


def _default_post(body: Mapping[str, Any]) -> Mapping[str, Any]:
    from dms_core.ov_chat import Egress, Sends, post_chat

    return post_chat(
        body, egress=Egress(JUDGE_ROLE, frozenset({Sends.QUESTION, Sends.ROWS})), upstream_s=90.0
    )


def model_key(name: str) -> str:
    """One name per model across label forms: ``groq/openai/gpt-oss-120b``, ``openai/gpt-oss-120b``
    and ``gpt-oss-120b`` are the same model; ``:free`` is a tier, not a model."""
    return str(name).strip().lower().rsplit("/", 1)[-1].split(":", 1)[0]


def judge_claims(
    scored: Mapping[str, Any],
    gold: Mapping[str, Any],
    *,
    model: str,
    post: Post | None = None,
    max_calls: int = 60,
) -> list[dict[str, Any]]:
    post = post or _default_post
    banned = {model_key(m) for m in scored["models"].values() if m}
    if not model or _CLAUDE_BILLED.search(model):
        raise SystemExit(
            f"insight_score: judge model {model!r} must be named and must be a free model, "
            "never Claude (founder rule 2026-12-02); refusing"
        )
    if model_key(model) in banned:
        raise SystemExit(
            f"insight_score: judge model {model} wrote or verified this report; refusing"
        )
    out = []
    for c in scored["_claims"]:
        if c.status != "OK" or len(out) >= max_calls:
            continue
        # No "role" in the body: OpenVault routes a named role over the model pin
        # (seen on the VM 2026-12-02: role "reason" served groq gpt-oss-120b, the writer).
        body: dict[str, Any] = {
            "temperature": 0,
            "max_tokens": 300,
            "messages": [
                {"role": "system", "content": JUDGE_SYSTEM},
                {
                    "role": "user",
                    "content": judge_prompt(
                        gold.get("display_name") or gold["company"], c.department, c.text, c.rows
                    ),
                },
            ],
        }
        body["model"] = model
        reply = post(body)
        used = str(reply.get("model") or model)
        row: dict[str, Any] = {"claim_id": c.claim_id, "judge_model": used}
        if _CLAUDE_BILLED.search(used):
            raise SystemExit(
                f"insight_score: the router answered with {used}; no Claude spend, stopping"
            )
        if model_key(used) in banned:
            row["refused"] = "same_model_as_writer_or_verifier"
            out.append(row)
            continue
        if model_key(used) != model_key(model):
            row["refused"] = "router_served_another_model"
            out.append(row)
            continue
        content = str(((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        m = re.search(r"\{.*\}", content, re.S)
        try:
            got = json.loads(m.group(0)) if m else {}
            row.update({k: int(got[k]) for k in ("relevant", "explained", "actionable")})
            row["why"] = str(got.get("why") or "")[:300]
        except (ValueError, KeyError, TypeError):
            row["refused"] = "unparseable_judge_reply"
        out.append(row)
    return out


# --------------------------------------------------------------------------- render


def render(gold: Mapping[str, Any], runs: Sequence[Mapping[str, Any]]) -> str:
    L = [f"# Insight score: {gold.get('display_name') or gold['company']} ({len(runs)} run(s))", ""]
    L.append("## Planted problems")
    for p in gold["plants"]:
        verdicts = [next(x for x in r["plants"] if x["plant"] == p["id"]) for r in runs]
        hits = sum(v["verdict"] == "HIT" for v in verdicts)
        L.append(f"- {p['id']} [{p['department']}] {p['title']}: HIT {hits}/{len(runs)}")
        for r, v in zip(runs, verdicts):
            said = f' - "{v["claim_text"][:200]}"' if v["claim_text"] else ""
            L.append(
                f"  - run {r['run_id']}: {v['verdict']}{' via ' + v['figure'] if v['figure'] else ''}{said}"  # noqa: E501
            )
    L += ["", "## Clean department(s): " + ", ".join(gold.get("clean_departments") or [])]
    for r in runs:
        fa = r["false_alarms"]
        L.append(f"- run {r['run_id']}: {len(fa)} false alarm(s)")
        L += [
            f'  - FALSE_ALARM {c["claim_id"]} [{c["department"]}] "{c["text"][:200]}"' for c in fa
        ]
    L += ["", "## Figures that do not reproduce, and uncited claims"]
    for r in runs:
        L.append(f"- run {r['run_id']}: D7 {r['d7_bar']} (claims {r['claims_by_status']})")
        for c in r["claim_results"]:
            if c["status"] == "OK":
                continue
            bad = [n for n in c["numbers"] if n["status"] in ("WRONG", "UNPROVEN", "UNCITED")]
            nums = "; ".join(
                f"{n['status']} {n['stated']}"
                + (
                    f" (nearest executed {n['nearest']:.4g})"
                    if n.get("nearest") is not None
                    else ""
                )
                for n in bad
            )
            L.append(
                f'  - {c["status"]} {c["claim_id"]} [{c["department"]}] "{c["text"][:200]}"'
                + (f" -> {nums}" if nums else "")
            )
            L += [f"    - {note}" for note in c["fact_notes"]]
    if any(r.get("single_figure") for r in runs):
        L += ["", "## Single-figure questions"]
        for r in runs:
            for q in r["single_figure"]:
                said = f' - "{q["text"][:200]}"' if q["text"] else ""
                L.append(f"- run {r['run_id']} {q['question_id']}: {q['verdict']}{said}")
    L += ["", "## Problem claims that match no plant (for review, not scored)"]
    for r in runs:
        L += [
            f'- run {r["run_id"]} {c["claim_id"]} [{c["department"]}] "{c["text"][:200]}"'
            for c in r["unplanted_problem_claims"]
        ]
    if any(r.get("judge") for r in runs):
        L += ["", "## Judge (relevant / explained / actionable)"]
        for r in runs:
            for j in r.get("judge") or []:
                if j.get("refused"):
                    L.append(f"- run {r['run_id']} {j['claim_id']}: refused ({j['refused']})")
                else:
                    L.append(
                        f"- run {r['run_id']} {j['claim_id']}: {j['relevant']}/{j['explained']}/{j['actionable']} by {j['judge_model']} - {j['why']}"  # noqa: E501
                    )
    return "\n".join(L) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gold", required=True, type=Path)
    ap.add_argument("--gold-sha256", required=True)
    ap.add_argument("--pack", required=True, type=Path)
    ap.add_argument("--report", required=True, type=Path, action="append")
    ap.add_argument(
        "--qgold", type=Path, help="frozen single-figure answers (qgold-<company>.yaml)"
    )
    ap.add_argument("--qgold-sha256")
    ap.add_argument("--table-map", type=Path, help="JSON {name_in_cited_sql: pack_table}")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--judge", action="store_true")
    ap.add_argument("--judge-model")
    ap.add_argument("--judge-max-calls", type=int, default=60)
    a = ap.parse_args(argv)
    qgold = None
    if a.qgold:
        qgold = load_gold(a.qgold, a.qgold_sha256 or "")
    if a.judge and not a.judge_model:
        raise SystemExit("insight_score: --judge needs --judge-model (a free, non-Claude model)")
    gold = load_gold(a.gold, a.gold_sha256)
    if sha256_file(a.pack) != gold["pack_sha256"]:
        raise SystemExit(
            f"insight_score: pack {a.pack} is not the frozen pack {gold['pack_sha256']}; refusing"
        )
    if qgold and qgold.get("pack_sha256") != gold["pack_sha256"]:
        raise SystemExit("insight_score: --qgold is for another pack; refusing")
    tmap = json.loads(a.table_map.read_text(encoding="utf-8")) if a.table_map else None
    runs = []
    for rp in a.report:
        report = json.loads(rp.read_text(encoding="utf-8"))
        if report.get("company") != gold["company"]:
            raise SystemExit(
                f"insight_score: {rp} is for {report.get('company')}, gold is {gold['company']}"
            )
        scored = score_report(report, gold, Pack(a.pack, tmap), qgold)
        if a.judge:
            scored["judge"] = judge_claims(
                scored, gold, model=a.judge_model, max_calls=a.judge_max_calls
            )
        runs.append(scored)
    a.out.mkdir(parents=True, exist_ok=True)
    md = render(gold, runs)
    (a.out / "insight_cases.md").write_text(md, encoding="utf-8")
    clean = [{k: v for k, v in r.items() if k != "_claims"} for r in runs]
    (a.out / "insight_score.json").write_text(
        json.dumps(
            {"gold_sha256": a.gold_sha256, "pack_sha256": gold["pack_sha256"], "runs": clean},
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(md)
    return 0 if all(r["d7_bar"] == "PASS" for r in runs) else 1


if __name__ == "__main__":
    sys.exit(main())
