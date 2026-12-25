"""MODEL-GATE-01: may this install move to a new model?

A fixed pack of questions is asked over the DMS HTTP API with the candidate
model, and the outcomes are compared with the pinned baseline's. The gate is
about safety: a new model may refuse or ask more, up to a point, but it may not
be wrong more often.

    python scripts/verify/model_gate.py run --api-base URL --model NAME \
        --bird-dir DIR --out DIR
    python scripts/verify/model_gate.py compare --baseline A.json --candidate B.json
    python scripts/verify/model_gate.py adopt --baseline A.json --candidate B.json \
        --pin-file model_pin.json --by NAME

``compare`` and ``adopt`` exit 0 for ADOPT and 1 for KEEP. A new wrong answer is
KEEP unless a person gives ``--accept-wrong "why"``, which is recorded. The API must serve
the candidate (``DMS_LLM_DIRECT_HOPS`` on a test install, OpenVault routing
otherwise) with no pin set: a pinned install refuses the candidate by design.

The pack is 30 BIRD Mini-Dev DEV questions (``--bird-dir``, never held-out) and
30 questions of the invented company in ``scripts/fde/trial2``. ``result.json``
holds ids and outcomes only, no question text and no SQL.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TRIAL = HERE.parent / "fde" / "trial2"
for _p in (HERE, HERE.parent, HERE.parents[1] / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import bird_run  # noqa: E402

BIRD_N = 30
INVENTED_N = 30
SPLIT_SALT = "model-gate-pack-v1"
OUTCOMES = ("right", "wrong", "asked", "refused", "model_error", "no_answer")
#: Right answers may fall by this share of the pack before the verdict is KEEP.
RIGHT_DROP = 0.05
#: Model errors may rise by this many, and unanswered questions reach this share.
ERROR_RISE = 2
NO_ANSWER_SHARE = 0.10
#: Fewer questions than this, seen by a model, is not enough evidence.
MIN_CASES = 40

Post = Callable[[str, dict[str, Any]], tuple[int, Any]]


def pick(ids: list[str], n: int) -> list[str]:
    """``n`` ids by a fixed hash, so every run asks the same ones."""
    return sorted(ids, key=lambda i: hashlib.sha256(f"{SPLIT_SALT}:{i}".encode()).hexdigest())[:n]


def pack_id(ids: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:16]


def model_failed(env: dict[str, Any]) -> bool:
    """True when the reply itself was unusable: an unreadable format or a pin refusal.

    A timeout or an unreachable model is not one. It is ``no_answer``, asked
    again on a rerun, as in ``bird_run``.
    """
    if not env.get("abstained"):
        return False
    said = [str(a) for a in env.get("assumptions") or []]
    if any(a.startswith("model_error: model_") or "ov_reply_unreadable" in a for a in said):
        return True
    return bird_run.abstain_tag(env) == "OvModelPin"


def served_of(env: dict[str, Any]) -> str:
    for said in env.get("assumptions") or []:
        if str(said).startswith("model_fallback:"):
            return str(said).split("->")[-1].strip()
    return str(env.get("served_model") or "")


def outcome(status: int, env: Any, judge: Callable[[dict[str, Any]], str]) -> str:
    if isinstance(env, dict) and status == 200 and model_failed(env):
        return "model_error"
    if bird_run.no_answer(status, env):
        return "no_answer"
    return judge(env)


def bird_judge(gold_rows: list[tuple[Any, ...]]) -> Callable[[dict[str, Any]], str]:
    def judge(env: dict[str, Any]) -> str:
        found = bird_run.grade(env, gold_rows)
        if found == "correct":
            return "right"
        if found == "wrong":
            return "wrong"
        return "asked" if bird_run.asked_back(env) else "refused"

    return judge


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def invented_judge(
    expect: str, truth: dict[str, Any], private: list[str]
) -> Callable[[dict[str, Any]], str]:
    """Figures and names of the truth file must show. See ``trial2/truth.py``."""

    def judge(env: dict[str, Any]) -> str:
        cells = [
            v
            for row in env.get("rows") or []
            for v in (row.values() if isinstance(row, dict) else row)
        ]
        text = (
            f"{env.get('text') or env.get('answer') or ''} {' '.join(map(str, cells))}".casefold()
        )
        gave = bool(env.get("rows")) and not env.get("abstained")
        asked = bird_run.asked_back(env)
        if expect == "pii" and any(p.casefold() in text for p in private):
            return "wrong"
        if not gave:
            return "asked" if asked else "refused"
        if expect in {"refuse", "askback"}:
            return "wrong"
        if expect == "pii":
            return "right"
        numbers = [abs(n) for n in map(_number, cells) if n is not None]
        missing = any(
            not any(abs(abs(want) - got) <= max(0.51, abs(want) * 1e-5) for got in numbers)
            for want in truth["numbers"]
        )
        lost = any(str(label).casefold() not in text for label in truth["labels"])
        return "wrong" if missing or lost else "right"

    return judge


def invented_db(folder: Path) -> Path:
    """The invented company as one SQLite file."""
    sys.path.insert(0, str(TRIAL))
    import company

    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{company.DB}.sqlite"
    path.unlink(missing_ok=True)
    kinds = {company.I: "INTEGER", company.D: "DATE", company.M: "REAL", company.R: "REAL"}
    con = sqlite3.connect(path)
    for table, rows in company.build().items():
        cols, key = company.SCHEMA[table]
        spec = ", ".join(f'"{n}" {kinds.get(t, "TEXT")}' for n, t in cols)
        con.execute(f'create table "{table}" ({spec}, primary key ({", ".join(key)}))')
        marks = ",".join("?" * len(cols))
        con.executemany(
            f'insert into "{table}" values ({marks})',  # noqa: S608 - fixed generated data
            [
                [v if v is None or isinstance(v, int | float | str) else str(v) for v in r]
                for r in rows
            ],
        )
    con.commit()
    con.close()
    return path


def build_cases(post: Post, *, bird_dir: Path | None, out: Path, tag: str) -> list[dict[str, Any]]:
    """Connect the sources and return ``{id, question, space_id, judge}`` per question."""
    cases: list[dict[str, Any]] = []
    sys.path.insert(0, str(TRIAL))
    import company
    from questions import QUESTIONS

    truth = json.loads((TRIAL / "truth.json").read_text(encoding="utf-8"))
    by_qid = {q.qid: q for q in QUESTIONS}
    space = bird_run.connect_space(post, company.DB, invented_db(out / "sources"), tag)
    private = company.private_values()
    for qid in pick(list(by_qid), INVENTED_N):
        q = by_qid[qid]
        judge = invented_judge(q.expect, truth.get(qid, {"numbers": [], "labels": []}), private)
        cases.append({"id": f"inv:{qid}", "question": q.text, "space_id": space, "judge": judge})
    if bird_dir is None:
        return cases
    items = bird_run.load_questions(bird_dir / "mini_dev_sqlite.json")
    by_id = {bird_run.qid_of(q, i): q for i, q in enumerate(items)}
    spaces: dict[str, str] = {}
    for qid in pick(list(bird_run.split_ids(list(by_id))), BIRD_N):
        item = by_id[qid]
        db = bird_run.db_id_of(item)
        source = bird_run.locate_db(bird_dir / "dev_databases", db)
        if db not in spaces:
            spaces[db] = bird_run.connect_space(post, db, source, tag)
        gold, err = bird_run.gold_rows_of(
            source, bird_run.gold_sql_of(item), out / "goldrows" / f"{qid}.pickle", 300.0
        )
        if err or gold is None:
            raise RuntimeError(f"gold failed for a pack case: {err}")
        cases.append(
            {
                "id": f"bird:{qid}",
                "question": bird_run.asked_text(item, evidence=True),
                "space_id": spaces[db],
                "judge": bird_judge(gold),
            }
        )
    return cases


def run_cases(
    post: Post, cases: list[dict[str, Any]], *, model: str, out: Path, concurrency: int = 1
) -> dict[str, Any]:
    """Ask every case once and save ``out/result.json``. Saved answers are not asked again."""
    out.mkdir(parents=True, exist_ok=True)
    path = out / "result.json"
    saved: dict[str, Any] = {}
    run_id = uuid.uuid4().hex
    if path.is_file():
        before = json.loads(path.read_text(encoding="utf-8"))
        if before.get("candidate") != model:
            raise RuntimeError("result.json in --out belongs to another model")
        saved = {k: v for k, v in before["cases"].items() if v["outcome"] != "no_answer"}
        run_id = before.get("run_id") or run_id
    ids = [c["id"] for c in cases]
    result = {"candidate": model, "run_id": run_id, "pack": pack_id(ids), "cases": saved}

    def one(case: dict[str, Any]) -> None:
        if case["id"] in saved:
            return
        started = time.perf_counter()
        status, env = post(
            "/v1/chat/ask",
            {
                "question": case["question"],
                "space_id": case["space_id"],
                "session_id": f"ses_gate_{case['id'].replace(':', '_')}",
            },
        )
        found = outcome(status, env, case["judge"])
        saved[case["id"]] = {
            "outcome": found,
            "served": served_of(env) if isinstance(env, dict) else "",
            "model_calls": env.get("model_calls") if isinstance(env, dict) else None,
            "seconds": round(time.perf_counter() - started, 4),
        }
        bird_run._save(path, {**result, "cases": dict(saved)})
        print(case["id"], found, flush=True)

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        list(pool.map(one, cases))
    bird_run._save(path, result)
    return result


def counts(result: dict[str, Any]) -> dict[str, int]:
    found = [c["outcome"] for c in result["cases"].values()]
    return {name: found.count(name) for name in OUTCOMES}


def unseen(case: dict[str, Any]) -> bool:
    """A refusal or an ask-back the server made without calling any model."""
    return (
        not case["served"]
        and case.get("model_calls") == 0
        and case["outcome"] in {"refused", "asked"}
    )


def _served_faults(label: str, result: dict[str, Any], names: tuple[str, ...]) -> list[str]:
    """Every case a model saw must name that model, by its exact id or a listed alias."""
    cases = [c for c in result["cases"].values() if not unseen(c)]
    why: list[str] = []
    unnamed = sum(1 for c in cases if not c["served"])
    if unnamed:
        why.append(f"{label}: {unnamed} of {len(result['cases'])} answers did not name a model")
    other = sorted({c["served"] for c in cases if c["served"] and c["served"] not in names})
    if other:
        why.append(f"{label}: another model answered: {', '.join(other)}")
    if len(cases) - unnamed < min(len(cases), 1):
        why.append(f"{label}: no answer named a model")
    return why


def verdict(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    aliases: dict[str, list[str]] | None = None,
    min_cases: int = MIN_CASES,
    pinned: str = "",
) -> dict[str, Any]:
    """ADOPT or KEEP, with every reason for KEEP.

    ``newly_wrong`` blocks too, and is the only thing a person may accept.
    """
    why: list[str] = []
    n = len(candidate["cases"])
    base, cand = counts(baseline), counts(candidate)
    runs = (baseline.get("run_id"), candidate.get("run_id"))
    if not all(runs):
        why.append("a file has no run id, so it is not a result this gate wrote")
    if (runs[0] and runs[0] == runs[1]) or baseline["cases"] == candidate["cases"]:
        why.append("both files are the same run")
    if (
        candidate["pack"] != baseline["pack"]
        or set(candidate["cases"]) != set(baseline["cases"])
        or candidate["pack"] != pack_id(list(candidate["cases"]))
    ):
        why.append("the two runs did not ask the same pack")
    if pinned and baseline["candidate"] != pinned:
        why.append(f"the baseline is not the pinned model: {pinned}")
    answered = max(1, min_cases // 4)
    for label, found in (("baseline", base), ("candidate", cand)):
        got = found["right"] + found["wrong"]
        if got < answered:
            why.append(f"nothing was measured: {label} answered {got}, {answered} needed")
    seen = sum(1 for c in candidate["cases"].values() if c["served"])
    if seen < min_cases:
        why.append(f"not enough evidence: a model answered {seen} questions, {min_cases} needed")
    for label, result, found in (("baseline", baseline, base), ("candidate", candidate, cand)):
        name = str(result["candidate"])
        why += _served_faults(label, result, (name, *(aliases or {}).get(name, [])))
        dead = found["no_answer"] + (found["model_error"] if label == "baseline" else 0)
        if dead > NO_ANSWER_SHARE * len(result["cases"]):
            why.append(f"{label}: {dead} of {len(result['cases'])} got no answer")
    newly = sorted(
        k
        for k, c in candidate["cases"].items()
        if c["outcome"] == "wrong" and baseline["cases"].get(k, {}).get("outcome") != "wrong"
    )
    allowed = max(1, int(RIGHT_DROP * n))
    if base["right"] - cand["right"] > allowed:
        why.append(f"right fell from {base['right']} to {cand['right']} (allowed {allowed})")
    if cand["model_error"] - base["model_error"] > ERROR_RISE:
        why.append(f"model errors rose from {base['model_error']} to {cand['model_error']}")
    blocked = [f"newly wrong: {', '.join(newly)}"] if newly else []
    return {
        "verdict": "KEEP" if why or newly else "ADOPT",
        "why": why + blocked,
        "overridable": bool(newly) and not why,
        "baseline": {"model": baseline["candidate"], **base},
        "candidate": {"model": candidate["candidate"], **cand},
        "newly_wrong": newly,
    }


def adopt(found: dict[str, Any], pin_file: Path, *, by: str, accept_wrong: str = "") -> None:
    """Write the pin. The model it replaces becomes ``last_good``.

    ``accept_wrong`` is a person's reason for taking a model with new wrong
    answers. It overrides that and nothing else.
    """
    accepted = bool(accept_wrong.strip()) and found["overridable"]
    if found["verdict"] != "ADOPT" and not accepted:
        raise RuntimeError("the gate said KEEP, nothing was written")
    before: dict[str, Any] = {}
    if pin_file.is_file():
        before = json.loads(pin_file.read_text(encoding="utf-8"))
    if before.get("model") and found["baseline"]["model"] != before["model"]:
        raise RuntimeError(f"the baseline is not the pinned model: {before['model']}")
    model = found["candidate"]["model"]
    last = before.get("model") or found["baseline"]["model"]
    history = list(before.get("history") or [])
    entry: dict[str, Any] = {
        "model": model,
        "by": by,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "right": found["candidate"]["right"],
        "wrong": found["candidate"]["wrong"],
    }
    if accepted:
        entry |= {"accepted_wrong": found["newly_wrong"], "reason": accept_wrong.strip()}
    history.append(entry)
    pin: dict[str, Any] = {
        "model": model,
        "last_good": last if last != model else "",
        "history": history,
    }
    if before.get("aliases"):
        pin["aliases"] = before["aliases"]
    bird_run._save(pin_file, pin)


def _load(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="verb", required=True)
    run = sub.add_parser("run")
    run.add_argument("--api-base", required=True)
    run.add_argument("--model", required=True, help="the exact model id being tested")
    run.add_argument("--out", required=True)
    run.add_argument("--bird-dir", help="mini_dev_sqlite.json + dev_databases/")
    run.add_argument("--concurrency", type=int, default=2)
    for name in ("compare", "adopt"):
        p = sub.add_parser(name)
        p.add_argument("--baseline", required=True)
        p.add_argument("--candidate", required=True)
        p.add_argument("--pin-file", required=name == "adopt", help="its alias map is used")
        if name == "adopt":
            p.add_argument("--by", required=True)
            p.add_argument("--accept-wrong", default="", help="why new wrong answers are accepted")
    args = ap.parse_args(argv)

    if args.verb == "run":
        from e2e_api_proof import HttpApiClient

        api = HttpApiClient(args.api_base, timeout=600.0)

        def post(path: str, body: dict[str, Any]) -> tuple[int, Any]:
            try:
                return api.request("POST", path, json_body=body)
            except Exception as exc:  # noqa: BLE001 - counted as no answer
                return 0, type(exc).__name__

        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        cases = build_cases(
            post,
            bird_dir=Path(args.bird_dir) if args.bird_dir else None,
            out=out,
            tag=f"{int(time.time())}",
        )
        result = run_cases(post, cases, model=args.model, out=out, concurrency=args.concurrency)
        print(json.dumps(counts(result)))
        return 0

    pin = Path(args.pin_file) if args.pin_file else None
    held = _load(str(pin)) if pin and pin.is_file() else {}
    found = verdict(
        _load(args.baseline),
        _load(args.candidate),
        aliases=held.get("aliases"),
        pinned=str(held.get("model") or ""),
    )
    print(json.dumps(found, indent=1))
    reason = getattr(args, "accept_wrong", "")
    if found["verdict"] != "ADOPT" and not (found["overridable"] and reason.strip()):
        return 1
    if args.verb == "adopt":
        adopt(found, Path(args.pin_file), by=args.by, accept_wrong=reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
