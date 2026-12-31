"""A private OpenVault for the NETIE_PROVIDER suite: this machine, a temp vault, test keys only.

Run it with OpenVault's own interpreter and checkout (it imports ``openmw``):

    <openvault venv python> ov_testserver.py --openvault-src <OpenVault>/OpenMW \
        --home <empty temp dir> --port 5099 --anthropic-key-env OV_SUITE_ANTHROPIC_KEY

It is the real OpenVault app (``create_app``) with:

* a fresh vault in ``--home`` holding one anthropic key, read from the environment
  variable named by ``--anthropic-key-env`` (the mock's test key, a deliberately wrong
  key, or the claude-cli shim's local key; never a real Anthropic key);
* a route policy that sends every role to that anthropic hop, priced, with a cap
  (OpenVault refuses an unpriced or uncapped paid hop);
* one issued ``ov_`` API key for DMS, written to ``<home>/suite.json`` (never printed).

``NETIE_PROVIDER`` passes straight through: OpenVault itself decides who answers
and refuses a missing or unknown value. Loopback bind only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import common  # noqa: E402

MODEL = "claude-sonnet-5-5"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--openvault-src", required=True, help="the OpenMW directory of an OpenVault checkout"
    )
    ap.add_argument("--home", required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5099)
    ap.add_argument("--anthropic-key-env", required=True)
    args = ap.parse_args(argv)
    try:
        common.require_loopback(args.host)
    except common.NonLoopbackBind as exc:
        print(exc, file=sys.stderr)
        return 2
    secret = os.environ.get(args.anthropic_key_env, "")
    if not secret:
        print(f"{args.anthropic_key_env} is empty", file=sys.stderr)
        return 2
    home = Path(args.home).resolve()
    home.mkdir(parents=True, exist_ok=True)
    os.environ["OPENVAULT_HOME"] = str(home)
    sys.path.insert(0, str(Path(args.openvault_src).resolve()))

    import uvicorn
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from openmw.openvault.app import create_app
    from openmw.openvault.vault.admin_token import admin_headers
    from openmw.openvault.vault.crypto import Seal
    from openmw.openvault.vault.route_policy import POLICY_ENV, ROUTE_ROLES
    from openmw.openvault.vault.store import KeyVault

    vault = KeyVault(db_path=home / "keys.db", seal=Seal(Fernet.generate_key()))
    record = vault.create(
        label="anthropic-suite",
        provider="anthropic",
        secret=secret,
        role="primary",
        base_url="https://api.anthropic.com",
    )
    vault.set_precheck(record.id, status="ok", latency_ms=1.0, error=None)
    app = create_app(
        vault=vault, mock_health=True, enable_precheck_loop=False, cortex_url="http://127.0.0.1:9"
    )
    minted = TestClient(app, client=("127.0.0.1", 5555)).post(
        "/api/apikeys", json={"label": "dms-suite", "tier": "free"}, headers=admin_headers()
    )
    if minted.status_code != 200:
        print(f"could not mint the DMS key: HTTP {minted.status_code}", file=sys.stderr)
        return 1
    issued = minted.json()
    meta = issued.get("key") if isinstance(issued.get("key"), dict) else {}
    api_key = str(issued.get("token") or "")
    caller = str(meta.get("id") or meta.get("key_id") or "")
    if not api_key.startswith("ov_"):
        print(f"minted key has no ov_ prefix; fields: {sorted(issued)}", file=sys.stderr)
        return 1
    hop = [{"provider": "anthropic", "model": MODEL}]
    cap = {"daily_usd": 5}
    policy = {
        "roles": {role: hop for role in ROUTE_ROLES},
        "models": {
            f"anthropic/{MODEL}": {"free": False, "usd_per_1m_in": 3.0, "usd_per_1m_out": 15.0}
        },
        "caps": {"keys": {record.id: cap}, "callers": {caller: cap, "dms": cap, "cortex": cap}},
    }
    policy_path = home / "route_policy.suite.json"
    policy_path.write_text(json.dumps(policy, indent=1), encoding="utf-8")
    os.environ[POLICY_ENV] = str(policy_path)
    (home / "suite.json").write_text(
        json.dumps({"ov_api_key": api_key, "anthropic_key_id": record.id, "port": args.port}),
        encoding="utf-8",
    )
    print(
        f"openvault suite server on http://{args.host}:{args.port} "
        f"NETIE_PROVIDER={os.environ.get('NETIE_PROVIDER', '<unset>')}",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
