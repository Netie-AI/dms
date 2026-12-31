# DEPLOY

## Day-1: which install

- **One Linux machine, to try or pilot (one command):** the next section.
- **Customer install:** the Compose appliance in the next section. An FDE runs it with the `/fde-deploy` skill ([fde/README.md](fde/README.md)).
- **Developer laptop (Windows) only:** `scripts\windows\Start-DMS.bat`, which runs `scripts/windows/Start-DMSStack.ps1` (API `127.0.0.1:8090`, UI `127.0.0.1:3000`). Port 8090 is used on Windows because 8080 is often reserved. It needs `DMS_DB_PASSWORD` (see the developer overlays bullet below). Not for a customer.

There is no `bootstrap.ps1` or `verify.ps1`. The proof is `GET /health`: `"backend":"postgres"` means the database is in use, `"backend":"memory"` means it is not and nothing persists. Neither path needs Kubernetes or Slurm.

## One command (single Linux machine)

For a trial or a pilot on one machine. Everything listens on `127.0.0.1` and runs as your user. No root, Docker or model key is needed once the packages are there. No TLS and no public access: for that use the host install below.

```bash
sudo apt-get install -y git postgresql
curl -LsSf https://astral.sh/uv/install.sh | sh        # then open a new shell
git clone https://github.com/Netie-AI/dms.git && cd dms
python3 scripts/install/netie.py install --sample      # or --file your.csv
```

It checks the machine, fetches Cortex and OpenVault, writes secrets to mode-600 files under `~/netie/secrets`, starts Postgres, OpenVault, Cortex, DMS and Studio (the web page), checks health, creates "First Space" and loads the table. It ends by printing the one address to open, `http://127.0.0.1:8088`. It needs `git`, `uv`, PostgreSQL and Node.js 22. Part way through it asks you to choose the vault passphrase. It is not stored anywhere. Running the command again is safe.

| Then | Command (`N="python3 scripts/install/netie.py"`) |
|------|------|
| After a reboot | `$N start` (asks for the passphrase) |
| Load another file | `$N land --file sales.xlsx --space Sales` |
| Add a model provider key | `OPENVAULT_HOME=~/netie/openvault-home python3 ~/netie/src/openvault/scripts/add_key.py --api http://127.0.0.1:5080 --provider <provider>` |
| What is running | `$N status` |
| What is missing (vault sealed, no provider key, no AI answer, port taken, daily limit used up) | `$N doctor` (sends one very small test message to the model) |
| Add Netie Crew | `$N install --crew`: Crew on `http://127.0.0.1:8020`, sign-in on; the first owner uses the setup code in `~/netie/crew/signin-setup-code.txt` |
| Stop | `$N stop` |
| Remove everything it created | `$N uninstall` |
| Back up (stops the services) | `$N backup /safe/place/dms-backup.tar.gz` then `$N start` |
| Restore on another machine or folder | `$N --data ~/netie restore dms-backup.tar.gz` then `$N install` |
| Upgrade | back up, `git pull` (or check out the release commit), `$N stop`, `$N install`, `$N doctor` |
| Roll back | `$N stop`, `git checkout <previous commit>`, move `~/netie` aside, `$N --data ~/netie restore <backup from before the upgrade>`, `$N install`, `$N doctor`. A newer release may have changed the database, so the old code needs the old backup |

The backup file holds passwords, provider keys (sealed with your vault passphrase) and customer data: keep it encrypted and off the machine. Restore needs the same PostgreSQL major version. Cortex and OpenVault are fetched at the commits this release names in `scripts/install/netie.py`, never from a moving branch.

API sign-in: `admin@netie.local`, password in `~/netie/secrets/admin_password`. Studio is served by `vite preview` on this machine only; for other people to reach it, use the host install with nginx. Questions need a model provider key in OpenVault. It sets `DMS_HARNESS_SEC=1`, so model calls are limited to 200 a day (`install --calls-per-day N`, then `stop` and `start`; see "Keys and OpenVault").

## Appliance (Compose): TLS only, install-time secrets

`deploy/compose/docker-compose.yml` publishes exactly one port, Caddy's **`:8080`**, and Caddy serves **TLS only** on it (BANK-04, [#271](https://github.com/Netie-AI/dms/issues/271)). Studio, `/health`, `/v1/*` and `/api/*` are all behind that one `https://` site. Postgres and the API are internal (`expose` only).

Plain HTTP to `:8080` is **refused**: the TLS listener answers `400 Client sent an HTTP request to an HTTPS server.` and serves nothing. It is not redirected, because a redirect needs a second published port. Port 80 is neither published nor opened inside the container.

Install-time configuration, in `deploy/compose/.env` (gitignored; template `deploy/compose/.env.example`) or the shell:

| Variable | Meaning |
|----------|---------|
| `DMS_DB_PASSWORD` | **Required, no default.** `docker compose up` exits before creating anything without it (unset or empty). Letters, digits and `. _ ~ -` only (it is spliced into `DATABASE_URL`); `openssl rand -hex 24` works. Compose's `:?` rejects unset and empty but **accepts a one-space value**, so do not use one: `Start-DMSStack.ps1` treats empty and whitespace-only as absent, and compose itself is unchanged. Applied when the `dms_pg` volume is first created: changing it later does **not** change the password inside an existing volume (`ALTER USER`, or recreate the volume). A wrong password does not stop the API: by `dms_api/app.py` it falls back to in-memory Spaces, visible as `"backend":"memory"` on `/health`. |
| `DMS_TLS_MODE` | Exactly `internal` (default) or `files`. The ui service's entry command refuses every other value, a glob such as `*` included, and exits before Caddy runs (the value is spliced into the Caddyfile's `import tls_<mode>`, and Caddy alone only warns about a glob that matches nothing). The Caddyfile also sets `local_certs`, so a site can never fall back to a public ACME CA. |
| `DMS_TLS_DIR` | `files` mode: host directory holding `tls.crt` (leaf plus chain, PEM) and `tls.key` (PEM). Mounted read-only at `/etc/caddy/tls`. A missing or unreadable pair makes Caddy refuse to load. Keep it outside the repository; `.gitignore` also ignores `.p12 .pfx .jks .cer .cert` under `deploy/`, and everything in `deploy/compose/tls/`. |
| `DMS_TLS_HOST` | The DNS name or IPv4 address clients use (default `localhost`). The certificate must carry it. Letters, digits, hyphens and dots only; any other value stops the `ui` service before Caddy starts. |
| `DMS_BIND_ADDR` | Host address the one published port binds to. Default `127.0.0.1` (this machine only). To serve other computers set `0.0.0.0` or one NIC's address, with `DMS_TLS_HOST` set. |
| `DMS_USERS_FILE` | **Required.** The sign-in users file (see "Studio sign-in"). Compose refuses to start without it and the API refuses a file with no `user` line. Make it: `printf 'tenant aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa <company>\n' > users.txt; chmod 600 users.txt`, then hash each password with `docker compose run --rm --no-deps -T --entrypoint python api scripts/ops/hash_sso_password.py` and append `user <email> <role> aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa <hash>`, with role `admin` for the first person (who lets others into Spaces) and `steward` or `analyst` after that. Sign-in needs Cortex to be up. |

Why each key exists (hard rule 6: a new key needs a stated swap scenario). None is one of the five ports.

| Key | What it swaps |
|-----|---------------|
| `DMS_DB_PASSWORD` | The database credential: one per install, chosen by the installer, replacing a value that was committed to the repository. |
| `DMS_TLS_MODE`, `DMS_TLS_DIR` | The certificate source: Caddy's internal CA for a sandbox pilot, a bank or internal CA certificate for a bank install. Same appliance, one install-time choice. |
| `DMS_TLS_HOST` | The name the certificate is issued for or must match: `localhost` in a sandbox, the bank's DNS name in production. |
| `DMS_BIND_ADDR` | The interface the appliance listens on: loopback by default, wider for other computers; loopback behind a same-host load balancer or IAP (the prove-host pattern in `docs/DEMO_RUNBOOK.md`), or one NIC. The compose smoke uses it to stay on `127.0.0.1` while verifying the shipped file. |

The `api` image installs `cortex-contract`, which is on no package index (its source is `packages/cortex_contract` in `Netie-AI/Cortex`), so **first** put exactly one wheel that satisfies the pin `>=1.2.0,<2` in `deploy/wheelhouse/` (Cortex main builds 1.12.0; CI builds it into place; a clean-server install has to be handed it until it is published). The image build installs that wheel first, by exact path with no index, and fails if the directory holds zero or more than one; the later install is then constrained to that version, so a `cortex-contract` published to a public index cannot replace it.

Build the wheel in a venv: Ubuntu 24.04's system pip refuses installs (PEP 668) and has no `python` command. On an upgrade, remove the old wheel first, or the build sees two and stops.

```bash
sudo apt-get install -y python3-venv
rm -f deploy/wheelhouse/*.whl
python3 -m venv /tmp/wheelbuild && /tmp/wheelbuild/bin/pip install build
/tmp/wheelbuild/bin/python -m build --wheel --outdir deploy/wheelhouse <cortex checkout>/packages/cortex_contract
```

The containers reach OpenVault and Cortex on the host at `host.docker.internal`, OpenVault on port `5080` (`OPENVAULT_URL` overrides it). Cortex refuses port 5000 for key checks, so do not move OpenVault back there. Both must listen on an address the containers can reach, which on Linux is not `127.0.0.1`; keep that address closed to other machines.

