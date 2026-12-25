"""K8 inspect: re-run the install checks against a running DMS.

    DMS_FDE_KIT=1 python scripts/fde/kit.py inspect --engagement acme/

Read-only. One ``GET {DMS}/health``. DMS probes Cortex and OpenVault itself,
so this kit sees what the product sees, not what the laptop can reach.

The DMS base URL is read from the env var named by ``inspect.dms_url_env`` in
engagement.yaml (default ``DMS_API_BASE``). Unset is SKIPPED, never PASS.

``upgrade --phase verify`` calls ``run(ctx)`` and needs every check to PASS
(K9.10). ``ctx`` only has to carry ``engagement_dir``.

The verb is ``inspect``; the file is ``inspection.py``. A file named
``inspect.py`` in this folder would replace the standard library ``inspect``
for every kit here that runs as a script.
"""

from __future__ import annotations

import os
import sys

_FDE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _FDE not in sys.path:
    sys.path.insert(0, _FDE)

import argparse  # noqa: E402
from collections.abc import Callable  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import report  # noqa: E402

KIT, STAGE = "inspect", "K8"
SOURCE = "scripts/fde/kits/inspection.py"
FLAG = "DMS_FDE_KIT"
CONTRACT_MIN, CONTRACT_MAX_MAJOR = (1, 2, 0), 2

# (id, title, severity). ``kit.py list`` prints these.
CATALOGUE: tuple[tuple[str, str, str], ...] = (
    ("K8.01", "DMS answers /health", "critical"),
    ("K8.02", "Control plane is persistent Postgres", "critical"),
    ("K8.03", "Cortex reachable with contract routes and JWKS", "critical"),
    ("K8.04", "Cortex contract inside >=1.2.0,<2", "high"),
    ("K8.05", "OpenVault reachable and serving signing keys", "critical"),
    ("K8.06", "Demo fallback is off", "critical"),
)
_SEVERITY = {cid: sev for cid, _title, sev in CATALOGUE}
_TITLE = {cid: title for cid, title, _sev in CATALOGUE}

# (url, headers, timeout) -> (status code, JSON body or None). 0 means no answer.
Getter = Callable[[str, dict[str, str], float], tuple[int, Any]]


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


