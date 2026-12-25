"""Per-tenant budget against OpenVault. The service token is not logged.

OpenVault serves no tenant budget route today. Its 404 means "no budget here",
and DMS then applies its own daily limit (``dms_core.call_budget``). Any other
failure still refuses the call.

The token is read as the rest of DMS reads it: ``DMS_OV_SERVICE_TOKEN``, else
the file named by ``DMS_OV_SERVICE_TOKEN_FILE`` (HARNESS-BUDGET-01).
"""

from __future__ import annotations

import os
import re

import httpx
from dms_core import call_budget
from dms_core.harness_sec import demo_key_denied, note_secret, set_budget_probe
from dms_core.ov_service_token import read_service_token

_TENANT = re.compile(r"[A-Za-z0-9_-]{1,64}")


def ov_remaining(tenant: str, cost: int) -> bool:
    """True when ``cost`` units may be spent: by OV's budget, else the DMS limit."""
    if not _TENANT.fullmatch(tenant):
        return False
    base = os.environ.get("OPENVAULT_URL", "").strip().rstrip("/")
    token = read_service_token()
    if not base or not token or demo_key_denied(token):
        return False
    note_secret(token)
    url = f"{base}/v1/tenants/{tenant}/budget"
    try:
        with httpx.Client(timeout=3.0) as http:
            res = http.get(url, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError:
        return False
    if res.status_code == 404:
        return call_budget.reserve(tenant, cost)
    if res.status_code != 200:
        return False
    try:
        body = res.json()
    except ValueError:
        return False
    remaining = body.get("remaining") if isinstance(body, dict) else None
    if isinstance(remaining, bool) or not isinstance(remaining, int):
        return False
    return remaining >= cost


def install_ov_budget() -> None:
    set_budget_probe(ov_remaining)
