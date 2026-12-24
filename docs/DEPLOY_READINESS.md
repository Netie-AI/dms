# Deployment readiness, 2026-12-24

Tested: `claude/release-20261224` (aa79937c, #1091) plus `claude/deploy-ready` (#1092), with Cortex a419d6d and OpenVault 57c8cde built from source.

**Verdict.** Ready for a supervised pilot for a small team on one Linux server, after #1091 and #1092 merge. Still not ready to sell unattended: no real model has been measured here, there are no release tags, and the licence terms are not decided.

**What was not tested.** No real AI model: every answer came from a STAND-IN model with fixed replies, so nothing here speaks to accuracy. The team install ran on a clean Ubuntu 24.04 system container with its own systemd, not on a physical or cloud server, with a self-signed certificate. The Compose appliance was run by CI (`compose-tls-smoke`), which has no Cortex or OpenVault, so nobody has signed in or asked a question on it. The published OpenVault image was not run.

Hours are rough estimates of agent working time to close the gap, not counting review or founder decisions.

| Component | State | Evidence | Fix | Hours |
|---|---|---|---|---|
| DMS one-machine install (`netie.py`) | READY WITH LIMIT | From zero on a laptop VM, a cloud machine and in CI (`from-zero`); doctor all green | Loopback only; no start at boot | 0 (use the team install) |
| DMS team install (`server.py`: systemd, nginx, TLS) | READY WITH LIMIT | From a wiped Ubuntu 24.04 container: DMS, Cortex, OpenVault and Crew on one name (Crew on 8443), sign-in on; every command in [OPERATE.md](OPERATE.md) run (stand-in model) | A real server, certificate and model. A person unseals after every reboot | 3 |
| DMS Compose appliance | READY WITH LIMIT (unproven answering) | CI: starts, TLS, loopback by default, refuses without a users file, anonymous calls get 401. Beside Cortex and OpenVault: NOT RUN (the test machine could not pull the base images) | Sign in and ask once with Cortex and OpenVault beside it | 3 |
| Studio (web page) | READY WITH LIMIT | Served as static files by nginx; headless browser: sign in, new Space, upload, ask, sources, ask-back pick, sign out | In Ask mode, "Go to Studio" lands on Library, which cannot upload; the person must switch to Operate. The progress stream answers 401 with sign-in on. Two vitest tests fail on the release branch too | 4 |
| Cortex (engine) | READY WITH LIMIT | Ran under both installers; survived kill -9. With it down, sign-in answers 403 `gate_unavailable` | Plain message for "engine is down" | 2 |
| OpenVault | READY WITH LIMIT | Ran from source; keys survived backup and restore | Test the published image | 2 |
| Upgrade and rollback | READY WITH LIMIT | Team and one-machine: a55d41b0 application with data to this head; Spaces are hidden until `open-spaces`, which the install now says or asks. Team rollback with `install --restore` brought data back in 93 s; without it the old code cannot start (new migration). The a55d41b0 team start point was rebuilt with this installer, as that release had none | Cut release tags | 2 |
| Backup and restore | READY WITH LIMIT | Team install with Crew: restored with the Crew account; a failed check removed no good backup and marked the unit failed | DMS stops while files are copied. A data folder that is its own mount cannot be restored over (fails safely). Copying off the server is the customer's job | 1 |
| Security | READY WITH LIMIT | Sign-in on; ports other than nginx on loopback; generated passwords; result files expire after 30 days; `pillow` and `pypdf` bumped | Cortex and OpenVault still have `filelock` CVEs; `pillow` has one with no fix. No signed releases | 4 |
| Licences and ownership | NOT | Cortex and OpenVault are Apache-2.0; `psycopg` is LGPL; no AGPL or PyMuPDF found. The DMS repository is public with no licence file | Owner decides: private or not, and the terms a customer signs | 1 |
| 12 people asking at once | READY WITH LIMIT | Team install, stand-in model: 24 asks at once all answered at 1 s and 8 s a model call (9 s and 29 s), 48 at 8 s all answered (36 s). 200 at once: 60 answered, 140 told too busy, /health 200 throughout (slowest 10 s, 2 CPUs) | 60 in hand at once; OpenVault checks Cortex's key at most 60 times a minute. A real model's token use was not measured | 4 |
| Crew | READY WITH LIMIT | In the team install: first owner and sign-in through HTTPS, another site's request refused, anonymous 401, in backup and restore | Signed-in use is tested separately; its own people list | 2 |

## Clean install, time per step (laptop VM, 4 cores, 3 GB)

| Step | Time |
|---|---|
| Clone DMS | 8 s |
| Fetch Cortex and OpenVault | about 10 s |
| Python environments (Cortex, OpenVault, DMS) | about 2 min |
| Studio build | 19 s |
| Database, migrations, services | under 10 s |
| Vault passphrase, then second run to first Space | under 10 s plus typing |

The laptop VM has no packaged PostgreSQL, so it used a PyPI build with an empty `pgcrypto` stand-in. The cloud run used Ubuntu's PostgreSQL 16 with no stand-in.

## What the user sees when something breaks

| Event | Before the fixes | Now |
|---|---|---|
| Restart | Vault locked until a person runs `unseal` | Same |
| Power cut (kill -9 on everything) | `start` recovers, data intact | Same |
| Postgres down | `/health` said ok; pages gave "Internal Server Error" | `/health` degraded, 503 `database_unavailable`, doctor says so |
| Cortex down | Sign-in 403 `gate_unavailable`; doctor says which service | Same |
| Vault locked while running | "The AI model did not answer" | `/health` degraded and the answer say the vault is locked, ask your administrator |
| Disk full | "Today's limit of AI calls is used up" (wrong) | "This server cannot write to its disk", no figure; doctor warns |

No wrong figure was shown in any of these.

## Fixed on `claude/deploy-ready`

1. Every question abstained when `/tmp/dms_results` belonged to another user. Result files now live in the data folder.
2. A dead database and a full disk are reported as what they are.
3. Cortex and OpenVault are pinned to commits, so a change on their main branch cannot break a new install. An upgrade moves them to the new pins.
4. An upgrade rebuilds Studio (it kept serving the old page).
5. `netie.py backup` and `restore`.
6. `server.py`: the team install, its daily backup, restore check and restore.
7. The shipped nginx file did not load on Ubuntu 24.04 (`http2 on` needs nginx 1.25).
8. A new install showed two example Spaces (Finance, Warehouse Ops) that did not exist.
9. Compose could not turn sign-in on and listened on every interface.
10. `/health` and the answer now say when the vault is locked.

## To stay deployable after the next AI change

1. Cut a tag for each release and record the three commits in it.
2. Keep the `from-zero` CI job green on every release branch (added here).
3. Keep the pins; change them only in a pull request that runs the install.

## Crew rule 5 (cortex #575)

No decision is waiting. #575 was replaced by #578, which is merged: AI keys go to OpenVault, so sign-in needs no exception to rule 5. #575 can be closed.

## Certificate, for a real server

Ask the customer's IT for a certificate for the name people will type (their internal CA, or a public CA such as Let's Encrypt if the name is public): the full chain and the private key, both PEM. Pass them as `--cert` and `--key`. Renew by running the same command with the new files.

## Team of 12, measured (team install, stand-in model)

| Event, with asks in flight | What they saw | Back after |
|---|---|---|
| Reboot, 20 asks | 9 dropped connections, 11 "could not reach" or "busy"; sign-ins now survive an API restart (12 of 12, 17 s) | 25 s from boot, unsealed at once |
| Certificate renewal | Nothing: every ask that was accepted was answered | No outage |
| Vault locked | 12 of 12: "The vault is locked, so I did not give a figure" | 12 s after unseal |
| Disk full | 12 of 12: "This server cannot write to its disk" | 11 s after space was freed, no restart |
| Disk full during a backup | "502" until space is freed | 23 s after |

The disk-full runs used a small separate disk for the data and database folders.
