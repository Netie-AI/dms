# Appliance sign-in, unprivileged API image, supply-chain checks

Keywords: DMS_SSO, DMS_REQUIRE_SIGNIN, Dockerfile USER, reveal argv, vite, tinypool, osv-scanner, gitleaks

PREFLIGHT: PARTIAL. ready-02-auth, start-dms refuse-open, and compose `DMS_SSO=1` were on file. Gaps: API image ran as root; image boot check defaulted off; Explorer reveal used a shell string; UI lockfile still had unfixed vite/tinypool; no separate non-root/OSV/gitleaks-tree workflow.

Compose `api` and the host launcher already set `DMS_SSO=1`. The API image now defaults `DMS_REQUIRE_SIGNIN=1` and runs as uid 1000, with `/app/data` and `/app/lake` owned by that user. The compose `dev` profile stays loopback-only and turns the boot check off. Host `dms.env` lint refuses sign-in off. `tests/test_deploy_signin_01.py` hits every non-public route as 203.0.113.9 under that config. Guest demo login stays on the allowlist. Not PASS: live appliance with an existing root-owned volume not re-chowned here.