Then:

```bash
cd deploy/compose
cp .env.example .env            # set DMS_DB_PASSWORD and DMS_USERS_FILE; for a bank certificate set DMS_TLS_MODE=files and DMS_TLS_DIR
(cd ../../apps/ui && npm ci && npm run build)    # Caddy serves apps/ui/dist
docker compose up -d --build
```

- **Bank CA or internal CA:** `DMS_TLS_MODE=files`, `DMS_TLS_DIR` pointing at the directory, `DMS_TLS_HOST` set to the name in the certificate's SAN. Rotation is replacing the two files and `docker compose restart ui`.
- **Sandbox pilot:** `DMS_TLS_MODE=internal` (the default). Caddy's own CA signs the certificate. Clients get a trust warning until they trust Caddy's root: `docker compose cp ui:/data/caddy/pki/authorities/local/root.crt ./dms-root.crt`. The root lives in the `caddy_data` volume and survives container re-creates; `down -v` deletes it. Not for a bank install.
- HTTP/3 is off (`servers { protocols h1 h2 }`): the appliance opens no UDP port and sends no `Alt-Svc`.
- Developer overlays: `docker-compose.hostdb.yml` (Postgres on `127.0.0.1:5432`) and the `dev` profile's `api_dev` (`127.0.0.1:8090`) are loopback-only and need `DMS_DB_PASSWORD` too. `api_dev` turns the image's sign-in boot check off because that port is this machine only. `Start-DMSStack.ps1` reads it the way compose reads `.env` (last duplicate wins, inline ` # comment` stripped, quotes honoured) from the shell or `deploy\compose\.env`, and never supplies one; `scripts/windows/Test-GetDmsDbPassword.ps1` pins that.
- The API process runs as uid 1000. New named volumes at `/app/data` and `/app/lake` inherit that. An existing host bind or volume that is not writable by uid 1000 needs `chown -R 1000:1000` on those paths before `up`.

Checked by `scripts/compose_tls_smoke.sh` (CI job `compose-tls-smoke`; needs Docker): compose refuses to start without the password; HTTPS answers `/health`, Studio and `/v1/*`; plain HTTP serves none of them; the only published mapping is one TCP port, `8080`; the container has no `:80`, `:443` or UDP listener and sends no `Alt-Svc`; `files` mode serves the supplied certificate; an empty certificate directory, an unknown mode, and the glob `*` all fail closed. The smoke is hermetic: inert `CORTEX_URL`/`OPENVAULT_URL`, `-f docker-compose.yml` explicit, the port bound to `127.0.0.1`, and `down -v --rmi local` afterwards. `tests/test_bank04_tls_appliance.py` guards the same properties from the config files where Docker is unavailable. CI is the build proof for `apps/api/Dockerfile`.

Not done here: HSTS, client certificates, rate limiting, and a live prove on a clean Linux install (bank bar item 5). Sign-in is on for the appliance and the host launcher (DR-0004 still names the network as the trust boundary for a loopback-only or VPN-only process that is not that install).


### Who sees which Space

With sign-in on (`DMS_SSO=1`), a person reads, asks, exports, lists and changes only the Spaces they are a member of. "Not a member" and "no such Space" get the same answer. Members are kept in Postgres (`dms.space_members`), by sign-in email. The people map on a Space is a directory and makes nobody a member.

- The users file needs at least one `admin`: someone has to let the first person into a Space.
- Whoever makes a Space is its only member.
- An admin sees the member list of every Space and changes it. To read a Space's rows an admin has to be a member too.
- A steward changes the members of the Spaces they are in.
- A person may connect a SQLite or DuckDB file only from the folder `DMS_SQLITE_SOURCE_ROOT` names.
- A one-machine install made before this rule runs `python3 scripts/install/netie.py open-spaces` once: its account becomes an admin and joins every Space that no sign-in user can reach. Spaces that another person belongs to are left alone.
- There is no page for this in Studio yet. With a session token from `POST /v1/auth/login`:

```bash
curl -s https://<host>:8080/v1/space-members -H "Authorization: Bearer $TOKEN"
curl -s https://<host>:8080/v1/space-members -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"space_id":"<space id>","email":"<email>","member":true}'      # false takes them out, at once
```

- **On an upgrade, nobody is a member of a Space made before this.** An admin adds people once, as above.
- The OpenVault service bearer is the deployment, not a person. It keeps access to every Space, so treat it as an administrator's key.
- A Create draft, document, deck, app or signed file belongs to the Space it was made in. Members of that Space read it. The person who made it, or a steward, changes it. One made before this has no Space on record and stays closed.
- Signed out, nobody opens a signing or share link: with sign-in on, the reader needs an account and membership of the Space.
- Some things are closed to signed-in people for now, because their ids are not tied to a Space: pipelines, the company catalog, the admin overview (Studio hides these), and approving an ontology item or version by its id (use the review page). `RULES` in `apps/api/dms_api/space_access.py` is the full list, with the reason for each.

### One data file (Compose)

Cortex runs outside the compose file and answers from the file its own `DMS_WAREHOUSE_DB` names. DMS has to be on that same file. In `deploy/compose/.env`, with the host folder that holds it:

```
DMS_LAKE_DIR=/var/lib/netie/warehouse
DMS_WAREHOUSE_DB=/var/lib/netie/warehouse/dms.duckdb
CORTEX_WAREHOUSE_DB=/var/lib/netie/warehouse/<the file Cortex uses>.duckdb
DMS_ASK_ENGINE_LAKE=1
```

The folder is mounted at the same path inside the container, so one check on the host covers both sides. Run it before `docker compose up`:

```bash
python3 scripts/ops/preflight_engine_lake.py --env-file deploy/compose/.env --cortex-env /etc/netie/cortex.env
```

