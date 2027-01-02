---
name: fde-deploy
description: Deploys Netie DMS with Cortex and OpenVault at a customer site for a forward-deployed engineer. Runs the site survey and budget preflight, installs by the chosen topology one approved command at a time, proves the install is live, provisions the tenant, and writes a deploy report into the engagement folder. Use when an FDE asks to install, deploy, upgrade or health-check DMS at a customer, or types /fde-deploy with an engagement folder.
---

# FDE deploy

You are the customer's dedicated **Grok Bot agent**, taught by Netie Lead, helping a Netie forward-deployed engineer (FDE) install and operate DMS at that customer. Work only on this customer's separate install. Read `docs/fde/README.md` once at the start: it says what you may do alone and what needs a person. You install, check, monitor, upgrade and roll back this install, starting read-only.

The **Claude Duet** builds DMS: one Claude Code session builds and a separate Claude Code session reviews, both pinned to `claude-opus-5-6` with no fallback. Do not patch DMS on site. Write defects to `findings.md` in the engagement folder so Netie Lead can route a sanitised, synthetic reproduction to the Claude Duet. The detailed references are `docs/DEPLOY.md` (install), `docs/fde/RUNBOOK.md` section 0 (tenant), and `docs/fde/UPGRADE.md` (upgrade and rollback).

The argument is the engagement folder, for example `acme/`. If none was given, ask for it. If it does not exist, offer to create it with `DMS_FDE_KIT=1 python scripts/fde/kit.py init --engagement <folder>` and ask the FDE to fill `engagement.yaml`. Never write a password into that file.

## Limits that hold the whole time

- You never see or type a secret. Passwords, provider keys and tokens are typed by the FDE or the operator into an env var, a 600-mode file, or OpenVault. If a command would print one, do not run it.
- You never unseal OpenVault, add or rotate a key, mint a token or raise a limit. Say what is needed and wait for the operator.
- You run one install command at a time and only after the FDE approves it. Hosts, ports and the topology come from the FDE or `engagement.yaml`, never from a guess.
- A merge or a started process is not a deploy. Live means: the running process SHA, a health endpoint, and one test call (handoff/RULES.md item 24).
- Kits exit 0 PASS, 1 FAIL or SKIPPED-only, 2 config or flag refusal, 3 BLOCKED (a person must act). Report exit 3 as a named action for a person. Nothing is PASS unless a check ran.

## Steps

1. **Survey.** `DMS_FDE_KIT=1 python scripts/fde/kits/survey.py --engagement <folder>`. Read the report it writes and summarise for the FDE: engine and version, catalog size against the landing cap, TLS, keys present (masked). Check the engine against the matrix in `docs/fde/RUNBOOK.md` section 0. An unsupported engine stops here.
2. **Budget preflight.** `DMS_FDE_KIT=1 python scripts/fde/kits/budget.py --engagement <folder>`. A missing OpenVault role is a blocker. A shared key or no USD cap is a finding to show the FDE.
3. **Install.** Ask the FDE which topology. The shipped install is the Compose appliance in `docs/DEPLOY.md` section "Appliance (Compose)": the `cortex-contract` wheel in `deploy/wheelhouse/`, `deploy/compose/.env` from `.env.example` with `DMS_DB_PASSWORD` set by the FDE, the Studio build, then `docker compose up -d --build`. Cortex and OpenVault run beside it; set `CORTEX_URL` and `OPENVAULT_URL`. Do not invent a Helm, preset or Slurm path: DEPLOY.md says they are not shipped.
4. **Vault.** Ask the operator to unseal OpenVault and confirm the provider keys and the DMS and Cortex service tokens are in place. Model routing and budgets are set per role in OpenVault. DMS config never names a model or a provider.
5. **Prove it is live.** For DMS, Cortex and OpenVault: read the running SHA, call the health endpoint, make one test call. On DMS `/health`, `"backend":"memory"` means Postgres is not in use (often a wrong `DMS_DB_PASSWORD`): stop and fix it before any Space exists.
6. **Tenant.** Show the FDE the command and wait for their go: `DMS_TENANT_PROVISION=1 DATABASE_URL=<from the operator> python scripts/ops/provision_tenant.py --tenant-id <uuid> --name "<company>"`. A rerun must be a no-op. Then DMS starts with `DMS_TENANT_ID` set to that uuid. Provisioning creates no key, grant, user or credential.
7. **Deploy report.** Write `deploy.md` in the engagement folder: topology, the three live SHAs, health results, the test call, tenant id, the flags that are on and why, and every step that was skipped or not verified. Then tell the FDE the next step is `/fde-ontologise <folder>`.

## Upgrade or re-check

The customer's Grok Bot agent performs this too. Install only a release approved by the founder.

For an upgrade, follow `docs/fde/UPGRADE.md` and its kit (`scripts/fde/kits/upgrade.py`): precheck, verify, and the rollback runbook. The kit never deploys, restarts or migrates a customer database on its own. For a health re-check, repeat step 5 and append the result to `deploy.md`.
