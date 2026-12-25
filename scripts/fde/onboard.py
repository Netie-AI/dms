"""FDE-ONBOARD-01 (dms#541): one command takes a customer's files into a Space
and has the model draft its ontology. A steward confirms; this never does.

    DMS_FDE_KIT=1 DMS_API_BASE=http://127.0.0.1:8090 DMS_SERVICE_BEARER=... \\
        python scripts/fde/onboard.py --source ./customer_files --space <space id> \\
        --out ./onboard-pack [--advice]
    python scripts/fde/onboard.py --space <space id> --out ./onboard-pack \\
        --confirm-pack <sha256> [--only ontology,questions,values] [--measure]

Steps, each through the gated DMS API (no direct store or lake write):

1. Ingest every ``.csv``, ``.xlsx`` and ``.xls`` in ``--source`` into the
   existing Space (``POST /v1/studio/ingest-batch``). The CLI never creates a
   Space: an unknown id is refused by the route.
2. The model drafts the ontology (``POST /v1/ontology/data/propose``, needs
   ``DMS_ONTO_PROPOSE_AI=1`` on the server). DMS checks every drafted item on
   the data and stores survivors ``proposed``. What reaches the model is names,
   types and counts, plus masked samples only when the server sets
   ``DMS_ONTO_PROPOSE_SAMPLES=1``.
3. ``--advice`` asks for next steps (``GET /v1/ontology/advice``, needs
   ``DMS_FDE_ADVISOR=1``).
4. Writes ``proposal.json``, ``advice.json`` (if asked), ``REVIEW.md`` (every
   item with its evidence, every dropped draft with its reason, and the exact
   steward step) and ``manifest.json`` (sha256 of each file).

With ``DMS_FDE_ONBOARD=1`` on the server, the first command ingests and sends
nothing: it writes ``send_manifest.json`` (the exact request bodies), prints
every table and column name and the sha256, and exits 2. The second command,
after a person has read it, has the server send only those bodies
(``POST /v1/spaces/{id}/onboard/{step}``). It does not ingest again. It writes
``proposal.json``, ``questions.json`` and ``values.json`` for the steps that ran.
``--measure`` then asks each kept question through ``POST /v1/chat/ask`` and
writes totals only to ``measure.json``. The command never approves.

Exit codes: 0 done, 2 waiting for confirmation, refused or measure incomplete
(reason printed), 3 a needed flag is off, 4 usage, setup or HTTP error. No
secret is written to the pack.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

SUFFIXES = (".csv", ".xlsx", ".xls")
_MIME = {
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}
STEPS = ("ontology", "questions", "values")
OUTCOMES = (
    "agrees",
    "abstained",
    "disagrees",
    "not_comparable",
    "invalid_envelope",
    "demo_fallback",
    "http_error",
)


def _client(base: str, bearer: str, timeout: float = 120.0) -> Any:
    import httpx

    return httpx.Client(
        base_url=base, headers={"authorization": f"Bearer {bearer}"}, timeout=timeout
    )


def run(
    *,
    source: Path,
    space_id: str,
    out: Path,
    advice: bool,
    client: Any,
) -> int:
    files = sorted(p for p in source.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES)
    if not files:
        print(f"no {', '.join(SUFFIXES)} files in {source}", file=sys.stderr)
        return 4
    handles = [p.open("rb") for p in files]
    try:
        got = client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": space_id},
            files=[
                ("files", (p.name, h, _MIME[p.suffix.lower()]))
                for p, h in zip(files, handles, strict=True)
            ],
        )
    finally:
        for h in handles:
            h.close()
    if got.status_code != 200:
        print(f"ingest refused: HTTP {got.status_code} {_detail(got)}", file=sys.stderr)
        return 4
    ingested = got.json()
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    if res.status_code == 404:
        print("DMS_ONTO_PROPOSE_AI is off on the server", file=sys.stderr)
        return 3
    if res.status_code != 200:
        print(f"propose refused: HTTP {res.status_code} {_detail(res)}", file=sys.stderr)
        return 4
    proposal = res.json()
    if proposal.get("reason") == "pack_not_confirmed":
        return _show_manifest(client, space_id, out)
    out.mkdir(parents=True, exist_ok=True)
    written = [_write_json(out / "proposal.json", proposal)]
    advised: dict[str, Any] | None = None
    if advice:
        adv = client.get("/v1/ontology/advice", params={"space_id": space_id})
        if adv.status_code == 200:
            advised = adv.json()
            written.append(_write_json(out / "advice.json", advised))
        else:
            print(f"advice unavailable: HTTP {adv.status_code} {_detail(adv)}", file=sys.stderr)
    review = out / "REVIEW.md"
    review.write_text(
        _review(space_id, ingested, proposal, advised), encoding="utf-8", newline="\n"
    )
    written.append(review)
    _write_manifest(out, space_id, written)
    if proposal.get("status") != "proposed":
        print(f"proposal {proposal.get('status')}: {proposal.get('reason', '')}", file=sys.stderr)
        return 2
    print(
        f"proposed version {proposal['version_id']}: {len(proposal.get('items') or [])} items, "
        f"{len(proposal.get('dropped') or [])} dropped. Review {review}"
    )
    return 0


def _show_manifest(client: Any, space_id: str, out: Path) -> int:
    """Print what would be sent and the digest a person confirms. Sends nothing."""
    res = client.get(f"/v1/spaces/{space_id}/onboard/manifest")
    if res.status_code != 200:
        print(f"manifest refused: HTTP {res.status_code} {_detail(res)}", file=sys.stderr)
        return 2 if res.status_code == 409 else 4
    reply = res.json()
    doc = reply["manifest"]
    # the server hashes these bytes, so `sha256sum send_manifest.json` is the digest
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )
    digest = hashlib.sha256(raw).hexdigest()
    out.mkdir(parents=True, exist_ok=True)
    path = out / "send_manifest.json"
    path.write_bytes(raw)
    if digest != reply["sha256"]:
        print(f"{path} does not hash to the server's sha256. Do not confirm it.", file=sys.stderr)
        return 4
    context = json.loads(doc["sends"][0]["body"]["messages"][1]["content"])
    print("Nothing was sent to a model. These tables and columns would be:")
    for table in context["tables"]:
        print(f"  {table['table']}: {', '.join(c['name'] for c in table['columns'])}")
    for step in STEPS:
        sends = sum(1 for s in doc["sends"] if s["step"] == step)
        if sends:
            print(f"at most this many sends, {step}: {sends}")
    for step, why in doc["skipped"].items():
        print(f"skipped, {step}: {why}")
    for line in doc["not_covered"]:
        print(f"not covered: {line}")
    print(f"Read every body in {path}")
    print(f"sha256 {digest}")
    command = ["python", "scripts/fde/onboard.py", "--space", space_id, "--out", str(out)]
    print("To send exactly this:\n  " + shlex.join([*command, "--confirm-pack", digest]))
    return 2


def _confirmed(
    client: Any,
    *,
    space_id: str,
    out: Path,
    digest: str,
    only: list[str],
    measure: bool,
) -> int:
    replies: dict[str, dict[str, Any]] = {}
    code = 0
    for step in (s for s in STEPS if s in only):
        try:
            res = client.post(
                f"/v1/spaces/{space_id}/onboard/{step}", json={"confirmed_sha256": digest}
            )
            status, detail = res.status_code, _detail(res)
        except Exception as exc:  # a timeout must not lose the files of earlier steps
            status, detail = 0, type(exc).__name__
        if status == 200:
            replies[step] = res.json()
            continue
        if status == 404 and not replies:
            print("DMS_FDE_ONBOARD is off on the server", file=sys.stderr)
            return 3
        print(f"{step} refused: HTTP {status} {detail}", file=sys.stderr)
        if detail == "pack_changed":
            code = _show_manifest(client, space_id, out)
        else:
            code = 2 if status == 409 else 4
        break
    if not replies:
        return code

    out.mkdir(parents=True, exist_ok=True)
    written = []
    questions = replies.get("questions")
    measured = None
    if measure and questions is not None:
        measured = _measure(client, space_id, questions)
    if "ontology" in replies:
        written.append(_write_json(out / "proposal.json", replies["ontology"]))
    if questions is not None:
        # rows stay in memory: they are what --measure compares against
        items = [{k: v for k, v in i.items() if k != "rows"} for i in questions["items"]]
        written.append(_write_json(out / "questions.json", {**questions, "items": items}))
    if "values" in replies:
        written.append(_write_json(out / "values.json", replies["values"]))
    if measured is not None:
        written.append(_write_json(out / "measure.json", measured))
    review = out / "REVIEW.md"
    review.write_text(
        _review(
            space_id,
            {"ingested": "none in this run"},
            replies.get("ontology") or {"status": "not run this time"},
            None,
            {**replies, "measure": measured},
        ),
        encoding="utf-8",
        newline="\n",
    )
    written.append(review)
    if (out / "send_manifest.json").is_file():
        written.append(out / "send_manifest.json")
    _write_manifest(out, space_id, written)

    for step, reply in replies.items():
        line = f"{step}: {reply.get('status')} {reply.get('reason', '')}".rstrip()
        if reply.get("status") == "proposed":
            print(f"{line}, {len(reply.get('items') or [])} items")
            continue
        print(line, file=sys.stderr)
        # no value to map is a normal end of the values step
        if step == "values" and (
            reply.get("status") == "off" or reply.get("reason") == "nothing_survived_checks"
        ):
            continue
        code = code or 2
    if measured is not None:
        print(_measure_line(measured))
        if measured["http_error"] or measured["invalid_envelope"] or measured["demo_fallback"]:
            print("measure_incomplete: see measure.json", file=sys.stderr)
            code = code or 2
    print(f"Review {review}")
    return code


def _eval_pack() -> Any:
    name = "fde_eval_pack"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, Path(__file__).with_name("eval_pack.py")
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # its dataclasses look the module up here
        spec.loader.exec_module(module)
    return sys.modules[name]


def _measure(client: Any, space_id: str, questions: dict[str, Any]) -> dict[str, Any]:
    """Ask each pending question once and count. Totals only: no per-question result."""
    kept = {item["id"]: item for item in questions.get("items") or []}
    counts = dict.fromkeys(OUTCOMES, 0)
    for item in kept.values():
        counts[_outcome(client, space_id, item)] += 1
    drafted = int(questions.get("drafted") or 0)
    return {
        "reference": "proposed_sql_unreviewed",
        "truth": "none_until_a_steward_approves",
        "correct": None,
        "wrong": None,
        "drafted": drafted,
        "dropped": drafted - len(kept),
        "asked": len(kept),
        **counts,
    }


def _outcome(client: Any, space_id: str, item: dict[str, Any]) -> str:
    try:
        # no session_id, so one turn cannot help the next
        res = client.post("/v1/chat/ask", json={"question": item["question"], "space_id": space_id})
        env = res.json() if res.status_code == 200 else None
    except Exception:
        env = None
    if not isinstance(env, dict) or not env.get("badge"):
        return "http_error"
    if env.get("demo_fallback_used") or env.get("ask_mode") == "demo":
        return "demo_fallback"
    if _eval_pack().envelope_problem(env) is not None:
        return "invalid_envelope"
    # envelope_problem put the repo packages on the import path
    from dms_core.pii import is_mask_token
    from dms_executor.space_bench import grade_answer

    outcome = grade_answer(env, item["rows"], item["sql"])["outcome"]
    if outcome == "correct":
        return "agrees"
    if outcome != "WRONG":
        return "abstained"
    masked = any(is_mask_token(v) for row in env.get("rows") or [] for v in row.values())
    return "not_comparable" if masked else "disagrees"


def _measure_line(measured: dict[str, Any]) -> str:
    return (
        f"{measured['agrees']} of {measured['asked']} agree with a proposal no steward has "
        "reviewed. This is not accuracy."
    )


def _write_manifest(out: Path, space_id: str, written: list[Path]) -> None:
    _write_json(
        out / "manifest.json",
        {
            "space_id": space_id,
            "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in written},
        },
    )


def _detail(res: Any) -> str:
    try:
        body = res.json()
    except Exception:
        return ""
    return str(body.get("detail") or "") if isinstance(body, dict) else ""


def _write_json(path: Path, value: Any) -> Path:
    path.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8", newline="\n")
    return path


def _review(
    space_id: str,
    ingested: dict[str, Any],
    proposal: dict[str, Any],
    advised: dict[str, Any] | None,
    onboard: dict[str, Any] | None = None,
) -> str:
    lines = [
        f"# Onboarding review: Space {space_id}",
        "",
        f"Files ingested: {ingested.get('ingested', '?')}.",
        f"Proposal: {proposal.get('status')} {proposal.get('reason', '')}".rstrip(),
        "",
        "Nothing below is used in an answer until a steward approves it.",
        "",
        "## Proposed",
        "",
        "| kind | name | evidence |",
        "|---|---|---|",
    ]
    for item in proposal.get("items") or []:
        payload = item.get("payload") or {}
        label = payload.get("label") or ""
        name = f"{payload.get('name', '')} ({label})" if label else payload.get("name", "")
        evidence = json.dumps(payload.get("evidence") or {}, sort_keys=True)
        lines.append(f"| {item.get('kind')} | {name} | `{evidence}` |")
    lines += ["", "## Dropped by the data checks", "", "| kind | draft | reason |", "|---|---|---|"]
    for d in proposal.get("dropped") or []:
        lines.append(f"| {d.get('kind')} | {d.get('item')} | {d.get('reason')} |")
    version = proposal.get("version_id")
    if version:
        lines += [
            "",
            "## Steward step",
            "",
            "Reject any item you do not want: `POST /v1/ontology/data/items/<id>/revoke`.",
            f"Then confirm the rest: `POST /v1/ontology/data/versions/{version}/approve`.",
        ]
    if advised is not None:
        lines += ["", "## Next steps (model advice, each cites a measured fact)", ""]
        for a in advised.get("actions") or []:
            lines.append(f"- {a.get('title')} ({', '.join(a.get('evidence') or [])})")
        if not advised.get("actions"):
            lines.append(f"- none ({advised.get('status')} {advised.get('reason', '')})".rstrip())
    if onboard is not None:
        lines += _onboard_lines(space_id, onboard)
    return "\n".join(lines) + "\n"


def _onboard_lines(space_id: str, onboard: dict[str, Any]) -> list[str]:
    questions = onboard.get("questions")
    values = onboard.get("values")
    lines: list[str] = []
    if questions is not None:
        head = f"{questions.get('status')} {questions.get('reason', '')}".rstrip()
        lines += ["", "## Questions waiting for a steward", "", f"Step: {head}."]
        for item in questions.get("items") or []:
            route = f"/v1/spaces/{space_id}/onboard/questions/{item['id']}/decision"
            lines += [
                "",
                f"### {item['id']}",
                "",
                " ".join(str(item["question"]).split()),
                "",
                "```sql",
                str(item["sql"]),
                "```",
                "",
                f'Decide: `POST {route}` with `{{"decision": "approve"}}` or '
                '`{"decision": "revoke"}`.',
            ]
    if values is not None:
        head = f"{values.get('status')} {values.get('reason', '')}".rstrip()
        lines += ["", "## Value mappings waiting for a steward", "", f"Step: {head}.", ""]
        for item in values.get("items") or []:
            lines.append(
                f"- {item['note_id']}: {item['table']}.{item['column']}, "
                f"{item['spellings']} spellings"
            )
        lines += [
            "",
            f"Read the values with `GET /v1/studio/knowledge?space_id={space_id}`, approve "
            "with `POST /v1/studio/knowledge/{note_id}/approve`.",
        ]
    lines += ["", "## Dropped onboarding drafts", "", "| step | code | count |", "|---|---|---|"]
    for step, reply in (("questions", questions), ("values", values)):
        for code, n in sorted(((reply or {}).get("dropped") or {}).items()):
            lines.append(f"| {step} | {code} | {n} |")
    lines += [
        "",
        "`unverified_join` drops need links first: approve the ontology draft, then run again "
        "with `--only questions`.",
        "",
        "## Before an approval changes anything",
        "",
        "- An approved question is used only while `DMS_SEMANTIC_IMPORT=1`, and only as an "
        "example for the model, never as a stored answer.",
        "- An approved note is used only while `DMS_SPACE_KNOWLEDGE=1`. It holds real cell "
        "values and is sent to the model on later asks.",
    ]
    if onboard.get("measure") is not None:
        lines += ["", "## Measure", "", _measure_line(onboard["measure"])]
    return lines


def main(argv: list[str] | None = None, *, client: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path)
    parser.add_argument("--space", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--advice", action="store_true")
    parser.add_argument("--confirm-pack", metavar="SHA256")
    parser.add_argument("--only", help="with --confirm-pack: ontology,questions,values")
    parser.add_argument("--measure", action="store_true")
    args = parser.parse_args(argv)
    confirmed = args.confirm_pack is not None
    if not confirmed and args.source is None:
        parser.error("the following arguments are required: --source")
    if os.environ.get("DMS_FDE_KIT", "").strip() != "1":
        print("DMS_FDE_KIT is off (only the digit 1 turns the field kit on)", file=sys.stderr)
        return 3
    only = list(STEPS) if args.only is None else [s.strip() for s in args.only.split(",")]
    usage = ""
    if not confirmed and (args.only is not None or args.measure):
        usage = "--only and --measure need --confirm-pack"
    elif not set(only) <= set(STEPS):
        usage = f"--only takes a comma list of {', '.join(STEPS)}"
    elif args.measure and "questions" not in only:
        usage = "--measure needs the questions step"
    elif confirmed and args.advice:
        usage = "--advice is not in the manifest: run it without --confirm-pack"
    if usage:
        print(usage, file=sys.stderr)
        return 4
    if not confirmed and not args.source.is_dir():
        print(f"--source is not a directory: {args.source}", file=sys.stderr)
        return 4
    if client is None:
        base = os.environ.get("DMS_API_BASE", "").strip().rstrip("/")
        bearer = os.environ.get("DMS_SERVICE_BEARER", "")
        if not base or not bearer:
            print("set DMS_API_BASE and DMS_SERVICE_BEARER", file=sys.stderr)
            return 4
        client = _client(base, bearer, timeout=900.0 if confirmed else 120.0)
    space_id = str(args.space).strip()
    if confirmed:
        return _confirmed(
            client,
            space_id=space_id,
            out=args.out,
            digest=args.confirm_pack,
            only=only,
            measure=args.measure,
        )
    return run(
        source=args.source,
        space_id=space_id,
        out=args.out,
        advice=args.advice,
        client=client,
    )


if __name__ == "__main__":
    raise SystemExit(main())