def http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, Any]:
    import httpx

    try:
        resp = httpx.get(url, headers=headers, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": type(exc).__name__}
    try:
        body = resp.json()
    except ValueError:
        body = None
    return resp.status_code, body


def _engagement(ctx: Any) -> dict[str, Any]:
    data = getattr(ctx, "engagement", None)
    if isinstance(data, dict):
        return data
    from kits.engage import load

    _directory, loaded = load(Path(ctx.engagement_dir))
    return loaded


def _section(data: dict[str, Any]) -> dict[str, Any]:
    raw = data.get(KIT)
    return raw if isinstance(raw, dict) else {}


def _env_name(section: dict[str, Any], key: str, default: str) -> str:
    name = section.get(key)
    return name if isinstance(name, str) and name.isidentifier() else default


def _version(text: Any) -> tuple[int, ...] | None:
    parts = str(text or "").strip().split(".")
    try:
        nums = tuple(int(p) for p in parts[:3])
    except ValueError:
        return None
    return nums if len(nums) == 3 else None


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def checks_from_health(status: int, body: Any) -> list[dict[str, Any]]:
    """The six K8 checks from one /health answer. Pure, so tests feed bodies."""
    if status != 200 or not isinstance(body, dict):
        reason = body.get("error") if isinstance(body, dict) and status == 0 else None
        evidence = {"status_code": status}
        if reason:
            evidence["error"] = reason
        first = _check(
            "K8.01",
            "FAIL",
            evidence,
            "DMS did not answer /health with JSON. Start the backend, then rerun. "
            "The other checks read that answer, so they did not run.",
        )
        rest = [
            _check(cid, "SKIPPED", {"reason": "no /health answer"}) for cid, _t, _s in CATALOGUE[1:]
        ]
        return [first, *rest]

    out = [_check("K8.01", "PASS", {"status": body.get("status"), "version": body.get("version")})]

    backend = body.get("backend")
    persistent = body.get("database_configured") is True
    if backend == "postgres" and persistent:
        out.append(_check("K8.02", "PASS", {"backend": backend}))
    else:
        db = _obj(body.get("database"))
        out.append(
            _check(
                "K8.02",
                "FAIL",
                {"backend": backend, "persistent": persistent, "url_set": db.get("url_set")},
                "The control plane is in process memory, so Spaces, grants and audit "
                "rows are lost on restart. Set DATABASE_URL to the dms role and restart.",
            )
        )

    deps = _obj(body.get("dependencies"))
    cortex = _obj(deps.get("cortex"))
    jwks = _obj(cortex.get("jwks_refresh"))
    if cortex.get("ok") is True:
        out.append(_check("K8.03", "PASS", {"contract_routes": cortex.get("contract_routes")}))
    else:
        out.append(
            _check(
                "K8.03",
                "FAIL",
                {
                    "reachable": cortex.get("status_code"),
                    "contract_routes": cortex.get("contract_routes"),
                    "jwks_refresh": jwks.get("ok"),
                },
                "DMS cannot use Cortex. Check CORTEX_URL, that Cortex serves "
                "/v1/contract/*, and that its JWKS refresh answers.",
            )
        )

    contract = body.get("contract")
    got = _version(contract)
    if got is not None and got >= CONTRACT_MIN and got[0] < CONTRACT_MAX_MAJOR:
        out.append(_check("K8.04", "PASS", {"contract": contract}))
    else:
        out.append(
            _check(
                "K8.04",
                "FAIL",
                {"contract": contract},
                "DMS pins cortex-contract>=1.2.0,<2. Install a wheel inside that range "
                "and set the contract version DMS reports.",
            )
        )

    ov = _obj(deps.get("openvault"))
    trust = _obj(ov.get("trust"))
    keys = trust.get("key_count")
    keys_ok = isinstance(keys, int) and not isinstance(keys, bool) and keys > 0
    if ov.get("ok") is True and trust.get("jwks_ok") is True and keys_ok:
        out.append(_check("K8.05", "PASS", {"key_count": keys}))
    else:
        out.append(
            _check(
                "K8.05",
                "FAIL",
                {"reachable": ov.get("ok"), "jwks_ok": trust.get("jwks_ok"), "key_count": keys},
                "DMS cannot reach OpenVault or OpenVault serves no signing keys. "
                "Unseal the vault and check OPENVAULT_URL. This kit does not touch keys.",
            )
        )

    fallback = body.get("demo_fallback")
    if fallback is False:
        out.append(_check("K8.06", "PASS", {"demo_fallback": False}))
    else:
        out.append(
            _check(
                "K8.06",
                "FAIL",
                {"demo_fallback": fallback},
                "Set DMS_DEMO_FALLBACK=0. A customer install must not answer with demo "
                "numbers (CLAUDE.md hard rule 11).",
            )
        )
    return out


def run(ctx: Any, *, get: Getter | None = None) -> dict[str, Any]:
    """One inspect report. Writes nothing; ``main`` writes the run folder."""
    data = _engagement(ctx)
    section = _section(data)
    name = str(data.get("name") or Path(ctx.engagement_dir).name)
    doc = report.new_report(
        kit=KIT,
        stage=STAGE,
        engagement=name,
        tenant_id=str(data.get("tenant_id") or ""),
        flags={FLAG: "1" if os.environ.get(FLAG) == "1" else "off"},
    )
    url_env = _env_name(section, "dms_url_env", "DMS_API_BASE")
    base = str(os.environ.get(url_env) or "").strip().rstrip("/")
    if not base:
        for cid, _t, _s in CATALOGUE:
            report.add_check(
                doc,
                _check(
                    cid,
                    "SKIPPED",
                    {"reason": f"{url_env} unset"},
                    f"Set {url_env} to the DMS API base URL. A skipped inspect is not PASS.",
                ),
            )
        return report.finish(doc)
    headers: dict[str, str] = {}
    token = os.environ.get(_env_name(section, "token_env", "DMS_API_TOKEN")) or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"
    timeout = section.get("timeout_s")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        timeout = 10.0
    status, body = (get or http_get)(f"{base}/health", headers, float(timeout))
    for check in checks_from_health(status, body):
        report.add_check(doc, check)
    doc["metrics"] = {"checks": len(doc["checks"])}
    return report.finish(doc)


def _secrets(data: dict[str, Any]) -> list[str]:
    name = _env_name(_section(data), "token_env", "DMS_API_TOKEN")
    value = os.environ.get(name) or ""
    return [value] if value else []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="fde-inspect", description="K8 install checks")
    ap.add_argument("--engagement", required=True)
    args = ap.parse_args(argv)
    if os.environ.get(FLAG) != "1":
        print("fde_kit_disabled", file=sys.stderr)
        return 2
    from kits.engage import EngageError, load

    try:
        directory, data = load(Path(args.engagement))
    except EngageError as exc:
        print(exc.code, file=sys.stderr)
        return 2
    doc = run(_Ctx(directory, data))
    run_dir = _run_dir(directory)
    secrets = _secrets(data)
    report.write_report(run_dir, doc, secrets)
    report.scrub_tree(run_dir, secrets)
    print(f"[{doc['status']}] {run_dir}")
    return _exit(doc["status"])


class _Ctx:
    def __init__(self, engagement_dir: Path, engagement: dict[str, Any]) -> None:
        self.engagement_dir = engagement_dir
        self.engagement = engagement


def _run_dir(directory: Path) -> Path:
    from datetime import UTC, datetime

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dest = directory / "runs" / f"{stamp}-{KIT}"
    suffix = 2
    while dest.exists():
        dest = directory / "runs" / f"{stamp}-{KIT}-{suffix}"
        suffix += 1
    return dest


def _exit(status: str) -> int:
    return {"PASS": 0, "BLOCKED": 3}.get(status, 1)


if __name__ == "__main__":
    raise SystemExit(main())
