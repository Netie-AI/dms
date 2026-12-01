"""FDE-ONBOARD-01 (dms#541): one command takes a customer's files into a Space
and has the model draft its ontology. A steward confirms; this never does.

    DMS_FDE_KIT=1 DMS_API_BASE=http://127.0.0.1:8090 DMS_SERVICE_BEARER=... \\
        python scripts/fde/onboard.py --source ./customer_files --space <space id> \\
        --out ./onboard-pack [--advice]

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

Exit codes: 0 proposed, 2 refused (reason printed), 3 a needed flag is off,
4 usage or setup error. No secret is written to the pack.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

SUFFIXES = (".csv", ".xlsx", ".xls")
_MIME = {
    ".csv": "text/csv",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
}


def _client(base: str, bearer: str) -> Any:
    import httpx

    return httpx.Client(base_url=base, headers={"authorization": f"Bearer {bearer}"}, timeout=120.0)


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
    _write_json(
        out / "manifest.json",
        {
            "space_id": space_id,
            "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in written},
        },
    )
    if proposal.get("status") != "proposed":
        print(f"proposal {proposal.get('status')}: {proposal.get('reason', '')}", file=sys.stderr)
        return 2
    print(
        f"proposed version {proposal['version_id']}: {len(proposal.get('items') or [])} items, "
        f"{len(proposal.get('dropped') or [])} dropped. Review {review}"
    )
    return 0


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
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, *, client: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--space", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--advice", action="store_true")
    args = parser.parse_args(argv)
    if os.environ.get("DMS_FDE_KIT", "").strip() != "1":
        print("DMS_FDE_KIT is off (only the digit 1 turns the field kit on)", file=sys.stderr)
        return 3
    if not args.source.is_dir():
        print(f"--source is not a directory: {args.source}", file=sys.stderr)
        return 4
    if client is None:
        base = os.environ.get("DMS_API_BASE", "").strip().rstrip("/")
        bearer = os.environ.get("DMS_SERVICE_BEARER", "")
        if not base or not bearer:
            print("set DMS_API_BASE and DMS_SERVICE_BEARER", file=sys.stderr)
            return 4
        client = _client(base, bearer)
    return run(
        source=args.source,
        space_id=str(args.space).strip(),
        out=args.out,
        advice=args.advice,
        client=client,
    )


if __name__ == "__main__":
    raise SystemExit(main())
