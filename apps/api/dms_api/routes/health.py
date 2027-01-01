from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import psycopg
from anyio import CapacityLimiter, to_thread
from cortex_client.runtime_check import runtime_health_fields
from dms_core.control_plane.ready_flow import health_status
from dms_core.ov_chat import vault_locked
from fastapi import APIRouter

from dms_api.build_info import build_info
from dms_api.deps import SettingsDep, StoreBindingDep
from dms_api.wiring import engine_clock_fields, health_pack_fields, health_plain_prompts

router = APIRouter()

#: Fallback shown when OpenVault is offline and no root hint is available.
#: Kept as a module constant because a backslash inside f-string braces requires
#: Python 3.12 (PEP 701) and this package targets 3.11.
_OPENVAULT_DEFAULT_ROOT = "D:\\\\OpenVault"

# GEN-PATH-CLIMB-13: pack identity on the live host. #228 RISE_PASS was
# ontology_plan=39 on n=49 (17 frozen L0 + 4 climb-05/06 + 3 climb-07
# + 3 climb-08 + 3 climb-09 + 3 climb-10 + 3 climb-11 + 3 climb-12).
# Remaining unused Cortex leftover is parent-SQL of certified L0s via
# retrieve slots (how-many-SKUs-per-category / inventory-worth /
# freight-spend-per-destination). /health advertises the harness
# identity this SHA must score. Not a sixth port. Not COMPLETE. Do not
# reintroduce frozen n=26 / n=34 / n=37 / n=40 / n=43 / n=46 / n=49.
GEN_PATH_CLIMB: dict[str, Any] = {
    "ticket": "GEN-PATH-CLIMB-13",
    "issue": 231,
    "pack": "curated_ceo",
    "frozen_n": 26,
    "prior_n": 49,
    "n": 52,
    "rise_l0": [
        "cq_sku_count_by_category_per",
        "cq_stock_value_worth",
        "ops_freight_spend_destination",
    ],
}


def _probe(url: str, path: str = "/health", timeout: float = 1.2) -> dict[str, Any]:
    base = url.rstrip("/")
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(f"{base}{path}")
            return {
                "ok": r.status_code < 500 and r.status_code != 404,
                "status_code": r.status_code,
                "url": f"{base}{path}",
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200], "url": f"{base}{path}"}


def _probe_cortex_contract(base_url: str, timeout: float = 1.2) -> dict[str, Any]:
    """Detect stale Cortex that answers /health but lacks /v1/contract/* (submit 404)."""
    base = base_url.rstrip("/")
    features = _probe(base, "/health/features", timeout=timeout)
    if features.get("ok"):
        return {
            "ok": True,
            "contract_routes": True,
            "probe": features,
        }
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(
                f"{base}/v1/contract/submit",
                json={},
                headers={"Content-Type": "application/json"},
            )
            alive = r.status_code in {400, 401, 403, 422}
            return {
                "ok": alive,
                "contract_routes": alive,
                "status_code": r.status_code,
                "url": f"{base}/v1/contract/submit",
                "hint": (
                    None
                    if alive
                    else (
                        "Cortex /health is up but /v1/contract/submit returned "
                        f"{r.status_code}. Restart Cortex from current tree "
                        "(stale process often still serves legacy /dms/* only)."
                    )
                ),
            }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "contract_routes": False,
            "error": str(exc)[:200],
            "url": f"{base}/v1/contract/submit",
        }


def _probe_openvault_trust(base_url: str, timeout: float = 1.5) -> dict[str, Any]:
    """JWKS reachable + non-empty keys preferred; empty JWKS means no active intermediates."""
    base = base_url.rstrip("/")
    url = f"{base}/keys/jwks"
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.get(url)
            if r.status_code == 404:
                return {
                    "ok": False,
                    "jwks_ok": False,
                    "key_count": 0,
                    "url": url,
                    "hint": "OpenVault /keys/jwks missing — wrong OPENVAULT_URL or old OV build.",
                }
            if r.status_code >= 500:
                return {"ok": False, "jwks_ok": False, "status_code": r.status_code, "url": url}
            _is_json = r.headers.get("content-type", "").startswith("application/json")
            body = r.json() if _is_json else {}
            keys = body.get("keys") if isinstance(body, dict) else None
            count = len(keys) if isinstance(keys, list) else 0
            return {
                "ok": True,
                "jwks_ok": True,
                "key_count": count,
                "status_code": r.status_code,
                "url": url,
                "hint": (
                    None
                    if count > 0
                    else (
                        "JWKS is empty — DMS has not minted an intermediate yet, "
                        "or OPENVAULT_HOME differs across processes. "
                        "Use one OPENVAULT_HOME for every process, then restart OV and DMS."
                    )
                ),
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "jwks_ok": False, "error": str(exc)[:200], "url": url}


