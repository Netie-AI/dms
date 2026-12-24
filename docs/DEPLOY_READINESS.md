# Deployment readiness, 2026-12-24

Tested: `claude/release-20261224` (aa79937c, #1091) plus `claude/deploy-ready` (#1092), with Cortex a419d6d and OpenVault 57c8cde built from source.

**Verdict.** Ready for a supervised pilot for a small team on one Linux server, after #1091 and #1092 merge. Still not ready to sell unattended: no real model has been measured here, there are no release tags, and the licence terms are not decided.

**What was not tested.** No real AI model: every answer came from a STAND-IN model with fixed replies, so nothing here speaks to accuracy. The team install ran on a clean Ubuntu 24.04 system container with its own systemd, not on a physical or cloud server, with a self-signed certificate. The Compose appliance was run by CI (`compose-tls-smoke`), which has no Cortex or OpenVault, so nobody has signed in or asked a question on it. The published OpenVault image was not run.

Hours are rough estimates of agent working time to close the gap, not counting review or founder decisions.

| Component | State | Evidence | Fix | Hours |
|---|---|---|---|---|
| DMS one-machine install (`netie.py`) | READY WITH LIMIT | From zero on a laptop VM, a cloud machine and in CI (`from-zero`); doctor all green | Loopback only; no start at boot | 0 (use the team install) |
| DMS team install (`server.py`: systemd, nginx, TLS) | READY WITH LIMIT | From zero to sign-in over HTTPS; came back after a reboot; refuses to start with sign-in off; vault locked is said in health and the answer | Run on a real server with the customer's certificate and a real model; a person unseals after every reboot | 3 |
| DMS Compose appliance | READY WITH LIMIT (unproven answering) | CI: starts, TLS, loopback by default, refuses without a users file, anonymous calls get 401 | Sign in and ask once with Cortex and OpenVault beside it | 3 |
| Studio (web page) | READY WITH LIMIT | Served as static files by nginx; headless browser: sign in, new Space, upload, ask, sources, ask-back pick, sign out | In Ask mode, "Go to Studio" lands on Library, which cannot upload; the person must switch to Operate. The progress stream answers 401 with sign-in on. Two vitest tests fail on the release branch too | 4 |
| Cortex (engine) | READY WITH LIMIT | Ran under both installers; survived kill -9. With it down, sign-in answers 403 `gate_unavailable` | Plain message for "engine is down" | 2 |
| OpenVault | READY WITH LIMIT | Ran from source; keys survived backup and restore | Test the published image | 2 |
| Upgrade and rollback | READY WITH LIMIT | One machine: a55d41b0 to this head with data. Spaces made earlier are hidden by the new Space membership rule until the operator runs `netie.py open-spaces` once; then both Spaces, the verified query and the data were back and the ask answered. Rollback was run only before that rule arrived | Cut release tags. Rerun rollback. Team install upgrade not tested | 3 |
| Backup and restore | READY WITH LIMIT | After the independent check's three fixes, rerun on the team install: the daily unit and `--check --keep 1` passed, a real restore removed a later Space and the ask answered, no dump left behind. One-machine restore with Crew passed | That a failed check removes nothing is proven by tests, not on a server. DMS stops while it is copied. Not yet rechecked by someone else. Copying off the server is the customer's job | 1 |
| Security | READY WITH LIMIT | Sign-in on; ports other than nginx on loopback; generated passwords; result files expire after 30 days; `pillow` and `pypdf` bumped | Cortex and OpenVault still have `filelock` CVEs; `pillow` has one with no fix. No signed releases | 4 |
| Licences and ownership | NOT | Cortex and OpenVault are Apache-2.0; `psycopg` is LGPL; no AGPL or PyMuPDF found. The DMS repository is public with no licence file | Owner decides: private or not, and the terms a customer signs | 1 |
| Crew | READY WITH LIMIT (one machine) | `netie.py install --crew` on an upgraded install: sign-in on, anonymous 401, doctor lists it; in the backup, and runs after a restore | Not in the team install; signed-in use not tested; Cortex #594 (sign-in on beyond this machine) not merged | 4 |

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
