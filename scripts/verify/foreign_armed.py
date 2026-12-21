"""FOREIGN-ARMED-01: an armed run for packs whose data is not the grade52 warehouse.

``grade52 --armed`` grades the 52 against the demo warehouse. A foreign pack has its
own data, questions and gold, so this runner lands that data as Spaces, asks every
question through the real in-process ``POST /v1/chat/ask`` (product ``CortexClient``,
real OpenVault mint, exactly as ``fde_scenarios.armed`` does), and writes the SAME two
artifacts grade52 writes under ``$TMPDIR/grade52/`` (``RUNNER_TEMP`` first, as grade52):

  grade52.armed.jsonl   header ``{mode: armed, dms_sha, cortex_sha, pack, n_captured, flags_on}``,
                        then one ``{id, env, served, timings}`` per question.
  grade52.json          ``{dms_sha, cortex_sha, n, correct, wrong, refusal_wrong,
                        reconfirm, clarify, abstain, split, cases, pack}``.

so ``gate_cost.py join`` and ``ablate.summarize`` read it unchanged.

    python scripts/verify/foreign_armed.py --pack fde [--companies retail,hr]

``--pack fde``: the FDE scenario companies (``tests/fde_scenarios``). Each company's
DuckDB-built dataset is written to a SQLite file and pulled through the product
``db_connector`` into a scratch warehouse under its own Space, so no database server is
needed. Needs the grade52 armed settings (CORTEX_BASE_URL, CORTEX_API_KEY, CORTEX_SHA,
OPENVAULT_URL, DMS_OV_SERVICE_TOKEN); a missing one exits 2 and writes nothing.
Exit: 0 no wrong served, 1 a wrong figure served, 2 refused/config, 3 not graded.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import nullcontext as _nullcontext
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for _p in (str(HERE), str(ROOT / "scripts"), str(ROOT / "scripts" / "fde")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ablate  # noqa: E402
import eval_pack  # noqa: E402
import fde_scenarios as fs  # noqa: E402
import grade52  # noqa: E402

EXIT_OK, EXIT_WRONG, EXIT_CONFIG, EXIT_NOT_GRADED = 0, 1, 2, 3
PACKS = ("fde",)

# FDE verdict (fde_scenarios.judge_live, on top of the envelope) -> grade52 bucket.
# Rows are checked in order; the first match wins (grade52 grade_case order: a
# reconfirm offer, then a clarify, then trap / answerable).
#
#   expect   | what the envelope did                          | bucket
#   ---------+-----------------------------------------------+--------------------
#   any      | served a figure that is a trap/demo fallback   | REFUSAL_WRONG (clarify|refuse)
#            |                                               | WRONG         (answer)
#   any      | reconfirm block with a suggested_question      | RECONFIRM
#   any      | clarify route / blocking clarify block         | CLARIFY
#   answer   | rows equal the frozen gold                     | CORRECT
#   answer   | confident, rows differ from gold               | WRONG
#   answer   | abstained                                      | ABSTAIN
#   clarify  | abstained (no figure)                          | REFUSAL_OK
#   refuse   | abstained (no figure)                          | REFUSAL_OK


# FDE-ONBOARD arm: the Spaces go through the product drafter and a simulated steward
# confirm before any question. Labelled in every artifact; the drafts are never edited.
ONBOARD_LABEL = "AI-draft, steward-confirmed (simulated)"
ONBOARD_FLAGS = ("DMS_ONTO_PROPOSE_AI", "DMS_ONTO_CONFIRM")
ONBOARD_READ_FLAG = "DMS_ONTO_FROM_DATA"
# Written line by line as the run goes, next to grade52.json: one "onboard" line per
# company, then one "case" line per answered question (its capture record included).
# grade52.json is written only at the end, so a run stopped by a spend guard or an
# interrupt still leaves what it finished here.
PROGRESS = "foreign_armed.progress.jsonl"


def _flag(name: str) -> bool:
    import os

    return os.environ.get(name, "").strip() == "1"


def onboard_on() -> bool:
    """Onboard when the arm sets both ``DMS_ONTO_PROPOSE_AI`` and ``DMS_ONTO_CONFIRM``."""
    return all(_flag(name) for name in ONBOARD_FLAGS)


def onboard_spaces(client: Any, spaces: Mapping[str, str], warehouse: Path) -> dict[str, Any]:
    """Per company: the model drafts (``POST /v1/ontology/data/propose``, the route
    ``scripts/fde/onboard.py`` calls), then the whole version is approved as drafted
    (``POST /v1/ontology/data/versions/{id}/approve``, ONTO-CONFIRM-01). Nothing is
    edited: what the drafter kept is what serves. ``t0``/``t1`` bound the draft spend.
    ``items`` keeps each approved item's kind and payload, ``dropped_items`` what the
    checks dropped, ``provenance`` the draft's prompt and ``link_hints`` count: the
    ontology store is in memory and dies with the run.
    """
    out: dict[str, Any] = {}
    with grade52._env_value("DMS_WAREHOUSE_DB", str(warehouse)):
        for company, sid in spaces.items():
            t0 = time.time()
            got = client.post("/v1/ontology/data/propose", params={"space_id": sid})
            body = got.json() if got.status_code == 200 else {}
            items = [i for i in body.get("items") or [] if isinstance(i, Mapping)]
            row: dict[str, Any] = {
                "http": got.status_code,
                "status": body.get("status") or "",
                "reason": body.get("reason")
                or (body.get("detail") if got.status_code != 200 else ""),
                "kept": len(items),
                "kinds": dict(Counter(str(i.get("kind")) for i in items)),
                "dropped": len(body.get("dropped") or []),
                "version_id": body.get("version_id"),
                "approved": 0,
                # What was approved, so a later reader can name the measures and
                # links a refusal is about. The store is in memory for this run.
                "items": [{"kind": i.get("kind"), "payload": i.get("payload")} for i in items],
                "dropped_items": [d for d in body.get("dropped") or [] if isinstance(d, Mapping)],
                # The draft's provenance (prompt, link_hints, model_calls) as the store
                # copies it onto each item; the reply has no top-level copy.
                "provenance": next(
                    (i["provenance"] for i in items if isinstance(i.get("provenance"), Mapping)),
                    None,
                ),
            }
            if row["version_id"]:
                ok = client.post(f"/v1/ontology/data/versions/{row['version_id']}/approve")
                row["approve_http"] = ok.status_code
                if ok.status_code == 200:
                    row["approved"] = int(ok.json().get("approved") or 0)
            row["t0"], row["t1"] = t0, time.time()
            print(
                f"[ONBOARD] {company}: {row['status'] or row['http']} kept={row['kept']} "
                f"dropped={row['dropped']} approved={row['approved']} {row['reason'] or ''}"
            )
            out[company] = row
    return out


def bucket_for(expect: str, verdict: str, env: Mapping[str, Any]) -> str:
    """The grade52 bucket for one FDE case. ``verdict`` is ``eval_pack.grade_envelope``'s."""
    trap = expect in fs.REFUSE_EXPECT
    if verdict == "WRONG":
        return "REFUSAL_WRONG" if trap else "WRONG"
    if grade52._reconfirm_offer(env) or verdict == "RECONFIRM":
        return grade52.BUCKET_RECONFIRM
    if grade52._is_clarify(env):
        return grade52.BUCKET_CLARIFY
    if verdict == "CORRECT":
        return grade52.BUCKET_CORRECT
    return grade52.BUCKET_REFUSAL_OK if trap else grade52.BUCKET_ABSTAIN