At each start the api service checks its own side again and refuses a file that is missing or not named by a full path. With `CORTEX_WAREHOUSE_DB` unset it starts and prints a warning that nothing was checked. It cannot see which file Cortex really opened; Cortex does not report that yet (dms#904 part c).

## Presets

Not shipped. This repository has no `deploy/presets/` directory. Do not install
from `deploy/presets/local-appliance.yaml`, `company-server.yaml`, `airgap.yaml`,
or `hpc-slurm.yaml`. The compose file in `deploy/compose/` is the install that
exists today. Upgrade and rollback: `docs/fde/UPGRADE.md`.

## Company server (Helm)

Not shipped. This repository has no `deploy/helm/dms` chart. There is no
`helm upgrade --install` path. Use the compose appliance above until a chart
is added.

## Load balancer

- Compose: **Caddy** on `:8080`, TLS only → Studio from `apps/ui/dist`; `/health`, `/v1/*` and `/api/*` to api `:8080` (see "Appliance (Compose)" above)
- A Kubernetes ingress is not shipped. There is no chart in this repository.

## Slurm

Not shipped. There is no `hpc-slurm` preset in this repository. Slurm is not the HTTP control plane.

## External deps

Set `CORTEX_URL` and `OPENVAULT_URL` to reachable siblings. The compose file does not embed Cortex or OpenVault images.

Beside the compose appliance, run OpenVault on the host, bound to `127.0.0.1` (the host install below). Cortex's `compose.constructor.yml` publishes `8010:8080` on every interface; bind it to `127.0.0.1` before you use it.

## AI ask path (`DMS_PLAIN_PATH`) and its OpenVault key

`DMS_PLAIN_PATH` is on unless its value is the digit `0`. On, a new question goes first to OpenVault role `sql` at `POST {OPENVAULT_URL}/v1/chat/completions`. Tools go in the OpenAI format (`type: function`, `tool_choice: "auto"`, replies read from `choices[0].message.tool_calls`), so OpenVault must route role `sql` to a model that takes OpenAI tool calls (dms#978).

| Variable | Needed for | Notes |
|----------|-----------|-------|
| `DMS_PLAIN_PATH` | the AI ask path | On unless `0`. |
| `OPENVAULT_URL` | the model call | Same value the rest of DMS uses. |
| `OPENVAULT_API_KEY` | the model call | An OpenVault-issued `ov_` key (`dms_core.ov_chat.load_api_key`). If it is unset or does not start with `ov_`, DMS uses `CORTEX_API_KEY` when that starts with `ov_`. Keep it in a mode-600 env file, never on a command line. |
| `DMS_PLAIN_PROMPT_DIR` | optional | Overrides the prompt directory. Default `<install root>/prompts/plain`. The API image copies `prompts/` (`apps/api/Dockerfile`), and a host install reads `/opt/netie/dms/prompts/plain` from the checkout. |

With no `ov_` key or no URL, the AI path does not run and the ask goes on the existing path. That also happens if the first hop is dead within `DMS_PLAIN_FIRST_CALL_S`, and the progress ladder then shows find failed. No figure is invented. On the host install below, the DMS-to-Cortex key (`/etc/netie/dms_cortex_api_key`, exported as `CORTEX_API_KEY`) is an `ov_` key, so the fallback already supplies one. Set `OPENVAULT_API_KEY` only when the model call needs a different key. In the compose appliance, the `api` service passes only `CORTEX_API_KEY` from `deploy/compose/.env`. The NAS demo mode below (`DMS_LLM_DIRECT=1`) needs no key.

## NAS demo mode (no OpenVault seal)

Demo and test only. A customer tenant keeps OpenVault. `DMS_LLM_DIRECT` is off unless the exact digit `1`. A `DMS_TENANT_ID` that is not the demo id (`aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa`) refuses the flag and OpenVault stays the model path.

Swap: customer install leaves the flag unset. The API then requires an `ov_` key and `OPENVAULT_URL` as before.

On the NAS, next to `netie-dms` (the DMS API). The CLI shim is the model path. No provider API keys.

1. Confirm `claude -p` and/or `cursor-agent -p` work as the `netie` user. Do not set `ANTHROPIC_API_KEY`. The shim refuses to start if that variable is present.
2. Start the shim on loopback (host process, preferred):

```bash
DMS_SHIM_CONCURRENCY=2 python3 /opt/netie/dms/tools/cli_shim/server.py --port 8091 --timeout 120 --concurrency 2
```

Or the compose sidecar beside the API:

```bash
docker compose -f tools/cli_shim/docker-compose.yml up -d
```

It binds `127.0.0.1` only. `GET http://127.0.0.1:8091/health` must be `ok`. Logs name backend, failover, and `latency_ms`; they do not print prompt bodies or keys. The shim fails over `claude` to `cursor-agent` on rate limit, timeout, or 5xx. SSE comments (`: progress`) go out while a worker runs so Studio can keep a live step.

3. In `/etc/netie/dms.env` (mode 600):

```bash
DMS_LLM_DIRECT=1
DMS_TENANT_ID=aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa
DMS_LLM_DIRECT_HOPS=http://127.0.0.1:8091/v1|claude,http://127.0.0.1:8091/v1|cursor-agent
DMS_PLAIN_FIRST_CALL_S=30
```

Restart `netie-dms`. Startup must log that `DMS_LLM_DIRECT=1` is on. The API no longer needs an `ov_` key for chat. Default hops (when `DMS_LLM_DIRECT_HOPS` is unset) are the same two shim models. Provider URLs are not appended.

Walk to the next hop on 429, 402, 404, 410, 5xx, or timeout.

Demo questions (warehouse pack): "How much stock is in each warehouse?", "Who are the suppliers?", "What are the warehouse names?"

```bash
python3 /opt/netie/dms/tools/cli_shim/act_as_user.py --api http://127.0.0.1:8090 --shim http://127.0.0.1:8091
```

`--self-check` is the fake-API smoke. A live run records upload, ask, follow-up, and visual (`chart` on the envelope). Issues are listed in the JSON; fix them in a follow-up commit.

## Host install (one Linux VM, systemd)

Postgres, OpenVault, Cortex and DMS on one clean Ubuntu 24.04 VM, all on loopback, with nginx in front for TLS and login. Use it when the customer will not run Docker. An FDE runs it with the `/fde-deploy` skill. The units, launchers and nginx site are shipped in `deploy/systemd/` and `deploy/nginx/`; the commands below render and install them.

### One command

```bash
sudo apt-get install -y postgresql nginx openssl git     # then Node 22 and uv as in step 1
git clone https://github.com/Netie-AI/dms.git && cd dms
sudo python3 scripts/install/server.py install --host studio.customer.example \
     --cert fullchain.pem --key privkey.pem
sudo python3 scripts/install/server.py unseal            # a person chooses the passphrase
sudo python3 scripts/install/server.py install           # finishes
```

It does steps 1 to 7 below, turns sign-in on, starts everything at boot and schedules a daily backup. The certificate is the customer's (from their CA or a public one such as Let's Encrypt): pass the full chain and the key, and repeat the command with new files when it is renewed. Without `--cert` it makes a self-signed certificate, for a trial only.

After a restart the services come back by themselves and the vault stays locked until a person runs `server.py unseal`. Until then `/health` says `degraded` and answers say the vault is locked.

| Backup | Command |
|------|------|
| Daily, 02:30, newest 7 kept, restore-checked | set by `install` (`--backup-dir`, `--keep`); `systemctl list-timers netie-backup.timer` |
| Now | `sudo python3 scripts/install/server.py backup --check` |
| Prove a file restores | `sudo python3 scripts/install/server.py restore-check FILE` |
| Restore | `sudo python3 scripts/install/server.py restore FILE --yes`, then `unseal` with that backup's passphrase |

A backup holds passwords, keys and customer data: copy it off the machine, encrypted. On a new server run `install` first, then `restore`. Old backups are removed only after the new one passes its restore check. A restore changes nothing unless the backup is complete and its database loads; it keeps the previous files in `/var/lib/netie/before-restore-<time>` and the previous database as `dms_before_<time>`; delete both when you are satisfied.

Run from start to finish on a clean Ubuntu 24.04 system container with systemd (2026-12-24, self-signed certificate, stand-in model). Not run on a physical or cloud server.

**Status of the manual steps below: not yet proven on a clean VM (VM-PROVE-01 pending).** The steps were written from the hand-built live stack and checked against the code of DMS, Cortex and OpenVault; the shipped files are checked in CI only for shape (`tests/test_vm_prove_01.py`). A step marked *(run)* was executed as a repro. Nothing else was. The acceptance checklist at the end is the proof; fix this page from what breaks.

| Service | Listens on | Health | Started by |
|---------|-----------|--------|------------|
| Postgres 16 | `127.0.0.1:5432` | `pg_isready` | distro service |
| OpenVault custody API | `127.0.0.1:5080` | `GET /api/healthz` | `netie-openvault.service` |
| Cortex | `127.0.0.1:8010` | `GET /health` | `netie-cortex.service` |
| DMS API | `127.0.0.1:8090` | `GET /health` | `netie-dms.service` |
| nginx | `:443` (TLS), `:80` (redirect) | Studio | distro service |

Request path: browser, then nginx (TLS and login), then DMS `/api/*`, then Cortex, then OpenVault, then the model provider. DMS also calls OpenVault directly with its own service bearer.

Rules for every host:

- **nginx is the only service off loopback.** OpenVault, Cortex, Postgres and DMS bind `127.0.0.1`. Never publish or proxy `5080`, `3010` (OpenVault console), `8010`, `8090` or `5432`. Do not set `OPENVAULT_ALLOW_PUBLIC_BIND`. Step 9 and `scripts/verify/vm_prove.py` scan for this.
- **Vault auto-unlock is disabled on a customer install.** No `ExecStartPost`, timer, DPAPI or file-reading helper unseals OpenVault. An operator unseals it by hand after every restart (step 8). The laptop `Enable-AutoUnlock.ps1` path is a Netie dev convenience and is never installed on a customer host.
- DMS has no per-user login unless `DMS_SSO=1` (DR-0004: the deployment is the actor). With SSO off, nginx must authenticate people (basic auth, an SSO proxy, VPN or IAP).
- One tenant and one Space per company (`docs/fde/RUNBOOK.md`). Extract-only: DMS copies granted tables into DuckDB, and model-written SQL never runs on the source.
- No secret in git, a ticket, a chat, a log, a shell history or a command line. Secrets are mode-600 files owned by `netie`. No IP, hostname, key or tunnel id of a real machine goes into the repository or into these files.
- Set `DMS_HARNESS_SEC=1` (founder decision in `PARKING_LOT.md`: the first customer deploy turns it on). It refuses demo bearers and direct Cursor Create, redacts keys, and checks SQL against the grant set.

### 1. Packages, user and directories

```bash
# apt over IPv4 only: security.ubuntu.com hangs over IPv6 on some networks.
echo 'Acquire::ForceIPv4 "true";' | sudo tee /etc/apt/apt.conf.d/99force-ipv4 >/dev/null
sudo apt-get update
sudo apt-get install -y postgresql nginx apache2-utils age sqlite3 curl git openssl rsync xz-utils python3-venv iproute2
sudo useradd --system --create-home --home-dir /var/lib/netie --shell /usr/sbin/nologin netie
sudo install -d -o netie -g netie -m 750 /opt/netie /opt/netie/bin /var/log/netie
sudo install -d -o netie -g netie -m 700 /etc/netie /var/lib/netie/openvault-home
# uv for every user, in a directory on systemd's PATH
curl -LsSf https://astral.sh/uv/install.sh | sudo env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
/usr/local/bin/uv --version
```

Ubuntu 24.04's `postgresql` package is 16, the version compose and CI use. Ubuntu 22.04 ships 14, which nothing here tests.

**Node 22 from the nodejs.org tarball** (Studio builds with it; the distro `nodejs` is older). Take the current 22.x LTS file name and its `SHASUMS256.txt` from `https://nodejs.org/dist/latest-v22.x/`, and check the hash before unpacking:

```bash
NODE=node-v22.<minor>.<patch>-linux-x64          # fill in from the index page
cd /tmp && curl -fsSLO "https://nodejs.org/dist/latest-v22.x/$NODE.tar.xz" -O "https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt"
grep " $NODE.tar.xz\$" SHASUMS256.txt | sha256sum -c -
sudo tar -C /usr/local --strip-components=1 -xJf "$NODE.tar.xz"
node --version && npm --version
```

(Fill in `<minor>.<patch>` from the index page before you paste. The minimum Node that works is not verified; 22 is what the hand-built stack ran.)

### 2. Database roles

The password is generated once, written to a 600 file, and never printed or put on a command line (`printf` is a shell builtin, so it does not show in `ps`).

```bash
PW="$(openssl rand -hex 24)"
printf 'DMS_DB_PASSWORD=%s\n' "$PW" | sudo tee /etc/netie/db.env >/dev/null
sudo chown netie:netie /etc/netie/db.env && sudo chmod 600 /etc/netie/db.env
{ printf "\\set pw '%s'\n" "$PW"; cat <<'SQL'
DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='dms') THEN CREATE ROLE dms LOGIN; END IF; END $$;
ALTER ROLE dms WITH CREATEROLE PASSWORD :'pw';
DO $$ BEGIN
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='dms_viewer')  THEN CREATE ROLE dms_viewer  NOLOGIN; END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='dms_steward') THEN CREATE ROLE dms_steward NOLOGIN; END IF;
 IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='dms_admin')   THEN CREATE ROLE dms_admin   NOLOGIN; END IF;
END $$;
GRANT dms_viewer, dms_steward, dms_admin TO dms;
CREATE DATABASE dms OWNER dms;
SQL
} | sudo -u postgres psql -v ON_ERROR_STOP=1
unset PW
grep -n '^listen_addresses' /etc/postgresql/16/main/postgresql.conf || echo "listen_addresses is the default (localhost)"
```

Postgres must listen on loopback only (the Ubuntu default is `localhost`). If that grep prints a value other than `'localhost'`, fix it before going on.

Why `CREATEROLE` for now: the first migration (`alembic/versions/0001_dms_control_plane.py:43-53`) runs `CREATE ROLE dms_viewer` and catches only `duplicate_object`. PostgreSQL checks the `CREATEROLE` privilege before it checks whether the role exists, so without it the first migration fails even though the roles are there. Step 7 removes it after the first start. (Reasoned from the order of PostgreSQL's checks, not run.) `pgcrypto` is a trusted extension, so the database owner can create it.

### 3. Code and Python environments

On 2026-12-23 all three repositories cloned without credentials (they were public). If your clone asks for a login, ask Netie for a deploy key or a release bundle. Check out a release tag, not a moving branch, and record the three shas in the tenant sheet.

```bash
sudo -u netie git clone https://github.com/Netie-AI/Cortex.git    /opt/netie/cortex
sudo -u netie git clone https://github.com/Netie-AI/dms.git       /opt/netie/dms
sudo -u netie git clone https://github.com/Netie-AI/OpenVault.git /opt/netie/openvault
sudo -u netie bash -c 'cd /opt/netie/cortex && uv sync --frozen'                 # Cortex venv: /opt/netie/cortex/.venv
sudo -u netie bash -c 'cd /opt/netie/openvault/OpenMW && uv sync --frozen'       # OpenVault venv
sudo -u netie bash -c 'cd /opt/netie/dms && uv venv .venv && uv pip install --python .venv/bin/python \
  ../cortex/packages/cortex_contract \
  -e packages/core -e packages/cortex_client -e packages/executor \
  -e packages/ledger -e packages/ao_vendor -e packages/create_docs -e .'
```

Three Python environments, one per service, so no service imports another's packages. DMS installs `cortex-contract` from the sibling Cortex checkout as a wheel path, never editable (CLAUDE.md rule 2). Without `packages/create_docs`, `DMS_CREATE_DOCS=1` stops the API at start.

**Wheelhouse: nothing downloads at run time.** On a host with no outbound internet, or to make the install repeatable, pre-fetch on a machine that has the network and copy the output over. Keep it outside the repository:

```bash
# on the build machine, using the same Python version and platform as the host
python deploy/wheelhouse/prefetch.py extras     --dest /opt/netie/wheelhouse/extras      # pyodbc, PyMySQL, oracledb, psycopg, pymssql wheels, read from pyproject.toml
python deploy/wheelhouse/prefetch.py extensions --dest /opt/netie/wheelhouse/duckdb-ext  # DuckDB httpfs, iceberg and delta, then a no-network load check
# on the host, offline:
sudo -u netie /opt/netie/dms/.venv/bin/python -m pip install --no-index --find-links /opt/netie/wheelhouse/extras pyodbc PyMySQL oracledb 'psycopg[binary]' pymssql   # only the drivers the customer's sources need
```

DuckDB is pinned `>=1.0,<2` and stays so. **DuckDB reads no environment variable for its extension directory** (to our knowledge; confirm on the VM). It looks in `$HOME/.duckdb/extensions/<duckdb version>/<platform>/`, and the `netie` user's home is `/var/lib/netie`. So install the prefetched files there and the services find them with no setting, no new config key and no code change:

```bash
# the prefetch directory already holds v<version>/<platform>/*.duckdb_extension
sudo -u netie install -d /var/lib/netie/.duckdb/extensions
sudo rsync -a /opt/netie/wheelhouse/duckdb-ext/ /var/lib/netie/.duckdb/extensions/ && sudo chown -R netie:netie /var/lib/netie/.duckdb
sudo -u netie /opt/netie/dms/.venv/bin/python /opt/netie/dms/deploy/wheelhouse/prefetch.py check --dest /var/lib/netie/.duckdb/extensions
```

The `check` loads each extension with auto-install and auto-load off, so it cannot download; a `MISS` means the version or platform on the host differs from the build machine's. Run the fetch with the host's own venv python to avoid that. Source-database drivers are extras: `.[sources]` (SQL Server and MySQL; SQL Server also needs the system package `msodbcsql18`), `.[oracle]`, `.[gauss]`, `.[azure]`.

### 4. Studio

```bash
sudo -u netie bash -c 'cd /opt/netie/dms/apps/ui && npm ci && npm run build'
sudo install -d -m 755 /var/www/netie-studio
sudo rsync -a --delete /opt/netie/dms/apps/ui/dist/ /var/www/netie-studio/
```

The OpenVault console (`/opt/netie/openvault/apps/web`, port 3010) is optional. Keys can be added without it (Keys and OpenVault, below). If you run it, keep it on loopback.

### 5. Settings, steward identity and launchers

`/etc/netie/dms.env` (owner `netie`, mode 600) holds settings only:

```bash
CORTEX_URL=http://127.0.0.1:8010
OPENVAULT_URL=http://127.0.0.1:5080
DMS_OV_SERVICE_TOKEN_FILE=/etc/netie/dms_ov_service_token
DMS_ASK_MODE=live
DMS_DEMO_FALLBACK=0
DMS_ONTO_PG=1          # approvals are saved in Postgres; unset, every approval is refused 409
DMS_HARNESS_SEC=1
DMS_CONNECT_AUTH=1     # required on any host reachable from outside; DMS_HARNESS_SEC=1 implies it
DMS_SSO=1
DMS_SSO_BOOTSTRAP_FILE=/etc/netie/sso_users.txt
DMS_INSIGHTS_TIMEOUT_S=60
CORS_ORIGINS=https://studio.example.com     # your Studio DNS name
# DMS_PLAIN_PATH is on by default; its model call takes the ov_ key from OPENVAULT_API_KEY,
# else CORTEX_API_KEY (the launcher exports it). See "AI ask path" above.
# DMS_TENANT_ID is added in step 7 below; CORTEX_WAREHOUSE_DB and DMS_ASK_ENGINE_LAKE=1 in "Serving file" at the end of this page
# DMS_ACTOR_USER_ID is added just below: the steward
DMS_WAREHOUSE_DB=/var/lib/netie/warehouse/dms.duckdb   # landed customer rows; unset puts them in /opt/netie/dms/data/dms_demo.duckdb
```

`DMS_CONNECT_AUTH=1` (STUDIO-CONNECT-AUTH-01) makes every route that connects the server to a caller-supplied host (`POST /v1/studio/sources/sql`, `POST /v1/spaces/{id}/ontology/derive` with a `source`, `POST /v1/studio/skills/fetch`, `POST /v1/pipeline/webhooks`) refuse an anonymous caller with 401 `connect_auth_required`, before the gate and before any connection. A caller is a verified SSO principal (`DMS_SSO=1`) or the OpenVault service bearer that `/v1/connect` accepts. Set it on any host reachable from outside, even while `DMS_HARNESS_SEC` is off. The Studio SQL form sends no `Authorization` header, so with the switch on and SSO off that form is refused; land SQL sources with the service bearer instead. Only the exact digit `1` turns it on.

**Studio sign-in (STUDIO-SIGNIN-01).** For people to connect a SQL source from the Studio form, turn on `DMS_SSO=1` with a user file:

```
DMS_SSO=1
DMS_SSO_BOOTSTRAP_FILE=/etc/dms/sso-users.txt   # mode 0600, owned by the dms user
DMS_CONNECT_AUTH=1
```

The file holds one `tenant <DMS_TENANT_ID> <company name>` line, then one `user <email> <role> <DMS_TENANT_ID> <hash>` line per person. Use the same tenant id as `DMS_TENANT_ID`, so people see the data the deployment already holds. Make each hash with `printf '%s' '<password>' | python scripts/ops/hash_sso_password.py` (12 characters at least). The file holds hashes, never passwords. Roles: `analyst` may ask; `steward` and `admin` may also connect sources and change things.

With `DMS_SSO=1`, the UI shows a sign-in screen and loads nothing until a person signs in. Every call then carries that person's session, chat included. A Studio SQL connect works for a signed-in steward or admin, and the gate event names that person rather than the deployment. Signed out, it is 401. Sign out ends the session on the server too (`POST /v1/auth/logout`).

**OIDC (Google, Microsoft Entra, Okta).** Optional. `GET /v1/auth/providers` lists which providers are configured (env *names* that are still missing, never secret values). The login page only shows buttons for configured providers. Each provider needs `DMS_OIDC_<NAME>_CLIENT_ID` and either `DMS_OIDC_<NAME>_CLIENT_SECRET` or `DMS_OIDC_<NAME>_CRED_REF` (OpenVault). Entra also needs `DMS_OIDC_ENTRA_TENANT` (the directory UUID). Okta also needs `DMS_OIDC_OKTA_ISSUER` (`https://...`). Authorize uses PKCE S256, `state`, and `nonce`. The callback requires the HttpOnly `dms_oidc_state` cookie to match `state`. When `DMS_OIDC_REDIRECT_URIS` is unset, only the same-origin OIDC callback (scheme + host + port of this request, path `/v1/auth/oidc/<provider>/callback` or `/api/...`) is sent to the IdP, and plain `http://` is loopback only (`127.0.0.1` / `localhost` / `::1`). A spoofed `Host: evil.example` cannot mint `http://evil.example/...`. When set, only those exact URIs are sent. Session cookies are HttpOnly, SameSite=Lax, and Secure when the request is HTTPS or `X-Forwarded-Proto` is `https` (`X-Forwarded-Proto: http` cannot strip Secure). A public tunnel should set `DMS_OIDC_REDIRECT_URIS`.

```
DMS_OIDC_GOOGLE_CLIENT_ID=
DMS_OIDC_GOOGLE_CLIENT_SECRET=          # or DMS_OIDC_GOOGLE_CRED_REF=oidc/google
DMS_OIDC_ENTRA_CLIENT_ID=
DMS_OIDC_ENTRA_TENANT=                  # directory UUID
DMS_OIDC_ENTRA_CRED_REF=oidc/entra
DMS_OIDC_OKTA_CLIENT_ID=
DMS_OIDC_OKTA_ISSUER=https://example.okta.com/oauth2/default
DMS_OIDC_OKTA_CRED_REF=oidc/okta
# DMS_OIDC_REDIRECT_URIS=https://studio.example.com/api/v1/auth/oidc/google/callback
```

**Guest demo (off).** `DMS_GUEST_DEMO_ENABLED=1` (exact digit 1) and `DMS_GUEST_DEMO_SPACE_ID` (a Space UUID). Off, `POST /v1/auth/guest-demo` is 403 and the login page hides "Try Guest Demo". On, that button mints a 30-minute viewer session pinned to that Space, each with its own ephemeral user. It cannot open another Space, `/v1/admin`, `/v1/gov`, `/v1/connect`, `/v1/audit`, `/v1/chat/export*`, `/v1/feedback`, `/v1/runs`, Studio SQL connect, or key routes (403 `guest_demo_forbidden`). Leave it unset on a customer install.

What persists: people do, because they are read from the file at start. Sessions live in process memory for 12 hours, so a restart signs everyone out and they sign in again. No Postgres is needed for sign-in.

Known gaps with SSO on: the Studio ask-stage stream (an EventSource) and the Gov "spend.csv" link cannot send a header, so they get 401. The stage stream turns itself off and the ask still answers.

It has no `DATABASE_URL` line: the launcher builds it from `db.env`. The launcher sources this file, so every line must be valid bash. A `<placeholder>` left in a value is read as a redirect and stops the launcher under `set -e` *(run: `from: No such file or directory`, exit 1)*. Check the file before the first start: `sudo python3 scripts/ops/lint_dms_env.py --env-file /etc/netie/dms.env`. It refuses (exit 1) a placeholder, a line bash would not assign, `DMS_DEMO_FALLBACK` other than `0`, `DMS_AUTH_DISABLED` or `CORTEX_DEV_MODE`, a `DATABASE_URL` line, any `*_API_KEY`, a file where `DMS_SSO` is not exactly `1` or `DMS_SSO_BOOTSTRAP_FILE` is missing, and a file where neither `DMS_CONNECT_AUTH` nor `DMS_HARNESS_SEC` is exactly `1`. It warns when a `DMS_` flag is a word such as `true` or a padded `1`, which most flags read as off. It prints key names and line numbers, never values. The launcher does not run it.

**Steward identity (required).** With the shipped `DMS_ACTOR_USER_ID` default (`bbbbbbbb-...`), every insight confirm, replay and revoke is refused with `steward_identity_unset`, and a value that is not a UUID with `steward_identity_invalid` (`apps/api/dms_api/routes/insight_proof.py`). That identity is the name on the ledger entry (DR-0004: the deployment is the actor), so choose it once per customer, record it in the tenant sheet, and do not reuse another customer's:

```bash
S="$(python3 /opt/netie/dms/scripts/ops/preflight_steward.py --generate)"
printf 'DMS_ACTOR_USER_ID=%s\n' "$S" | sudo tee -a /etc/netie/dms.env >/dev/null; unset S
sudo python3 /opt/netie/dms/scripts/ops/preflight_steward.py --env-file /etc/netie/dms.env    # must print: preflight_steward: ok
```

`start-dms.sh` runs the same check on every start and refuses to start on the default. The check stands in front of the route; it does not change the route.

Install the launchers and units from the repository (only `@NETIE_PREFIX@` and `@NETIE_USER@` are substituted; no secret passes through):

```bash
sudo /opt/netie/dms/deploy/systemd/render.sh /opt/netie 'netie'
sudo grep -n '[<>]' /etc/netie/*.env /opt/netie/bin/*.sh    # must print nothing
```

- `bin/start-dms.sh`: sources `db.env` and `dms.env`, builds `DATABASE_URL`, reads the DMS-to-Cortex key from `/etc/netie/dms_cortex_api_key` when it exists, runs the steward check, runs the engine-lake check (`scripts/ops/preflight_engine_lake.py`, see "Serving file" at the end of this page), runs `run_migrations` (`alembic upgrade head`, idempotent), then serves on `127.0.0.1:8090`. DMS mints its own OpenVault service bearer the first time it needs one (`POST /keys/services` from loopback, `packages/executor/dms_executor/manifest.py:272-291`) and writes it, mode 600, to `DMS_OV_SERVICE_TOKEN_FILE`.
- **Build identity.** `/health` reports the running commit as `build.sha` (40 hex, `unknown`, or `unknown:invalid`), with `build.source` (`env`, `git` or `none`) and `build.dirty` (tracked files differ from that commit; `null` when it cannot be known). It is resolved once when the API starts, never per request. On this install it is automatic: `/opt/netie/dms` is a git checkout owned by `netie`, so DMS runs `git rev-parse HEAD` there at start. Restart `netie-dms` after a `git pull`, or `/health` keeps naming the commit it started on. An install with no `.git` (an image or a tarball) sets `DMS_BUILD_SHA` to the full 40-hex commit (the output of `git rev-parse HEAD` where it was built) in its environment instead; it wins over git, and a value that is not 40 hex is reported as `unknown:invalid`.
- `bin/start-cortex.sh`: sources `/etc/netie/cortex.env`, serves on `127.0.0.1:8010`.
- `bin/start-openvault.sh`: serves the custody API on `127.0.0.1:5080` with the route policy at `/etc/netie/route_policy.json` (from OpenVault `config/route_policy.claude.json`, edited per customer).

Cortex checks every `ov_` key it receives (the `CORTEX_API_KEY` DMS sends) with OpenVault `POST /api/apikeys/verify`, using its own bearer registered under service id `cortex` (Cortex `packs/dms/security/api_auth.py`). Three settings must agree, or every keyed ask is denied with a named reason:

- `CORTEX_OV_SERVICE_TOKEN_FILE`: Cortex's bearer, a mode-600 file (set by the launcher). A file named `admin_token` is refused (`ov_service_token_missing` when unset).
- `CORTEX_OV_VERIFY_URL`: loopback only, never port 5000 (`ov_verify_url_port_5000`). `start-cortex.sh` sets `http://127.0.0.1:5080`, the one OpenVault listener; set it in `/etc/netie/cortex.env` only if you move that listener. This is why OpenVault is not on its own default port 5000 here: with it there, every write answers 403 `gate_refused`.
- `OPENVAULT_VERIFY_SERVICES=cortex` on OpenVault (set by its launcher; default empty, so a service bearer is refused: `ov_verify_unauthorized`).

**Mint the `dms` bearer too** when `DMS_HARNESS_SEC=1`: run the command below with `{"service_id":"dms"}`, writing to the path in `DMS_OV_SERVICE_TOKEN_FILE`.

**Mint the `cortex` bearer** after "Vault set-up" below. It is returned once; this writes it to its file without printing it:

```bash
sudo curl -fsS -X POST http://127.0.0.1:5080/keys/services -H @/etc/netie/ov-admin.hdr \
     -H 'X-OpenVault-Reveal: intentional' -H 'Content-Type: application/json' --data '{"service_id":"cortex"}' \
  | sudo -u netie python3 -c 'import json,os,sys
fd=os.open("/etc/netie/cortex_ov_service_token", os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
os.write(fd, json.load(sys.stdin)["token"].encode()); os.close(fd)'
```

`CORTEX_OV_SERVICE_TOKEN_FILE` must be mode 600. Never set `DMS_AUTH_DISABLED` or `CORTEX_DEV_MODE` on a real host: Cortex refuses the first without the second (`AUTH_DISABLED_WITHOUT_DEV_MODE`).

### 6. nginx (TLS and login)

```bash
sed -e 's|@STUDIO_HOST@|studio.customer.example|g' /opt/netie/dms/deploy/nginx/netie-studio.conf \
  | sudo tee /etc/nginx/sites-available/netie-studio >/dev/null
sudo ln -sf /etc/nginx/sites-available/netie-studio /etc/nginx/sites-enabled/netie-studio
sudo rm -f /etc/nginx/sites-enabled/default                     # the stock site would answer on :80 too
sudo install -d -m 750 /etc/ssl/netie                           # put the customer's tls.crt (leaf plus chain) and tls.key here
sudo nginx -t
```

Sign-in is DMS's own: set `DMS_SSO=1` and `DMS_SSO_BOOTSTRAP_FILE` in `dms.env` (see "Studio sign-in" above; OIDC for Google, Microsoft Entra and Okta is in `apps/api/dms_api/auth_sso.py`). `start-dms.sh` refuses to start without it. There is no switch to turn it off: an install that relied on a proxy login and SSO off must set up users before upgrading. The site config listens on `:443` and `:80` (a redirect) and nothing else.

### 7. First start and tenant

```bash
sudo systemctl enable --now netie-openvault
# step 8: set the passphrase once and unseal, then:
sudo systemctl enable --now netie-cortex netie-dms
sudo systemctl reload nginx
curl -fsS http://127.0.0.1:5080/api/healthz
curl -fsS http://127.0.0.1:8010/health
curl -fsS http://127.0.0.1:8090/health        # "backend":"postgres"; "memory" means the database is not in use
sudo -u postgres psql -c 'ALTER ROLE dms NOCREATEROLE;'    # once the first start has migrated
```

Writes need the whole stack. `/health` can be 200 with `"backend":"postgres"` while nothing can be saved: with Cortex down, `POST /v1/spaces` answers 403 `gate_unavailable`; with no verified `ov_` key (vault set up, DMS key and `cortex` bearer minted) it answers 403 `gate_refused`. So do "Vault set-up" and "Mint the DMS-to-Cortex key" (below) before the first Space. No model or provider key is needed to connect a source and derive its ontology.

If `/health` says `"backend":"memory"`, DMS could not use Postgres (wrong `DATABASE_URL` or password, or Postgres down) and nothing persists. Fix it before going further.

A process whose `DMS_TENANT_ID` is not a row in `dms.tenants` answers tenant writes with HTTP 409 `tenant_not_provisioned`. Provision once per company, from the launcher's own environment, so the password never reaches a command line:

```bash
sudo -u netie bash -c 'set -euo pipefail; cd /opt/netie/dms
  set -a; . /etc/netie/db.env; set +a
  export DATABASE_URL="postgresql://dms:${DMS_DB_PASSWORD}@127.0.0.1:5432/dms" DMS_TENANT_PROVISION=1
  export PYTHONPATH=$PWD/apps/api:$PWD/packages/core:$PWD/packages/cortex_client:$PWD/packages/executor:$PWD/packages/ledger
  .venv/bin/python scripts/ops/provision_tenant.py --tenant-id <uuid> --name "<company>"'
```

It inserts the tenant row and a default compute pool, creates no key, grant, user or credential, and a rerun is a no-op. Set `DMS_TENANT_ID` to that uuid in `dms.env` and `sudo systemctl restart netie-dms`. Connecting the customer's databases, grants and the ontology are `docs/fde/RUNBOOK.md` (the `/fde-ontologise` skill).

### 8. Unseal the vault (an operator, every restart)

OpenVault starts sealed once a passphrase is set. While sealed, custody reads and writes return 403 and routing fails closed, so Cortex and DMS answer nothing useful. **An operator unseals it by hand after every restart of `netie-openvault` and every reboot.** Auto-unlock is off on a customer install: do not add an `ExecStartPost`, a timer or a script that reads the passphrase file. The commands are under "Vault set-up" in Keys and OpenVault, below. Order: start OpenVault, set the passphrase once, unseal, then start Cortex and DMS.

### 9. Port scan and prove

```bash
sudo ss -H -ltnp                                  # every TCP listener with its process
```

Only nginx may appear on a non-loopback address. `sshd` on `:22` will show too: close it to the network, or name it with `--allow-port 22` below so the report records the exception. UDP listeners (DHCP client, resolver) are listed by `ss -H -lunp` and are not part of the check. Then run the one prove script as root against the running stack (`CORTEX_BASE_URL` and the other armed settings are those of `grade52.py --armed`):

```bash
sudo -u netie /opt/netie/dms/.venv/bin/python scripts/verify/vm_prove.py --out /var/log/netie/vm_prove --estate-pack /srv/netie/estate10
```

It runs the live 52, the ESTATE-10 pack and `scripts/verify/scale_smoke.py` at 1,000,000 rows, scans the listeners, and writes `vm_prove.json` with WRONG, correct, p50, p95 and cost. Exit 1 when WRONG is above 0, when a scale_smoke p95 is over 2x the recorded 47/112/379 ms (1/5/20 concurrent), or when anything but nginx listens off loopback. A measurement that could not run is a failure. Cost not stamped on an answer is reported as `cost_unknown`, never as 0. Reading the listeners of other users needs root; run it with `sudo` if `ss` shows no process names. Until a live model call is allowed, add `--no-model --expect-sha <deployed 40-hex DMS commit>` (and drop `--estate-pack`): it runs only the health, `build.sha`, `dirty`, Postgres backend, connect-auth 401, scale_smoke and listener checks, makes no model call, and writes `vm_prove.no_model.json`, whose `ok` is never a full prove.

### Acceptance checklist (VM-PROVE-01, #635)

Following this page only, on a clean Ubuntu 24.04 VM:

- [ ] `/health` is green on DMS (`:8090`), Cortex (`:8010`) and OpenVault (`/api/healthz`, `:5080`) within 60 minutes of the first command.
- [ ] `DMS_CONNECT_AUTH=1` (or `DMS_HARNESS_SEC=1`) is set: `curl -s -X POST http://127.0.0.1:8090/v1/studio/sources/sql -H 'Content-Type: application/json' -d '{"kind":"postgresql","host":"192.0.2.1","database":"x","user":"x"}'` answers 401 `connect_auth_required` and opens no connection. Required on any host reachable from outside.
- [ ] DMS `/health` `build.sha` is the 40-hex commit you deployed (`git -C /opt/netie/dms rev-parse HEAD`), not `unknown`, and `build.dirty` is `false`.
- [ ] A port scan shows only nginx off loopback (`vm_prove.json` `ports`, and `ss -H -ltnp`).
- [ ] The live 52 reports WRONG 0, with p50 and cost in `vm_prove.json`. ESTATE-10 reports WRONG 0.
- [ ] `scale_smoke` at 1,000,000 rows has p95 within 2x of 47/112/379 ms at 1/5/20 concurrent.
- [ ] An insight approve (confirm) succeeds on the fresh install: no `steward_identity_unset`.
- [ ] No download happened at run time (DuckDB extensions loaded from `/var/lib/netie/.duckdb/extensions`; no outbound fetch from the DMS or Cortex process).
- [ ] The vault was unsealed by an operator, and nothing on the host unseals it by itself.

Not yet proven on a clean VM (VM-PROVE-01 pending): every box above.

## Uninstall (host install)

Nothing uninstalls itself. These commands remove what the steps above created, **including every landed row, stored key and backup left under these paths**. Take the backup below first. Written from the steps above, not run.

```bash
sudo systemctl disable --now netie-dms netie-cortex netie-openvault
sudo rm -f /etc/systemd/system/netie-{dms,cortex,openvault}.service && sudo systemctl daemon-reload
sudo rm -f /etc/nginx/sites-enabled/netie-studio /etc/nginx/sites-available/netie-studio /etc/nginx/netie.htpasswd && sudo systemctl reload nginx
sudo -u postgres dropdb dms
sudo -u postgres psql -c 'DROP ROLE dms; DROP ROLE dms_viewer; DROP ROLE dms_steward; DROP ROLE dms_admin;'
sudo rm -rf /opt/netie /etc/netie /var/lib/netie /var/log/netie /var/www/netie-studio /etc/ssl/netie
sudo userdel netie
```

Left on purpose: the apt packages, `uv` and Node under `/usr/local`, and `/etc/apt/apt.conf.d/99force-ipv4`. Remove them by hand if nothing else uses them.

## Size on a small machine

Measured 2026-12-23 on 4 CPUs, 4 GB RAM, Ubuntu 22.04, no model: about 2 GB of disk for the three checkouts, their Python environments and a database (Studio's `node_modules` adds about 130 MB); resident memory about 260 MB DMS, 90 MB Cortex, 180 MB for two OpenVault listeners; each service started in under 3 s; a 8,500-row SQLite source landed with its ontology in about 4 s and a 61,000-row one in about 6 s.

## Keys and OpenVault

- Provider keys live only in OpenVault (sealed `keys.db` under `OPENVAULT_HOME`, master key wrapped by your passphrase). Custody routes answer loopback only and are audited.
- DMS and Cortex hold only OpenVault-issued bearers, each a mode-600 file: the DMS service bearer (`DMS_OV_SERVICE_TOKEN_FILE`, minted by DMS), the DMS-to-Cortex key (`/etc/netie/dms_cortex_api_key`, exported as `CORTEX_API_KEY`), and Cortex's verify bearer (`CORTEX_OV_SERVICE_TOKEN_FILE`).
- One DMS code path still reads a provider key from the environment: `DMS_CREATE_GENERATOR=cursor_api` reads `CURSOR_API_KEY`. Leave it unset. `DMS_HARNESS_SEC=1` refuses it (`cursor_direct_refused`). The `DMS_CCA_PROPOSER=anthropic` recogniser, which read `ANTHROPIC_API_KEY`, was removed by EGRESS-GATE-01 (F-TBD-69): that value now fails with `ProposerUnavailable`, and no DMS code reads `ANTHROPIC_API_KEY`.
- Models are routed by role, with hard USD caps, in the route policy file (`OPENVAULT_ROUTE_POLICY`, read per request). A paid model with no price is refused (`cost_unknown`), and a call that would pass a cap is refused with 402 `budget_exceeded` instead of moving to another model. DMS never names a model.
- With `DMS_HARNESS_SEC=1`, DMS limits its model calls per tenant per UTC day (HARNESS-BUDGET-01). `DMS_BUDGET_CALLS_PER_DAY` sets the number (default 200; `0` allows none; a value that is not a whole number allows none). Past it the ask says the daily limit is used up and gives no figure. The count is kept in `model_calls.sqlite` beside `DMS_WAREHOUSE_DB` (`~/.dms` when unset, which in a container is lost when the container is replaced). One ask can use several calls. It counts the calls DMS sends and its Cortex generate requests, not calls Cortex makes on its own. OpenVault has no tenant budget route today (founder decision F23); if it serves one, its answer is used instead. The per-route USD caps in the OpenVault route policy (above) still apply.
- The budget check reads DMS's OpenVault service bearer (`DMS_OV_SERVICE_TOKEN_FILE`). Without it every model call is refused, so mint it at install time (below), not at first use.

**Vault set-up.** OpenVault writes its admin token to `$OPENVAULT_HOME/admin_token` (mode 600). The passphrase is yours. Generate it into a mode-600 file, and keep one offline copy where the customer keeps recovery secrets: without it a restored vault cannot be unsealed. Nothing on the host reads this file by itself (auto-unlock is off, step 8): the operator reads it, or types the passphrase, to unseal. A copy on the host means anyone with root there can unseal; on a stricter install keep it off the host and type it. A header file keeps the admin token off command lines and out of `ps`:

```bash
P="$(openssl rand -hex 32)"
printf '{"passphrase": "%s"}\n' "$P" | sudo tee /etc/netie/passphrase.json >/dev/null && sudo chmod 600 /etc/netie/passphrase.json
unset P
printf 'X-OpenVault-Admin: %s\n' "$(sudo cat /var/lib/netie/openvault-home/admin_token)" \
  | sudo tee /etc/netie/ov-admin.hdr >/dev/null && sudo chmod 600 /etc/netie/ov-admin.hdr
H=/etc/netie/ov-admin.hdr; OV=http://127.0.0.1:5080
sudo curl -fsS "$OV/api/vault/status" -H @$H                  # sealed? passphrase configured?
sudo curl -fsS -X POST "$OV/api/vault/passphrase" -H @$H -H 'Content-Type: application/json' --data @/etc/netie/passphrase.json   # once
sudo curl -fsS -X POST "$OV/api/vault/unseal"     -H @$H -H 'Content-Type: application/json' --data @/etc/netie/passphrase.json   # after every restart
```

**Add a provider key.** The script prompts with `getpass`, talks to loopback only, and uses only the standard library. It finds the admin token through `OPENVAULT_HOME`, so run it as `netie` with that set:

```bash
sudo -u netie env OPENVAULT_HOME=/var/lib/netie/openvault-home python3 /opt/netie/openvault/scripts/add_key.py --api http://127.0.0.1:5080 --provider <provider>
# rotate: same command with --rotate <key-id>
```

**Mint the DMS-to-Cortex key.** `POST /api/apikeys` returns the token exactly once. Write it straight to its file and print only the key id:

```bash
sudo curl -fsS -X POST "$OV/api/apikeys" -H @$H -H 'Content-Type: application/json' \
     --data '{"label":"dms-cortex","tier":"free"}' \
  | sudo -u netie python3 -c 'import json,os,sys
b=json.load(sys.stdin); fd=os.open("/etc/netie/dms_cortex_api_key", os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
os.write(fd, b["token"].encode()); os.close(fd); print(b["key"]["key_id"])'
```

Then set a USD cap for that caller in the route policy and restart DMS.

**Service minting reach.** `POST /keys/services` answers loopback, any CIDR listed in `OPENVAULT_SERVICES_ALLOW`, and one built-in private peer address that the code default keeps for Netie's own prove host (OpenVault `openmw/openvault/app.py:209-214`). On a customer host, make sure no other machine can reach port 5080 at all; then that default cannot be used. Open gap: a customer build should not carry the built-in peer.

## Backups and restore

| Item | How | Notes |
|------|-----|-------|
| Postgres (`dms` database and the roles) | `pg_dump -Fc dms` and `pg_dumpall --globals-only`, as the postgres superuser | Tables use `FORCE ROW LEVEL SECURITY`, so dump as the superuser. |
| OpenVault home | `tar` of the whole directory, while OpenVault is stopped or idle | The wrapped master key, admin token, `keys.db` and audit. Without it, every stored provider key is lost. |
| `/etc/netie` (bearer and settings files) | copy separately, encrypted | Not in the database dump. Re-minting a bearer is a key change. |
| DuckDB lakes | optional | A copy of customer data that can be re-pulled. Back it up if a re-pull is slow or the source is gone. |

A minimal nightly job, run as root to storage you control (not run):

```bash
set -euo pipefail
OPENVAULT_HOME=/var/lib/netie/openvault-home
D=$(date +%F-%H%M); W=$(mktemp -d); chmod 700 "$W"
sudo -u postgres pg_dumpall --globals-only > "$W/globals.sql"
sudo -u postgres pg_dump -Fc dms > "$W/dms.dump"
tar -C "$(dirname "$OPENVAULT_HOME")" -czf "$W/openvault-home.tar.gz" "$(basename "$OPENVAULT_HOME")"
tar -C /etc -czf "$W/etc-netie.tar.gz" --exclude=netie/passphrase.json netie   # the passphrase stays out of the bundle
tar -C "$W" -cf - . | age -r "$(cat /etc/netie/backup.pub)" > "/backups/netie-$D.tar.age"
sha256sum "/backups/netie-$D.tar.age" > "/backups/netie-$D.tar.age.sha256"
rm -rf "$W"
```

Keep the age identity (private key) somewhere the backup destination cannot reach: anyone who holds both can open every backup.

Restore. Never restore over a live cluster or a live OpenVault home unless you mean to replace them. `/tmp/restore` stays root-only, so the database steps read the files through root's shell redirect instead of opening them as `postgres` (not run, except where marked):

```bash
set -euo pipefail
B=/backups/netie-2026-01-31-0330.tar.age        # the bundle you restore
sudo sha256sum -c "$B.sha256"                   # before decrypting
sudo install -d -m 700 /tmp/restore
sudo age -d -i /secure/backup-age.key -o /tmp/restore/bundle.tar "$B"
sudo tar -C /tmp/restore -xf /tmp/restore/bundle.tar

# 1. Scratch check first (does not touch the live database). Compare row counts, then drop it.
sudo -u postgres createdb dms_restore_check
sudo cat /tmp/restore/dms.dump | sudo -u postgres pg_restore --no-owner --no-privileges -d dms_restore_check

# 2. Real recovery onto an empty cluster. globals.sql starts with CREATE ROLE postgres,
#    which already exists, so do not stop on errors here: expect exactly that one error.
sudo cat /tmp/restore/globals.sql | sudo -u postgres psql -q
sudo -u postgres createdb -O dms dms
sudo cat /tmp/restore/dms.dump | sudo -u postgres pg_restore -d dms     # keeps the owners: the roles exist now

# 3. OpenVault home. The archive holds the directory itself, so extract into its parent.
sudo systemctl stop netie-openvault
if [ -e /var/lib/netie/openvault-home ]; then sudo mv /var/lib/netie/openvault-home /var/lib/netie/openvault-home.before-restore; fi
sudo tar -C /var/lib/netie -xzf /tmp/restore/openvault-home.tar.gz
sudo chown -R netie:netie /var/lib/netie/openvault-home && sudo chmod 700 /var/lib/netie/openvault-home
sudo systemctl start netie-openvault           # then unseal

# 4. The unpacked tree holds decrypted vault files.
sudo rm -rf /tmp/restore
```

Step 3 *(run)*: extracting into the parent puts the vault files back in `/var/lib/netie/openvault-home`. Extracting into `/tmp/restore` instead leaves the vault directory empty, and the clean-up then deletes the only copy. Restore `/etc/netie` from `etc-netie.tar.gz` the same way (`tar -C /etc`), and put the passphrase file back from its offline copy. A restore you have not tested is not a backup: run the scratch check after every change to the backup job.

## Upgrades (host)

Order: back up, then OpenVault, then Cortex, then DMS. DMS and Cortex stay on the same `cortex-contract` major (1.x).

1. Back up and run the restore scratch check.
2. Precheck with the FDE upgrade kit: `DMS_FDE_KIT=1 python scripts/fde/kits/upgrade.py --engagement <dir>/ --phase precheck --target <sha>`. Exit 0 only when every check passes (1 FAIL or a skipped required check, 2 bad input, 3 BLOCKED). It never deploys or migrates a customer database. See `docs/fde/UPGRADE.md`.
3. Stop DMS, `git fetch`, check out the target, re-run the install line in host install step 3, rebuild Studio (step 4), start DMS. Alembic runs on start. Find the head with `alembic heads` on the target sha; do not trust a revision number written in a document.
4. Verify: `GET /health`, then `--phase verify`. Today K9.10 and K9.11 are always SKIPPED, because `scripts/fde/kits/inspect.py` and `accuracy.py` are not in the tree (`scripts/fde/kits/upgrade.py:1660-1668`), so verify cannot PASS yet. Do not call it PASS. Record the held-out run you did instead (`scripts/verify/fde_scenarios.py --live`, WRONG = 0) and make the cutover a written decision.
5. Rollback: `docs/fde/UPGRADE.md`, Rollback. Downgrade Alembic from the current checkout first, then check out the previous sha: the older tree does not have the newer revision files, and the launcher migrates under `set -e`, so the old code will not start the other way round. Keep the previous checkout until verify passes.

Compose: `rm -f deploy/wheelhouse/*.whl`, rebuild the wheel and `apps/ui/dist`, then `docker compose up -d --build`.

## Health checks and troubleshooting

| Check | Command | Healthy |
|-------|---------|---------|
| Postgres | `pg_isready -h 127.0.0.1 -p 5432` | accepting connections |
| OpenVault | `curl -fsS http://127.0.0.1:5080/api/healthz` | 200 |
| Vault sealed? | `GET /api/vault/status` with the admin header | `"sealed": false` |
| Cortex | `curl -fsS http://127.0.0.1:8010/health` | 200 |
| DMS | `curl -fsS http://127.0.0.1:8090/health` | 200, `"backend":"postgres"`, `"database_configured":true`, `build.sha` is the deployed commit |
| Through nginx | `https://<STUDIO_HOST>/health` | 200 |

DMS `/health` also probes Cortex, and OpenVault at `/api/healthz` (then `/health`, `/keys/jwks`, `/api/health`), and reports the contract pin. Watch OpenVault spend per role against the caps, disk for the DuckDB lakes, and the age of the newest backup.

| Symptom | Cause and fix |
|---------|---------------|
| `/health` says `"backend":"memory"` | DMS cannot use Postgres: wrong `DATABASE_URL` or password, or Postgres down. Nothing persists until fixed. |
| The DMS launcher exits at once with `No such file or directory` | A line in `dms.env` is not valid bash (a `<placeholder>` is read as a redirect). |
| First start fails creating `dms_viewer` | `dms` lacks `CREATEROLE` for the first migration (step 2). |
| Every ask fails `cortex_key_missing` | `CORTEX_API_KEY` is empty with `DMS_ASK_MODE=live`. Mint the DMS-to-Cortex key and restart DMS. |
| Cortex denies with `ov_service_token_missing`, `ov_verify_url_port_5000`, `ov_verify_unauthorized` or `ov_verify_unreachable` | The Cortex-to-OpenVault verify settings disagree (step 5). |
| 402 or `budget_exceeded` | A hard cap was hit, by design. Raising it is a key and cap change: follow the approval process. |
| 403 `vault is sealed`, or nothing answers a model call after a reboot | Unseal. |
| 409 `tenant_not_provisioned` on `POST /v1/spaces` | Provision the tenant (step 7). |
| `connect_api_disabled`, or a source kind rejected as unknown | The flag is off. Engine flags (`DMS_CONNECT_ORACLE`, `DMS_CONNECT_GAUSS`) take only the digit `1`; `DMS_CONNECT_API` and `DMS_CONNECT_V2` also take `true`, `yes` and `on`. |
| Connections and grants gone after a restart | `DMS_CONNECT_V2` is off, so they lived in process memory. |
| `auth_method_unsupported` on Gauss | openGauss SHA-256 auth with stock libpq: use the openGauss driver or an MD5 user. |
| 502 from nginx on long asks | Keep `proxy_buffering off` and a long `proxy_read_timeout`. |
| OpenVault reachable from another machine | Rebind to `127.0.0.1`, firewall 5080 and 3010, and treat the keys as exposed: rotate them. |

## Customer cloud and air-gapped (guidance, not run)

No Helm chart, Terraform or cloud preset exists. On AWS, Azure or GCP, run the host install on one VM in a private subnet. In front, put the provider's TLS load balancer (ALB with ACM, Application Gateway or Front Door, or Google's HTTPS load balancer; IAP gives per-user login without `DMS_SSO`). Allow inbound 443 only, from the customer's range. Allow egress only from the OpenVault process to the chosen model providers. Reach the source database over peering or VPN. A managed Postgres (RDS, Azure Flexible Server, Cloud SQL) works if `pgcrypto` is allowed; there is no superuser, so pre-create the three roles as in step 2. The DuckDB lakes are a copy of customer data on local disk: pick the region and disk encryption with the customer.

Air-gapped is a procedure, not a product (`deploy/presets/airgap.yaml` does not exist):

- Build the virtualenvs and Studio on a connected host with the same OS image, the same Python minor version and the same absolute paths, then carry `/opt/netie` across as a tarball with a `SHA256SUMS` file. Virtualenvs are not relocatable.
- Mint every bearer on the target host. Never carry one in the media.
- Use the customer's CA for TLS, and point the host at an internal time source: tokens and SSO sessions break without NTP.
- Models: OpenVault's local hop talks to a loopback OpenAI-compatible server (llama.cpp or Ollama) through `OPENVAULT_LOCAL_BASE_URL` and `OPENVAULT_LOCAL_MODEL`. Give it a loopback port nothing else uses (8080 is Caddy's in compose and Cortex's default verify port). DMS routes by role, and a request that names a role together with `local_only` is refused (422 `openvault_role_conflict`), so put the local model in the route policy for the roles you want local. The default local model is a plumbing test, and accuracy on any local model is not measured: re-prove WRONG = 0 on the customer's held-out pack for the model they can host.
- Leave `DMS_CREATE` off unless an in-network generator exists.

## What is not verified

- The host install end to end on a clean VM (VM-PROVE-01 pending): every step above except the two marked *(run)*, and the files under `deploy/systemd/`, `deploy/nginx/` and `deploy/wheelhouse/prefetch.py`.
- The compose appliance on a customer machine and any real ask through it. CI proves the TLS and config contract only.
- The systemd units as installed, certbot, and SSO on a live identity provider. There is no unseal helper by design (an operator unseals).
- The minimum Node version the front ends need (22 is what ran).
- That DuckDB reads no extension-directory environment variable (the home-directory path is documented instead).
- Everything under "Customer cloud and air-gapped".
- The backup job and the database restore steps.

## Serving file (engine lake, F-TBD-123a)

DMS and Cortex must name one serving DuckDB file. Cortex executes every answer's SQL on the file its own process reads as `DMS_WAREHOUSE_DB`; DMS rechecks answers on the file `CORTEX_WAREHOUSE_DB` names, and syncs uploaded (bronze) tables into it after each ingest. `bin/start-dms.sh` runs `scripts/ops/preflight_engine_lake.py` after sourcing `dms.env` and refuses to start, by name, unless:

- `dms.env` sets `CORTEX_WAREHOUSE_DB` to an absolute path of an existing file (`engine_lake_not_named`, `engine_lake_relative`, `engine_lake_missing`);
- `dms.env` sets `DMS_ASK_ENGINE_LAKE=1`, the digit only (`engine_lake_flag_off`);
- `cortex.env` sets `DMS_WAREHOUSE_DB` to a literal path that resolves to the same file (`cortex_lake_not_named`, `cortex_lake_not_literal`, `engine_lake_mismatch`).

Both units may write under `/var/lib/netie` (`ReadWritePaths` in `deploy/systemd/`). Create the file once, as `netie`, after step 5 and before step 7 (first start):

```bash
sudo -u netie install -d -m 750 /var/lib/netie/warehouse     # also holds DMS_WAREHOUSE_DB (step 5), a second file
sudo -u netie /opt/netie/dms/.venv/bin/python -c "import duckdb; duckdb.connect('/var/lib/netie/warehouse/serving.duckdb').close()"
printf 'DMS_WAREHOUSE_DB=%s\n' /var/lib/netie/warehouse/serving.duckdb | sudo tee -a /etc/netie/cortex.env >/dev/null
printf '%s\n' 'CORTEX_WAREHOUSE_DB=/var/lib/netie/warehouse/serving.duckdb' 'DMS_ASK_ENGINE_LAKE=1' | sudo tee -a /etc/netie/dms.env >/dev/null
sudo -u netie bash -c 'set -a; . /etc/netie/dms.env; set +a; /opt/netie/dms/.venv/bin/python /opt/netie/dms/scripts/ops/preflight_engine_lake.py --cortex-env /etc/netie/cortex.env'    # must print: preflight_engine_lake: ok
```

The check is the operator's claim checked at start, not Cortex reporting its own file (F-TBD-123 part c, parked). The compose files and `scripts/windows/Start-DMSStack.ps1` do not run this check (dms#904).
