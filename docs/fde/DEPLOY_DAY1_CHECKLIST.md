# Deploy day 1 checklist (Monday 7 Dec)

Audience: the FDE and the named OpenVault operator on the first customer VM
(ServerOne), then the NAS Studio image later. This page is the ordered host
install. It does not replace [DEPLOY.md](../DEPLOY.md) or
[RUNBOOK.md](RUNBOOK.md). It tells you which step, which cite on `main`, who
must GO, and what "done" means.

Checked against dms `main` `90f37dfc`. Every `path:line` cite is that tree.
Open PRs that are not on this main are named as PRs, not as file:line.

No secret, token, password, key value, or Studio basic-auth password belongs
on this page, in a ticket, or in a shell history. No hostname or IP beyond
what [handoff/STATE.md](../../handoff/STATE.md) already has.

A merge commit is not a deploy (`handoff/RULES.md:41`).

## How to read GO

| Mark | Meaning |
|------|---------|
| FOUNDER | Do not run until the founder says GO. Auth, grant, and key changes also wait the 1-hour objection window (`handoff/RULES.md:30`). Prove-host redeploy is the same (`handoff/RULES.md:32`, `docs/fde/UPGRADE.md:102`). |
| OPERATOR | A named person. Unseal, passphrase, key mint, nginx login. |
| FDE | The forward-deployed engineer, one command at a time (`docs/fde/README.md:53`). |

Fill this before the first command. Leave blank until a person is named.

| Field | Value |
|-------|-------|
| OpenVault operator (name) | |
| Operator reachable (hours, timezone) | |
| Founder GO recorded at (UTC) | |
| DMS sha deployed (40 hex) | |
| Cortex sha deployed (40 hex) | |
| OpenVault sha deployed (40 hex) | |
| Customer OpenVault key id (id only, never the token) | |

## Do not run on day 1 without FOUNDER

1. Prove-host redeploy (`handoff/RULES.md:32`). This VM is not a prove-host
   move unless the founder says it is.
2. Issue or rotate an OpenVault key, raise a cap, or change auth
   (`handoff/RULES.md:30`, `docs/fde/README.md:54`).
3. Set `OPENVAULT_ALLOW_PUBLIC_BIND` (`docs/DEPLOY.md:111`). Never.
4. Live 52, ESTATE-10, or any paid model call (`docs/DEPLOY.md:360`,
   `scripts/verify/vm_prove.py:6`). Hard rule this week: no Claude API, no
   Anthropic key, no live model unless the founder GO's a scratch vault on
   free providers already in the vault.
5. Merge or deploy OpenVault#213 (OV-209 admin token) before both AGREEs,
   terminal green CI, and the 1-hour objection window. See the deploy-day
   note below. Do not edit that PR.

## Topology

Monday is the host install on one Ubuntu 24.04 VM
(`docs/DEPLOY.md:93-366`). The customer install that uses Compose is a
different path (`docs/DEPLOY.md:10-62`) and is not this page.

Listen map on this install (`docs/DEPLOY.md:101-105`):

| Service | Loopback | Health |
|---------|----------|--------|
| Postgres 16 | 127.0.0.1 port 5432 | `pg_isready` |
| OpenVault | 127.0.0.1 port 5080 | `GET /api/healthz` |
| Cortex | 127.0.0.1 port 8010 | `GET /health` |
| DMS API | 127.0.0.1 port 8090 | `GET /health` |
| nginx | `:443` (TLS), `:80` (redirect) | Studio |

Only nginx is off loopback (`docs/DEPLOY.md:111`). Do not publish 5080, 3010,
8010, 8090, or 5432. Ports already named in `handoff/STATE.md:32-36` (box
stack: 5432, 5000, 8010, 8011, 8090, nginx 3080) are the Netie box, not this
VM. `studio.netie.ai` (`handoff/STATE.md:38`) is the NAS Studio name for
later, not the Monday VM.

Postgres on this main is 16 (`docs/DEPLOY.md:101`, `docs/DEPLOY.md:133`,
`deploy/compose/docker-compose.yml:32`). The Netie box in
`handoff/STATE.md:32` runs 17. dms#826 pins 18 for compose and CI images.
Do not change the host package to 18 until #826 is on main and this page is
rewritten from that sha.

