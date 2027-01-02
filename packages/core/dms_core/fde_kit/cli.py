"""CLI for the 20-day FDE deployment kit.

python -m dms_core.fde_kit run --engagement engagement.yaml --out out/ [--stage NAME]
python -m dms_core.fde_kit report --out out/

Exit codes: 0 ok, 2 flag off, 3 input invalid, 4 stage failed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from dms_core.fde_kit.drill import run_drill
from dms_core.fde_kit.flag import FdeKitDisabled, require_enabled
from dms_core.fde_kit.harness import Harness, build_harness
from dms_core.fde_kit.inventory import run_inventory
from dms_core.fde_kit.profile import run_profile
from dms_core.fde_kit.readiness import run_readiness
from dms_core.fde_kit.report import run_report
from dms_core.fde_kit.stages import (
    EXIT_DISABLED,
    EXIT_INPUT,
    EXIT_OK,
    EXIT_STAGE,
    FdeKitError,
    FdeKitInputError,
    dump_json,
    load_engagement,
    read_json,
    stages_to_run,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m dms_core.fde_kit")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run one stage or the full 20-day kit")
    run.add_argument("--engagement", required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--stage", default="", help="inventory|profile|readiness|drill|report")
    report = sub.add_parser("report", help="rebuild the go-live report from --out")
    report.add_argument("--out", required=True)
    report.add_argument("--engagement", default="")
    return parser


def _load_prior(out_dir: Path, name: str) -> dict[str, Any]:
    data = read_json(out_dir / f"{name}.json")
    if not isinstance(data, dict):
        raise FdeKitInputError("fde_kit_prior_missing")
    return data


def _failed(artifact: dict[str, Any]) -> bool:
    return str(artifact.get("status") or "") in {"FAIL", "BLOCKED"}


def run_kit(
    engagement_path: Path,
    out_dir: Path,
    *,
    stage: str = "",
    harness: Harness | None = None,
) -> tuple[int, dict[str, dict[str, Any]]]:
    require_enabled()
    wanted = stages_to_run(stage or None)
    engagement, base, secrets = load_engagement(engagement_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    dump_json(
        out_dir / "kit_state.json",
        {"engagement": str(engagement_path.resolve()), "base": str(base)},
        secrets,
    )
    engine = harness or build_harness(engagement)
    artifacts: dict[str, dict[str, Any]] = {}

    def prior(name: str) -> dict[str, Any]:
        if name in artifacts:
            return artifacts[name]
        return _load_prior(out_dir, name)

    if "inventory" in wanted:
        artifacts["inventory"] = run_inventory(engagement, base=base)
        dump_json(out_dir / "inventory.json", artifacts["inventory"], secrets)
    if "profile" in wanted:
        artifacts["profile"] = run_profile(engagement, prior("inventory"), engine, base=base)
        dump_json(out_dir / "profile.json", artifacts["profile"], secrets)
    if "readiness" in wanted:
        artifacts["readiness"] = run_readiness(engagement, prior("inventory"), engine, base=base)
        dump_json(out_dir / "readiness.json", artifacts["readiness"], secrets)
    if "drill" in wanted:
        artifacts["drill"] = run_drill(engagement, base=base)
        dump_json(out_dir / "drill.json", artifacts["drill"], secrets)
    if "report" in wanted:
        for name in ("inventory", "profile", "readiness", "drill"):
            if name not in artifacts:
                artifacts[name] = prior(name)
        artifacts["report"] = run_report(
            engagement,
            artifacts,
            engine,
            base=base,
            secrets=secrets,
            out_dir=out_dir,
        )

    failed = any(_failed(item) for item in artifacts.values())
    return (EXIT_STAGE if failed else EXIT_OK, artifacts)


def cmd_report(out_dir: Path, engagement_path: Path | None, harness: Harness | None) -> int:
    require_enabled()
    path = engagement_path
    if path is None or not path.is_file():
        state = read_json(out_dir / "kit_state.json")
        if not isinstance(state, dict) or not state.get("engagement"):
            raise FdeKitInputError("fde_kit_engagement_missing")
        path = Path(str(state["engagement"]))
    return run_kit(path, out_dir, stage="report", harness=harness)[0]


def main(argv: list[str] | None = None) -> int:
    try:
        require_enabled()
    except FdeKitDisabled as exc:
        print(exc.code, file=sys.stderr)
        return EXIT_DISABLED
    args = _parser().parse_args(argv)
    if not args.command:
        print("fde_kit_input_invalid", file=sys.stderr)
        return EXIT_INPUT
    try:
        if args.command == "run":
            code, _ = run_kit(
                Path(args.engagement),
                Path(args.out),
                stage=str(args.stage or ""),
            )
            return code
        engagement = Path(args.engagement) if args.engagement else None
        if engagement is None:
            hint = Path(args.out) / "engagement.yaml"
            engagement = hint if hint.is_file() else None
        return cmd_report(Path(args.out), engagement, None)
    except FdeKitDisabled as exc:
        print(exc.code, file=sys.stderr)
        return EXIT_DISABLED
    except FdeKitInputError as exc:
        print(exc.code, file=sys.stderr)
        return EXIT_INPUT
    except FdeKitError as exc:
        print(exc.code, file=sys.stderr)
        return exc.exit_code
