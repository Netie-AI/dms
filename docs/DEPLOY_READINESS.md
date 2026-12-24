# Deployment readiness, 2026-12-24

Tested: `claude/release-20261224` (aa79937c, #1091) plus the fixes on `claude/deploy-ready` (#1092), with Cortex a419d6d and OpenVault 57c8cde built from source.

**Verdict.** Good for a supervised pilot on one Linux machine, used by someone sitting at that machine, after #1091 and #1092 merge. Not ready to sell as something a customer installs and leaves running for a team.

**What was not tested.** No real AI model: every answer came from a STAND-IN model with fixed replies, so this says nothing about answer accuracy. The Compose appliance and the OpenVault image were not run (the test machine could not reach a container registry). The host install with systemd and nginx was not run. Studio was not clicked through in a browser.

Hours are rough estimates of agent working time to close the gap, not counting review or founder decisions.

| Component | State | Evidence | Fix | Hours |
|---|---|---|---|---|
| DMS one-machine install (`netie.py`) | READY WITH LIMIT | From zero on a laptop VM and on a cloud machine; doctor all green; first Space; figures matched the file | Loopback only, so staff on other computers cannot use it. No start at boot; a person types the vault passphrase after every restart | 6 |
| DMS host install (systemd, nginx, TLS) | NOT (unproven) | Never run end to end | Run it on a clean server; this is the path a team needs | 6 |
| DMS Compose appliance | NOT | Not run. The compose file does not pass `DMS_SSO` to the API, so sign-in cannot be turned on; Caddy listens on all interfaces | Pass sign-in settings and the user file through; refuse to start open; test with Docker | 5 |
| Cortex (engine) | READY WITH LIMIT | Ran under the installer; survived kill -9. With it down, sign-in answers 403 `gate_unavailable` | Plain message for "engine is down" | 2 |
| OpenVault | READY WITH LIMIT | Ran from source; keys survived backup and restore. `/health` says ok while the vault is locked | Show "vault locked" in health and in the ask message; test the published image | 4 |
| Studio (web page) | READY WITH LIMIT | Page and sign-in answered over HTTP; served by `vite preview` | Serve with nginx or the API; browser walk-through | 4 |
| Upgrade and rollback | READY WITH LIMIT | a55d41b0 to release and back, with data: Spaces, members, verified query, ask audit, tables all kept. No schema change between the two | There are no release tags; cut them. Re-test when a migration is added, because rollback then needs a restore | 2 |
| Backup and restore | READY WITH LIMIT | Restored as another user with the original moved away: state compare identical, ask answered, same vault passphrase | Stops the service; no schedule; same PostgreSQL major version | 3 |
| Security | READY WITH LIMIT | One-machine install: sign-in on, every API route except `/health` answers 401, generated passwords, ports on loopback, secrets mode 600, none of them found in logs | No TLS there (loopback). Result files are never deleted. `pillow` 11.3.0 and `pypdf` 6.21.4 have published CVEs; Cortex and OpenVault have a few too (`filelock`, `pillow`, `opentelemetry-api`) | 5 |
| Licences and ownership | NOT | Cortex and OpenVault are Apache-2.0. `psycopg` is LGPL (fine when not modified). No AGPL or PyMuPDF in the three installed environments or Studio. The DMS repository is public and has no licence file | Owner decides: private or not, and the terms a customer signs | 1 |
| Crew | NOT for a customer yet | With `CREW_SIGNIN=1`: every page asked anonymously answered 401, restarts after kill -9, backup, check and restore worked | Sign-in is off unless set; database files are readable by other users of the machine; no one-command install; signed-in use not tested | 6 |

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
| Vault locked while running | "The AI model did not answer"; doctor says the vault is locked | Same |
| Disk full | "Today's limit of AI calls is used up" (wrong) | "This server cannot write to its disk", no figure; doctor warns |

No wrong figure was shown in any of these.

## Fixed on `claude/deploy-ready`

1. Every question abstained when `/tmp/dms_results` belonged to another user. Result files now live in the data folder.
2. A dead database and a full disk are reported as what they are.
3. Cortex and OpenVault are pinned to commits, so a change on their main branch cannot break a new install. An upgrade moves them to the new pins.
4. An upgrade rebuilds Studio (it kept serving the old page).
5. `netie.py backup` and `restore`.

## To stay deployable after the next AI change

1. Cut a tag for each release and record the three commits in it.
2. Run this from-zero install and the sample question in CI, on every release branch. Today full CI only runs on pull requests to `main`.
3. Keep the pins; change them only in a pull request that runs the install.

## Crew rule 5 (cortex #575)

No decision is waiting. #575 was replaced by #578, which is merged: AI keys go to OpenVault, so sign-in needs no exception to rule 5. #575 can be closed.