## Images (not on this main)

Host install builds Studio from the git checkout (`docs/DEPLOY.md:214-220`)
and the API from the venv (`docs/DEPLOY.md:175-188`). The API Dockerfile on
this main is `apps/api/Dockerfile:1`. There is no Studio image file on this
main.

| Image | PR | Head checked | On `90f37dfc`? | Day-1 use |
|-------|-----|--------------|----------------|-----------|
| `ghcr.io/netie-ai/dms-studio` non-root nginx, uid 101, `DMS_API_BASE` only runtime value | [dms#824](https://github.com/Netie-AI/dms/pull/824) | `4a0a5d4b` | no | NAS after Monday, once merged |
| `ghcr.io/netie-ai/dms-api` and `dms-ui`, uid 1200, Postgres 18 | [dms#826](https://github.com/Netie-AI/dms/pull/826) | `dbc073d8` | no | not the host install |

#824 and #826 both add `apps/ui/Dockerfile` with different process uids and
different nginx. Do not merge both onto the same tree without a written
choice. Monday does not need either image.

Local verify of those PRs (this run, not a PASS):

- Docker is not installed on the writer VM, so `docker build` was not run.
- #824 `apps/ui` vitest `publicEnv.test.ts`: 8 passed. GitHub job
  `Studio image` on `4a0a5d4b` completed success. Workflow `CI` was still
  in_progress at check time.
- #826 file tests (API Dockerfile uid 1200, UI Dockerfile, `images` job
  `contents: read` only, `publish-images` `packages: write` only on
  `push && refs/heads/main`): pass. GitHub `CI` on `dbc073d8` was queued.
  `alembic-upgrade` on that head completed success.
- Merge-tree of each PR against `origin/main` `90f37dfc` showed no
  both-changed conflicts. They still conflict with each other on
  `apps/ui/Dockerfile`.

If a later local `docker build` fails, fix it on a new branch. Do not push
to #824 or #826.

## Ordered steps (host install)

Copy commands from [DEPLOY.md](../DEPLOY.md). This page names the step and
the cite. Do not paste secrets into the command line (`docs/DEPLOY.md:115`).

### 0. Preconditions

- [ ] Ubuntu 24.04. Postgres 16 is the distro package (`docs/DEPLOY.md:133`).
- [ ] Clone access for Cortex, dms, OpenVault (DEPLOY.md, host install step 3).
- [ ] OpenVault listens on 127.0.0.1:5080, not 5000 (DEPLOY.md, host install
      step 5). Cortex refuses 5000 for key checks and then no Space can be created.
- [ ] Check out release tags, not moving branches, and write the three shas
      in the table above (`docs/DEPLOY.md:177`).
- [ ] `DMS_HARNESS_SEC=1` is the founder decision for the first customer
      (`docs/DEPLOY.md:116`, `PARKING_LOT.md:41`). **FOUNDER: read the
      budget trap before you GO this flag.** With the flag on, the
      API-only `POST /v1/insights` route and the suggested-question call
      are refused `tenant_budget_denied`, because OpenVault has no tenant
      budget route (F23, dms#771). The Studio chat ask still answers
      (`docs/DEPLOY.md`, Keys and OpenVault;
      `tests/test_deploy_connect_path_01.py`). Either GO the flag and
      accept that, or leave it off and write that exception in the tenant
      sheet. Digit `1` only.
- [ ] Do not set `DMS_DEMO_FALLBACK` to anything but unset or `0`
      (`docs/DEPLOY.md:233`). Digit `1` is a lying affordance unless the UI
      shows a permanent banner.

### 1. Packages, user, directories

FDE. `docs/DEPLOY.md:118-143`.

- [ ] apt, `netie` user, `/opt/netie`, `/etc/netie`, uv, Node 22 tarball
      with hash check.

### 2. Database roles

OPERATOR (password file). `docs/DEPLOY.md:147-173`.

- [ ] Generate `DMS_DB_PASSWORD` into `/etc/netie/db.env` mode 600. Never
      print it.
- [ ] Create role `dms` with `CREATEROLE` for the first migration only
      (`docs/DEPLOY.md:173`).
- [ ] Postgres listens on loopback (`docs/DEPLOY.md:171`).

### 3. Code and Python environments

FDE. `docs/DEPLOY.md:175-212`.

- [ ] Clone the three repos under `/opt/netie` as `netie`.
- [ ] Three venvs. DMS installs `cortex-contract` from the sibling Cortex
      checkout as a wheel path, never editable (`docs/DEPLOY.md:191`).
- [ ] Wheelhouse extras and DuckDB extensions if the host has no outbound
      network (`docs/DEPLOY.md:193-210`).

### 4. Studio (this VM)

FDE. `docs/DEPLOY.md:214-220`.

- [ ] `npm ci && npm run build` in `apps/ui`, rsync to
      `/var/www/netie-studio`.
- [ ] Do not run the OpenVault console off loopback
      (`docs/DEPLOY.md:222`).

NAS Studio is later, from dms#824: static nginx, process uid 101, port
8080, `DMS_API_BASE` the only runtime value written into `env.js`. Until
#824 is on main, this VM keeps the rsync.

### 5. Settings, steward, launchers

FDE + OPERATOR. `docs/DEPLOY.md:224-290`.

- [ ] `/etc/netie/dms.env` mode 600. Required keys are listed at
      `docs/DEPLOY.md:228-235` (loopback Cortex and OpenVault URLs,
      `DMS_OV_SERVICE_TOKEN_FILE`, `DMS_ASK_MODE=live`,
      `DMS_DEMO_FALLBACK=0`, `DMS_CONNECT_AUTH=1`).
- [ ] `CORS_ORIGINS` is the Studio DNS name, never `*`
      (`docs/DEPLOY.md:237`).
- [ ] Serving file: `dms.env` sets `CORTEX_WAREHOUSE_DB` (absolute path
      of an existing file) and `DMS_ASK_ENGINE_LAKE=1`; `cortex.env` sets
      `DMS_WAREHOUSE_DB` to the same file. Without all three `netie-dms`
      refuses to start (`deploy/systemd/bin/start-dms.sh:14-17`). Commands:
      `docs/DEPLOY.md`, section "Serving file" at the end. Must print
      `preflight_engine_lake: ok` before step 7.
- [ ] Steward UUID: `scripts/ops/preflight_steward.py:1` via
      `docs/DEPLOY.md:265`. Not the shipped default.
- [ ] `deploy/systemd/render.sh` (`docs/DEPLOY.md:275`). No `<placeholder>`
      left in env files (`docs/DEPLOY.md:260`).
- [ ] Cortex verify settings must agree or every keyed ask is denied
      (`docs/DEPLOY.md:284-288`). The launcher sets `CORTEX_OV_VERIFY_URL`
      before a keyed ask (`docs/DEPLOY.md:290`). **FOUNDER** for that
      auth wiring.
- [ ] Never set `DMS_AUTH_DISABLED` or `CORTEX_DEV_MODE`
      (`docs/DEPLOY.md:290`).
- [ ] `sudo python3 scripts/ops/lint_dms_env.py --env-file
      /etc/netie/dms.env` prints `dms.env ok` and no `WARN` line before the
      first start (DMS-ENV-LINT-01).

`DMS_SSO=1` is optional (`docs/DEPLOY.md:244-258`). Turning it on is
**FOUNDER** (auth). Hash passwords with
`scripts/ops/hash_sso_password.py:1`. Do not stack nginx basic auth and
DMS SSO on one path (`docs/DEPLOY.md:305`).

### 6. nginx (TLS and login)

OPERATOR. `docs/DEPLOY.md:292-305`.

- [ ] Site from `deploy/nginx/netie-studio.conf`. Customer cert in
      `/etc/ssl/netie`. `htpasswd` without `-b` (`docs/DEPLOY.md:300`).
- [ ] nginx is the only service off loopback (`docs/DEPLOY.md:111`).

### 7. First start and tenant

OPERATOR then FDE. `docs/DEPLOY.md:307-332`.

- [ ] `systemctl enable --now netie-openvault` (`docs/DEPLOY.md:310`).
- [ ] Unseal (step 8) **before** Cortex and DMS (`docs/DEPLOY.md:311`).
- [ ] Then `netie-cortex` and `netie-dms`. Reload nginx.
- [ ] Health curls on 5080, 8010, 8090 (`docs/DEPLOY.md:314-316`). DMS
      `"backend":"postgres"`. `"memory"` means stop (`docs/DEPLOY.md:320`).
- [ ] `ALTER ROLE dms NOCREATEROLE` after the first migration
      (`docs/DEPLOY.md:317`).
- [ ] Provision one tenant: `scripts/ops/provision_tenant.py:31`, flag
      digit `1`, `docs/DEPLOY.md:324-330`, `docs/fde/RUNBOOK.md:35-46`.
      Creates no key, grant, user, or credential. Set `DMS_TENANT_ID` and
      restart DMS.

Connecting customer databases is [RUNBOOK.md](RUNBOOK.md), not this page.

### 8. Unseal the vault (every OpenVault restart)

OPERATOR. `docs/DEPLOY.md:334-336`, commands `docs/DEPLOY.md:377-387`.

OpenVault starts sealed once a passphrase is set. While sealed, custody
reads and writes return 403 and routing fails closed, so Cortex and DMS
answer nothing useful (`docs/DEPLOY.md:336`). Auto-unlock stays off
(`docs/DEPLOY.md:112`). No `ExecStartPost`, timer, or script that reads
the passphrase.

- [ ] Named operator (table at the top) unseals by hand after every
      `netie-openvault` restart and every reboot.
- [ ] Passphrase lives in a mode-600 file, with one offline copy
      (`docs/DEPLOY.md:376`). Nothing on the host unseals by itself.
- [ ] Command: `POST /api/vault/unseal` with the admin header file
      (`docs/DEPLOY.md:387`). Never print the passphrase or the admin
      token.
- [ ] Confirm `"sealed": false` via `GET /api/vault/status`
      (`docs/DEPLOY.md:488`).

This is must-fix item 13. No code change.

### 9. Port scan (no live 52 on this day)

FDE. `docs/DEPLOY.md:338-350`.

- [ ] `ss -H -ltnp`: only nginx off loopback, except `sshd` on `:22`
      (`docs/DEPLOY.md:341`, `docs/DEPLOY.md:344`). Close sshd to the
      network, or name it with `--allow-port 22` so the prove report
      records the exception. Do not close `:22` on the remote ServerOne
      VM before you have confirmed console access. Locking yourself out
      is not a port-scan pass.
- [ ] Skip `scripts/verify/vm_prove.py:6` (live 52 and ESTATE-10) unless
      the founder GO's a model. Shape tests of the driver are
      `tests/test_vm_prove_01.py:1` and are CI, not a host proof.

## Keys and the per-customer cap

OPERATOR + FOUNDER. `docs/DEPLOY.md:368-407`.

There is no OpenVault route to set a per-tenant cap today
(`docs/DEPLOY.md:374`, `PARKING_LOT.md:5-9`). OpenVault#148 is the ticket
for role routing and hard spend caps. Until it lands:

- [ ] One OpenVault app key per customer, labelled for that company, never
      shared with another customer or with the Netie box key
      (`docs/DEPLOY.md:399-407`).
- [ ] Set a USD cap for that caller in the route policy, then restart DMS
      (`docs/DEPLOY.md:407`). That is the isolation. Do not add a new cap
      mechanism in DMS.
- [ ] Do not change the OpenVault daily Claude cap of 500. That number is
      not a line on this dms main. Record the live policy value in the
      tenant sheet and leave it.
- [ ] Mint is **FOUNDER** (key issue, 1-hour window). `POST /api/apikeys`
      returns the token once. Write it to `/etc/netie/dms_cortex_api_key`
      and print only the key id (`docs/DEPLOY.md:397-405`).
- [ ] Do not issue a customer `ov_` key until OpenVault#213 is merged,
      deployed, and unsealed (next section).

Provider keys live only in OpenVault (`docs/DEPLOY.md:370`). Leave
`CURSOR_API_KEY` and `ANTHROPIC_API_KEY` unset (`docs/DEPLOY.md:372`).

## OpenVault#213 deploy-day note (OV-209 admin token)

Do not edit OpenVault#213. Head at check time: `2bf99ea9`. Draft. Auth
change.

What it does: any issued `ov_` key could read and write `/api/accounts*`
and `/api/cloud/*`. After merge, those roots need the admin token. The
admin token format and file are unchanged. DMS on this main has no caller
of those paths (stated in the #213 body; re-grep if dms moves).

Day-1 implications:

1. **FOUNDER**: both AGREEs on the exact head, terminal green CI, CLEAN,
   then the 1-hour objection window (`handoff/RULES.md:30`). Record the
   window start UTC in the table. Do not merge inside the window. A head
   move voids AGREEs.
2. After merge, deploying it to this VM is an OpenVault upgrade. The vault
   locks on restart (`docs/DEPLOY.md:334`). The named operator unseals
   (`docs/DEPLOY.md:387`) before Cortex or DMS are expected to route.
3. Do not issue a customer `ov_` key until this is live. A key issued
   against current OpenVault main can still read accounts and cloud
   (OpenVault#209).
4. After it is live, a customer `ov_` key must get 401 or 403 on
   `/api/accounts` and `/api/cloud`. The admin header still works from
   loopback. Do not open those routes to a bare `ov_` bearer to unbreak a
   demo.
5. `scripts/airgpt_demo_shell.py` on the OpenVault side will 401 on cloud
   routes unless it sends `X-OpenVault-Admin`. Out of scope for this VM.

## Health check (RULES item 24)

FDE. `handoff/RULES.md:41`, `docs/fde/README.md:52`,
`apps/api/dms_api/routes/health.py:193`.

Before anyone says the VM is deployed, all three:

1. **Live process SHA.** DMS `/health` `build.sha` is the 40-hex commit
   (`docs/DEPLOY.md:280`, `docs/DEPLOY.md:358`,
   `apps/api/dms_api/routes/health.py:230`,
   `apps/api/dms_api/build_info.py:82`). Match
   `git -C /opt/netie/dms rev-parse HEAD`. `build.dirty` is `false`.
   Restart `netie-dms` after a `git pull` or `/health` still names the
   old commit (`docs/DEPLOY.md:280`). Repeat for Cortex `:8010` and
   OpenVault from their own process (a merge sha is not this).
2. **Health endpoint.** Commands and healthy bodies:
   `docs/DEPLOY.md:483-491`. OpenVault `/api/healthz` 200 and vault
   `"sealed": false` (`docs/DEPLOY.md:488`). Cortex `/health` 200.
   DMS `/health` 200, `"backend":"postgres"`,
   `"database_configured":true` (`docs/DEPLOY.md:490`). Loopback ports
   are the table at `docs/DEPLOY.md:101-105`.
3. **One test call, no model.** `docs/DEPLOY.md:357`:
   `POST /v1/studio/sources/sql` with a documentation host answers 401
   `connect_auth_required` and opens no connection. That proves
   `DMS_CONNECT_AUTH=1` (or `DMS_HARNESS_SEC=1`) without a provider call.

Do not call `POST /v1/chat/ask` as the day-1 test unless the founder GO's
a model.

## Acceptance checklist (from DEPLOY.md)

Tick only what you measured. Source: `docs/DEPLOY.md:352-366`. VM-PROVE-01
is not yet proven on a clean VM (`docs/DEPLOY.md:366`).
With no founder GO for a live model call, the record for the no-model boxes
below is `sudo -u netie /opt/netie/dms/.venv/bin/python
scripts/verify/vm_prove.py --no-model --out /var/log/netie/vm_prove
--expect-sha <deployed DMS sha>` (VM-PROVE-NOMODEL-01). Attach
`vm_prove.no_model.json`; it is not a full prove.

- [ ] `/health` green on DMS `:8090`, Cortex `:8010`, OpenVault
      `/api/healthz` `:5080` (`docs/DEPLOY.md:356`).
- [ ] Connect-auth 401 as above (`docs/DEPLOY.md:357`).
- [ ] `build.sha` matches the checkout, `build.dirty` is `false`
      (`docs/DEPLOY.md:358`).
- [ ] Port scan: only nginx off loopback, except `sshd` on `:22`
      (`docs/DEPLOY.md:359`, `docs/DEPLOY.md:344`). Close it to the
      network, or record it with `--allow-port 22`. Do not close `:22`
      on the remote ServerOne VM before you have confirmed console
      access.
- [ ] Live 52 WRONG 0, ESTATE-10 WRONG 0 (`docs/DEPLOY.md:360`): **FOUNDER
      GO** (model). Leave unticked without that GO. Not PASS.
- [ ] `scale_smoke` at 1,000,000 rows (`docs/DEPLOY.md:361`): skip unless
      GO'd. Not required to call the VM deployed under RULES 24.
- [ ] Insight approve succeeds: no `steward_identity_unset`
      (`docs/DEPLOY.md:362`). Needs the steward UUID from step 5.
- [ ] No download at run time (`docs/DEPLOY.md:363`).
- [ ] Vault unsealed by the named operator, nothing auto-unseals
      (`docs/DEPLOY.md:364`).

## Rollback

OPERATOR. `docs/DEPLOY.md:478`, `docs/fde/UPGRADE.md:99-120`.

Order matters. The previous sha does not contain newer Alembic files
(`docs/fde/UPGRADE.md:104`).

1. Fresh `pg_dump` if the named backup is stale (`docs/fde/UPGRADE.md:112`).
2. `alembic downgrade <previous_revision>` from the **current** checkout
   (`docs/fde/UPGRADE.md:108`).
3. Check out the previous sha. Recreate the API from that checkout
   (`docs/fde/UPGRADE.md:114`). Host install: re-run step 3 install line
   and step 4 Studio build (`docs/DEPLOY.md:472`). There is no
   `deploy/helm` or `deploy/presets` (`docs/fde/UPGRADE.md:116`,
   `docs/DEPLOY.md:67`).
4. Replace the DuckDB warehouse with the copy named in the engagement
   (`docs/fde/UPGRADE.md:118`).
5. Restart OpenVault, unseal (`docs/DEPLOY.md:334`), then Cortex and DMS.
   Re-run the RULES 24 health check.

Prove-host rollback or redeploy is **FOUNDER** (`docs/fde/UPGRADE.md:102`).

Backup locations: `docs/DEPLOY.md:411-418`. Restore is
`docs/DEPLOY.md:437-468`. Never restore over a live OpenVault home unless
you mean to replace it.

## After Monday: NAS Studio

Wait until dms#824 is on main. Then:

- Image `ghcr.io/netie-ai/dms-studio`, non-root, listens 8080.
- Runtime env: `DMS_API_BASE` only. Unset keeps same-origin `/api`.
- Healthcheck of that image is the app shell on `/`, not `/health`.
- Keyed calls may still fail on the NAS because OpenVault is loopback-only
  (`docs/DEPLOY.md:111`). That is not fixed in #824.

dms#826 (API/UI publish, Postgres 18) is a different image pair and a
compose pin. Do not mix it with #824's Studio image without a written
choice.

## Founder decision list (copy into the PR or the tenant sheet)

1. GO or HOLD OpenVault#213 (auth, 1-hour window, both AGREEs).
2. GO or HOLD issuing the customer OpenVault key and its per-key USD cap.
   Do not change the 500 daily Claude cap.
3. GO or HOLD `DMS_HARNESS_SEC=1` given `tenant_budget_denied`
   (`docs/DEPLOY.md:374`).
4. GO or HOLD `DMS_SSO=1`.
5. GO or HOLD any prove-host redeploy.
6. Name the OpenVault operator and hours.
7. GO or HOLD a live model test call (otherwise RULES 24 uses the 401
   connect-auth call only).
8. After #824 and #826: which Studio image the NAS runs.