def _probe_cortex_jwks_refresh(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
    """Cold-path refresh endpoint — required after DMS mints a new int- kid."""
    base = base_url.rstrip("/")
    url = f"{base}/v1/contract/jwks/refresh"
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(url)
            if r.status_code == 404:
                return {
                    "ok": False,
                    "refresh_ok": False,
                    "status_code": 404,
                    "url": url,
                    "hint": (
                        "Cortex missing POST /v1/contract/jwks/refresh — restart from "
                        "the current Cortex tree so newly minted intermediates verify."
                    ),
                }
            if r.status_code >= 500:
                return {
                    "ok": False,
                    "refresh_ok": False,
                    "status_code": r.status_code,
                    "url": url,
                }
            body = r.json() if r.content else {}
            kids = body.get("kids") if isinstance(body, dict) else None
            return {
                "ok": True,
                "refresh_ok": bool(body.get("ok", True)) if isinstance(body, dict) else True,
                "key_count": len(kids) if isinstance(kids, list) else None,
                "status_code": r.status_code,
                "url": url,
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "refresh_ok": False, "error": str(exc)[:200], "url": url}


def _openvault_root_hint() -> str | None:
    for candidate in (
        os.environ.get("OPENVAULT_ROOT"),
        r"D:\OpenVault",
        r"D:\Open Vault",
    ):
        if candidate and Path(candidate).is_dir():
            return str(Path(candidate))
    return None


def _on_windows() -> bool:
    return os.name == "nt"


def _openvault_start_hint(url: str, ov_root: str | None) -> str:
    """How to start OpenVault, in words that fit the machine DMS runs on."""
    if not _on_windows():
        return (
            f"OpenVault offline at {url}. Start it "
            "(netie.py start, or systemctl start netie-openvault) and unseal the vault. "
            "Nothing can be saved or answered without it."
        )
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    return (
        f"OpenVault offline at {url}. "
        # _OPENVAULT_DEFAULT_ROOT is a module constant: a backslash inside f-string
        # braces is a SyntaxError on 3.11, which this package targets.
        f"From {ov_root or _OPENVAULT_DEFAULT_ROOT} run "
        "scripts\\\\windows\\\\Start-OpenVaultDemo.ps1 "
        f"(API {host}:{parsed.port or 5000}, UI :3010). "
        "Demo continues without signed manifests."
    )


def _database_reachable(url: str) -> bool:
    """The store is chosen at start, so ask the server again on every read."""
    try:
        with psycopg.connect(url, connect_timeout=2) as con:
            con.execute("SELECT 1")
    except psycopg.Error:
        return False
    return True


def _openvault_liveness(url: str) -> dict[str, Any]:
    """First OpenVault path that answers. Fallbacks stay in this worker."""
    ov = _probe(url, "/api/healthz")
    if ov.get("ok"):
        return ov
    for alt in ("/health", "/keys/jwks", "/api/health"):
        cand = _probe(url, alt)
        if cand.get("ok"):
            return cand
    return ov


#: BUSY-LINE-02: health has its own threads, so it answers while asks hold the pool.
_HEALTH_THREADS = CapacityLimiter(4)


@router.get("/live")
async def live() -> dict[str, str]:
    """Process liveness. Asks no dependency, so a 5 s check cannot fail a working API."""
    return {"status": "ok", "product": "dms"}


@router.get("/health")
async def health(settings: SettingsDep, binding: StoreBindingDep) -> dict[str, Any]:
    return await to_thread.run_sync(health_report, settings, binding, limiter=_HEALTH_THREADS)


def health_report(settings: SettingsDep, binding: StoreBindingDep) -> dict[str, Any]:
    # Independent probes used to run one after the other (2 to 9 s on a busy NAS).
    db_url = settings.database_url
    check_db = bool(binding.persistent and db_url)
    with ThreadPoolExecutor(max_workers=7) as pool:
        live_f = pool.submit(_probe, settings.cortex_url, "/health")
        contract_f = pool.submit(_probe_cortex_contract, settings.cortex_url)
        jwks_f = pool.submit(_probe_cortex_jwks_refresh, settings.cortex_url)
        ov_f = pool.submit(_openvault_liveness, settings.openvault_url)
        trust_f = pool.submit(_probe_openvault_trust, settings.openvault_url)
        sealed_f = pool.submit(vault_locked, settings.openvault_url)
        db_f = (
            pool.submit(_database_reachable, db_url) if check_db and db_url else None
        )
        cortex_liveness = live_f.result()
        cortex_contract = contract_f.result()
        cortex_jwks = jwks_f.result()
        ov = ov_f.result()
        trust = trust_f.result()
        sealed = sealed_f.result()
        db_ok = True if db_f is None else db_f.result()
    cortex = {
        **cortex_liveness,
        "ok": bool(
            cortex_liveness.get("ok")
            and cortex_contract.get("ok")
            and cortex_jwks.get("ok")
        ),
        "contract_routes": cortex_contract.get("contract_routes"),
        "contract_probe": cortex_contract,
        "jwks_refresh": cortex_jwks,
    }
    if cortex_liveness.get("ok") and not cortex_contract.get("ok"):
        cortex["error"] = cortex_contract.get("hint") or cortex_contract.get("error")
    elif cortex_contract.get("ok") and not cortex_jwks.get("ok"):
        cortex["error"] = cortex_jwks.get("hint") or cortex_jwks.get("error")

    ov_root = _openvault_root_hint()
    prompts = health_plain_prompts()
    status = health_status(binding.persistent)
    if not prompts.get("ok") and status == "ok":
        status = "degraded"
    if sealed:
        status = "degraded"
    database_down = bool(check_db and not db_ok)
    if database_down:
        status = "degraded"
    body = {
        "status": status,
        "plain_prompts": prompts,
        "product": "dms",
        "version": "0.1.0",
        # HEALTH-SHA-01: the running commit, resolved once per process (never
        # per request). sha is 40 hex, "unknown", or "unknown:invalid".
        "build": dict(build_info()),
        "contract": settings.cortex_contract_version,
        "ask_mode": settings.dms_ask_mode,
        "demo_fallback": settings.dms_demo_fallback,
        # Digit 1 only. The API does not import the executor for this read.
        "sell_profile": os.environ.get("DMS_SELL_PROFILE", "").strip() == "1",
        "gen_path_climb": {**GEN_PATH_CLIMB, **health_pack_fields()},
        "backend": binding.backend,
        # The control plane is "configured" when it is actually serving, not when
        # a URL is present. A DATABASE_URL pointing at a Postgres that is down
        # used to report true here while every Postgres-backed page fell back to
        # process memory — a flag that could not report the failure it exists to
        # report. `database` carries the distinction for anyone who needs it.
        "database_configured": binding.persistent,
        "database": {
            **binding.as_dict(),
            "url_set": bool(settings.database_url),
            "hint": binding.hint,
            **(
                {"reachable": False, "hint": "Postgres does not answer. Start it, then retry."}
                if database_down
                else {}
            ),
        },
        "dependencies": {
            "cortex": cortex,
            "openvault": {
                **ov,
                "sealed": sealed,
                **({"hint": "The vault is locked. Ask your administrator."} if sealed else {}),
                "trust": trust,
                "root_hint": ov_root,
                "start_hint": (
                    None
                    if ov.get("ok")
                    else _openvault_start_hint(settings.openvault_url, ov_root)
                ),
            },
        },
    }
    body.update(engine_clock_fields())
    # R1-RUNTIME-01. Flag off: this is {} and the body is unchanged.
    body.update(
        runtime_health_fields(
            settings.cortex_api_key,
            cortex_reachable=bool(cortex_liveness.get("ok")),
            ov_reachable=bool(ov.get("ok")),
        )
    )
    return body