def abstain_code(env: Mapping[str, Any]) -> str | None:
    """``reconfirm.reason_code`` then ``abstain_reason``, cut at the first colon."""
    return ablate._reason_code(env) or None


def _case(company: str, record: Mapping[str, Any], judged: Mapping[str, Any]) -> dict[str, Any]:
    env = record["env"]
    served = record.get("served") or {}
    model_sql = served.get("model_sql")
    return {
        "id": record["id"],
        "company": company,
        "bucket": bucket_for(str(judged["expect"]), str(judged["verdict"]), env),
        "reason": judged.get("reason") or "",
        "abstain_code": abstain_code(env),
        "route": env.get("route"),
        "badge": env.get("badge"),
        "serve_path": grade52.serve_path(env, model_sql),
        "served_route": grade52.served_route(env, model_sql),
        "served_n": len(env.get("rows") or []),
    }


def _append(path: Path, line: Mapping[str, Any]) -> None:
    """One JSON line, flushed before return, so a hard stop keeps it."""
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line, sort_keys=True, default=str) + "\n")
        fh.flush()


def by_company(cases: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per company: n, served (correct + WRONG), correct, wrong (incl. a served trap), ask-back."""
    out: dict[str, dict[str, int]] = {}
    for c in cases:
        row = out.setdefault(
            str(c.get("company") or ""),
            {"n": 0, "served": 0, "correct": 0, "wrong": 0, "askback": 0, "abstain": 0},
        )
        bucket = c["bucket"]
        row["n"] += 1
        row["correct"] += bucket == grade52.BUCKET_CORRECT
        row["wrong"] += bucket in ("WRONG", "REFUSAL_WRONG")
        row["served"] += bucket in (grade52.BUCKET_CORRECT, "WRONG", "REFUSAL_WRONG")
        row["askback"] += bucket in (grade52.BUCKET_RECONFIRM, grade52.BUCKET_CLARIFY)
        row["abstain"] += bucket in (grade52.BUCKET_ABSTAIN, grade52.BUCKET_REFUSAL_OK)
    return dict(sorted(out.items()))


def build_report(
    cases: Sequence[Mapping[str, Any]], *, dms_sha: str, cortex_sha: str, pack: str
) -> dict[str, Any]:
    count = lambda b: sum(1 for c in cases if c["bucket"] == b)  # noqa: E731
    refusal_wrong = count("REFUSAL_WRONG")
    return {
        "mode": "armed",
        "run": "armed",
        "pack": pack,
        "dms_sha": dms_sha,
        "cortex_sha": cortex_sha,
        "n": len(cases),
        "graded": count("CORRECT") + count("WRONG"),
        "correct": count("CORRECT"),
        # As grade52.json: the headline wrong is WRONG plus a served trap.
        "wrong": count("WRONG") + refusal_wrong,
        "refusal_wrong": refusal_wrong,
        "refusal_ok": count("REFUSAL_OK"),
        "by_company": by_company(cases),
        "reconfirm": count("RECONFIRM"),
        "clarify": count("CLARIFY"),
        "abstain": count("ABSTAIN"),
        "split": grade52.route_split(cases),
        "cases": [
            {
                k: c.get(k)
                for k in (
                    "id",
                    "company",
                    "bucket",
                    "reason",
                    "abstain_code",
                    "route",
                    "badge",
                    "serve_path",
                    "served_route",
                    "served_n",
                )
            }
            for c in cases
        ],
    }


def land_fde(companies: Sequence[str], work: Path) -> tuple[Path, dict[str, str]]:
    """Each company as SQLite, pulled through ``db_connector``: one warehouse, a Space each."""
    import argparse as _ap

    from dms_executor.db_connector import SourceConfig, ingest_source_database
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    src = work / "sources"
    src.mkdir(parents=True, exist_ok=True)
    wh = work / "warehouse.duckdb"
    ensure_demo_warehouse(wh)
    spaces: dict[str, str] = {}
    ns = _ap.Namespace(out_dir=str(src), grant_readonly=None)
    with grade52._env_value("DMS_SQLITE_SOURCE_ROOT", str(src)):
        for c in companies:
            fs.load_dataset("sqlite", fs.scenarios.build(c), f"fde_{c}", ns)
            cfg = SourceConfig(
                kind="sqlite", host="localhost", user="", password="", database=f"fde_{c}.sqlite"
            )
            spaces[c] = fs._space_id(c)
            ext = ingest_source_database(cfg, path=wh, space_id=spaces[c])
            print(f"[LANDED] sqlite {c}: {len(ext.pulls)} tables -> space {spaces[c]}")
    return wh, spaces


def run_fde(
    companies: Sequence[str],
    args: argparse.Namespace,
    packs: dict[str, tuple[list[dict[str, Any]], dict[str, Any]]] | None = None,
) -> int:
    """``packs`` (questions, frozen gold) per company; default the committed FDE packs."""
    try:
        cfg = grade52.armed_config()
    except SystemExit as exc:
        print(exc)
        return EXIT_CONFIG
    sha = grade52.product_sha()
    art = grade52._artifact_dir()
    packs = packs or {
        c: (fs.load_questions(c), json.loads(fs.answers_path(c).read_text(encoding="utf-8")))
        for c in companies
    }
    ids = [q["id"] for qs, _ in packs.values() for q in qs]
    if len(ids) != len(set(ids)):
        raise SystemExit("foreign_armed: question ids repeat across companies")
    records: list[dict[str, Any]] = []
    cases: list[dict[str, Any]] = []
    onboarded: dict[str, Any] = {}
    onboard = onboard_on()
    if onboard and not _flag(ONBOARD_READ_FLAG):
        print(f"foreign_armed: REFUSED onboarding with {ONBOARD_READ_FLAG} off serves no draft")
        return EXIT_CONFIG
    progress = art / PROGRESS
    progress.write_text("", encoding="utf-8")  # this run's lines only

    def on_ask(
        company: str, q: dict[str, Any], record: dict[str, Any], judged: dict[str, Any]
    ) -> None:
        # Graded again by eval_pack's grader (envelope E1-E14 + tie-aware rows), the
        # one K5 uses, so a figure invented in the text is WRONG here too.
        verdict, reason = eval_pack.grade_envelope(
            q, record["env"], packs[company][1].get(str(q["id"]))
        )
        records.append(record)
        cases.append(
            _case(
                company, record, {"expect": judged["expect"], "verdict": verdict, "reason": reason}
            )
        )
        _append(progress, {"kind": "case", **cases[-1], "record": record})

    def on_onboard(client: Any, sp: dict[str, str]) -> None:
        got = onboard_spaces(client, sp, wh)
        onboarded.update(got)
        for company, row in got.items():
            _append(progress, {"kind": "onboard", "company": company, **row})

    with tempfile.TemporaryDirectory(prefix="foreign-armed-") as tmp:
        wh, spaces = land_fde(companies, Path(tmp))
        ns = argparse.Namespace(
            source="sqlite",
            all_flags=args.all_flags,
            keep_ai_first=bool(getattr(args, "keep_ai_first", False)),
            timeout=args.timeout,
            json=None,
        )
        # Onboarding: the propose route and any warehouse_path() read must see this
        # scratch lake, not the demo one, for the whole run.
        lake = grade52._env_value("DMS_WAREHOUSE_DB", str(wh)) if onboard else _nullcontext()
        try:
            with lake:
                fs.armed(
                    list(companies),
                    ns,
                    packs=packs,
                    landed=(wh, spaces),
                    on_ask=on_ask,
                    before_asks=on_onboard if onboard else None,
                )
        except SystemExit as exc:
            if "REFUSED" not in str(exc):
                raise
            print(exc)
            return EXIT_CONFIG
    if len(records) != len(ids):
        kept = grade52.keep_failed_capture(
            records,
            f"{len(ids) - len(records)} question(s) got no answer envelope",
            cortex_sha=cfg.cortex_sha,
        )
        print(f"foreign_armed: not graded, capture of what answered: {kept}")
        return EXIT_NOT_GRADED
    flags = grade52.flags_on()  # the armed scrub is still in force: the asks' flag set
    header = {
        "mode": "armed",
        "dms_sha": sha,
        "cortex_sha": cfg.cortex_sha,
        "pack": "fde",
        "companies": list(companies),
        "n_captured": len(records),
        "flags_on": flags,
        "onboard": ONBOARD_LABEL if onboard else None,
    }
    capture = grade52.write_capture(records, header, art / "grade52.armed.jsonl")
    report = build_report(cases, dms_sha=sha, cortex_sha=cfg.cortex_sha, pack="fde")
    if onboard:
        report["onboard"] = {"label": ONBOARD_LABEL, "companies": onboarded}
    out = art / "grade52.json"
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"armed capture: {capture}")
    print(f"report: {out}")
    print(
        f"fde n={report['n']} correct={report['correct']} wrong={report['wrong']} "
        f"reconfirm={report['reconfirm']} clarify={report['clarify']} abstain={report['abstain']} "
        f"refusal_ok={report['refusal_ok']} split={report['split']}"
    )
    return EXIT_WRONG if report["wrong"] else EXIT_OK


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pack", required=True, choices=PACKS)
    ap.add_argument("--companies", help="comma list; default every FDE company")
    ap.add_argument("--all-flags", action="store_true", help="grade52 ARMED_ALL_FLAGS_ON")
    ap.add_argument(
        "--keep-ai-first", action="store_true", help="keep DMS_AI_FIRST=1 through the armed scrub"
    )
    ap.add_argument("--timeout", type=float, default=180.0)
    args = ap.parse_args(argv)
    companies = [c.strip() for c in (args.companies or "").split(",") if c.strip()]
    companies = companies or list(fs.COMPANIES)
    unknown = [c for c in companies if c not in fs.COMPANIES]
    if unknown:
        print(f"foreign_armed: unknown company {unknown}; choose from {list(fs.COMPANIES)}")
        return EXIT_CONFIG
    return run_fde(companies, args)


if __name__ == "__main__":
    raise SystemExit(main())
