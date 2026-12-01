"""FEEDBACK-LEARN-01 (dms#652): eval leakage on vs off, from the stored examples.

For every question in an eval pack, list what the verified-question store would
hand that ask, once with leakage on (nothing excluded) and once with the pack
excluded. A leak is a stored example whose own question is in the pack: an
exact replay of it, or a few-shot example carrying its SQL.

    python scripts/feedback_leakage_report.py --pack tests/fixtures/curated_ceo/questions.yaml \
        --warehouse data/dms_demo.duckdb --write-hashes eval_hashes.txt --out leakage.json

The scored run sets ``DMS_FEEDBACK_LEARN=1`` and
``DMS_EVAL_QUESTION_HASHES_FILE=<the --write-hashes file>``, so it runs with
exclusion. Calls no model and no Cortex; reads the lake only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def pack_questions(path: Path) -> list[dict[str, str | None]]:
    """Every ``question`` in a YAML or JSON pack, with its Space id when given."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        data: Any = yaml.safe_load(text)
    else:
        data = json.loads(text)
    spaces = data.get("spaces") if isinstance(data, dict) else None
    spaces = spaces if isinstance(spaces, dict) else {}
    out: list[dict[str, str | None]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            asked = node.get("question")
            if isinstance(asked, str) and asked.strip():
                space = node.get("space") or node.get("space_id")
                sid = spaces.get(space, space) if isinstance(space, str) else None
                out.append({"question": asked.strip(), "space_id": sid})
            for value in node.values():
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return out


def _seen(item: dict[str, str | None], warehouse: Path, pack: frozenset[str]) -> dict[str, Any]:
    from dms_executor.demo_warehouse import SERVING_DIALECT
    from dms_executor.feedback_learn import question_hash
    from dms_executor.verified_queries import lookup_verified_query, retrieve_verified_examples

    question = str(item["question"])
    space_id = item.get("space_id")
    examples = retrieve_verified_examples(
        question,
        space_id=space_id,
        warehouse=warehouse,
        force=True,
        seed=False,
        dialect=SERVING_DIALECT,
    )
    leaked = [ex["question"] for ex in examples if question_hash(ex["question"]) in pack]
    replay = lookup_verified_query(
        question, space_id=space_id, warehouse=warehouse, dialect=SERVING_DIALECT
    )
    return {
        "examples": len(examples),
        "leaked_examples": leaked,
        "replay": bool(replay),
    }


def leakage_report(pack_path: Path, warehouse: Path) -> dict[str, Any]:
    from dms_executor.feedback_learn import LEARN_ENV, eval_exclusion, question_hash

    items = pack_questions(pack_path)
    hashes = frozenset(question_hash(str(item["question"])) for item in items)
    previous = os.environ.get(LEARN_ENV)
    os.environ[LEARN_ENV] = "1"
    try:
        per: list[dict[str, Any]] = []
        for item in items:
            with eval_exclusion(()):
                on = _seen(item, warehouse, hashes)
            with eval_exclusion(hashes):
                off = _seen(item, warehouse, hashes)
            per.append({"question": item["question"], "leakage_on": on, "leakage_off": off})
    finally:
        if previous is None:
            os.environ.pop(LEARN_ENV, None)
        else:
            os.environ[LEARN_ENV] = previous

    def totals(arm: str) -> dict[str, int]:
        return {
            "questions_with_leak": sum(
                1 for row in per if row[arm]["leaked_examples"] or row[arm]["replay"]
            ),
            "leaked_examples": sum(len(row[arm]["leaked_examples"]) for row in per),
            "replays": sum(1 for row in per if row[arm]["replay"]),
        }

    return {
        "pack": str(pack_path),
        "questions": len(per),
        "leakage_on": totals("leakage_on"),
        "leakage_off": totals("leakage_off"),
        "scored_run_uses": "leakage_off",
        "per_question": per,
        "hashes": sorted(hashes),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--warehouse", type=Path, required=True)
    parser.add_argument("--write-hashes", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    report = leakage_report(args.pack, args.warehouse)
    if args.write_hashes is not None:
        args.write_hashes.write_text("\n".join(report["hashes"]) + "\n", encoding="utf-8")
    body = {k: v for k, v in report.items() if k != "hashes"}
    if args.out is not None:
        args.out.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    on, off = report["leakage_on"], report["leakage_off"]
    print(
        f"questions {report['questions']}  "
        f"leakage on: {on['questions_with_leak']} with a leak ({on['replays']} replays, "
        f"{on['leaked_examples']} examples)  "
        f"leakage off: {off['questions_with_leak']} with a leak  scored run: leakage off"
    )
    return 1 if off["questions_with_leak"] else 0


if __name__ == "__main__":
    sys.exit(main())
