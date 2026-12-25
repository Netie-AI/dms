# Operate Netie on one server

Team install: DMS, Cortex, OpenVault and Crew on one Ubuntu 24.04 server. DMS is `https://HOST`, Crew is `https://HOST:8443`, both with sign-in. First set-up of the server's packages: [DEPLOY.md](DEPLOY.md), "Host install" step 1.

Run everything from the DMS checkout. `S="sudo python3 scripts/install/server.py"`.

## Install

1. `$S install --host HOST --cert fullchain.pem --key privkey.pem`
2. It asks for a vault passphrase. Choose one and keep it off the server. Nothing stores it. Run from a script with no terminal, it stops instead: run `$S unseal`, then the install again.
3. DMS sign-in: `admin@netie.local`, password in `/etc/netie/admin_password`.
4. Crew owner: open `https://HOST:8443`, use the code from `sudo cat /var/lib/netie/crew/signin-setup-code.txt`.
5. Add a model provider key in OpenVault (DEPLOY.md, "Keys and OpenVault"). Without one there are no answers.

## How many people

`$S install --people 12` (1 to 500) sets how many model calls a day DMS allows: 150 per person, about 50 questions each. A new install without it uses 12. An upgrade without it keeps the limit you have, so a tighter one stays. The money cap in `/etc/netie/route_policy.json` (`caps.callers.dms.daily_usd`, 20 dollars) is not touched.

At most 60 questions are in hand at once (`DMS_ASK_MAX_IN_FLIGHT`). The next one is told "Too many questions are waiting right now". A closed browser gives up its place and no further model call is made for it.

The install also lets one model call take 30 s on the first try and a whole question 120 s (`DMS_PLAIN_FIRST_CALL_S`, `DMS_SERVING_DEADLINE_S`): the app's own 3 s and 24.55 s fail every question on a model that takes a few seconds a call. A dead OpenVault is therefore noticed after 30 s, not 3.

OpenVault also checks Cortex's key at most 60 times a minute, a fixed limit. Above about 60 questions a minute some are refused (`gate_refused`).

The team shares one OpenVault key at the `service` tier: 120 model calls and 400,000 tokens a minute, about 40 questions a minute at three model calls each. Above that a question waits in line, turns go person by person, and after 90 seconds (`DMS_BUSY_WAIT_S` in `/etc/netie/dms.env`) it says the service is busy. A higher limit is not a setting today.

## Unlock (after every restart)

`$S unseal`. Until then people can sign in, and every question answers "The vault is locked".

## Add and remove a person

| Do | Command |
|----|---------|
| Add | `$S person add ana@co.com --role analyst` (also `steward`, `admin`) |
| Hand over the first password | `sudo cat /root/netie-passwords/ana@co.com`, then delete the file |
| Let them into a Space | `$S person join ana@co.com "Sales"` |
| Take them out of a Space | `$S person leave ana@co.com "Sales"` |
| Remove | `$S person remove ana@co.com` |
| Who can sign in | `$S person list` |

`add` and `remove` restart DMS. People stay signed in; a removed person is signed out. Crew accounts are separate: add and remove them in Crew's People page.

## Back up and restore

A backup is made and checked every night at 02:30, newest 7 kept, in `/var/backups/netie`. DMS, Cortex and Crew stop while files are copied.

| Do | Command |
|----|---------|
| Back up now | `$S backup --check` |
| Check an old file | `$S restore-check /var/backups/netie/FILE` |
| Restore | `$S restore /var/backups/netie/FILE --yes`, then `$S unseal` with that backup's passphrase |

The file holds passwords, keys and customer data. Copy it off the server, encrypted. A restore keeps what was there in `/var/lib/netie/before-restore-TIME` and database `dms_before_TIME`; delete both when you are satisfied. A backup holds no sign-ins, so after a restore everyone signs in again.

## Upgrade

1. `git pull` (or `git checkout RELEASE`).
2. `$S install`. It makes a backup first; note its file name, it is your way back.
3. If it says Spaces are hidden, answer `y`, or run `$S open-spaces`. It gives the local admin every Space nobody can reach. Then let people in with `person join`.
4. If OpenVault changed, run `$S unseal`, then `$S install` again.

## Roll back

1. `git checkout PREVIOUS_RELEASE`
2. `$S install --restore /var/backups/netie/FILE_FROM_BEFORE_THE_UPGRADE`
3. It stops because the vault is locked: `$S unseal` with that backup's passphrase, then `$S install`.

The backup is needed because a newer release may have changed the database, and an older one cannot start on it. Changes made after that backup are lost. A release older than this installer has no `server.py`: keep the installer files and check out only its application code.

## Compose install (one API container)

For an install run by Docker Compose, not by `server.py`. One script changes only the DMS API container and leaves Cortex, OpenVault, Studio and Postgres alone.

1. Build or load the new image on the host.
2. Set the names if yours differ: `COMPOSE`, `SERVICE`, `CONTAINER`, `PGC`, `NET`, `ENVFILE`, `SVC`, `LAKE`, `PORT`, `BACKUP_ROOT` (defaults are at the top of the script).
3. `bash scripts/ops/live_switch.sh NEW_IMAGE`

It reads the running image and database version, stops the API, backs up the database and both data folders, switches, and compares health, table row counts and Spaces. If anything differs it goes back by itself. The API is down about 90 s. Sign-in must be off, since the Space check reads `/v1/spaces`.

To go back later: `bash scripts/ops/live_switch.sh --rollback BACKUP_FOLDER` (the folder the switch printed). It downgrades the database; if that fails it restores schema `dms` from the backup, and changes made after the backup are lost.

## Certificate

`$S cert --cert fullchain.pem --key privkey.pem`. No restart, nobody is disconnected. A pair that does not load is refused and the old one stays.

## Alerts

`$S status` prints one line per problem and exits 1. Run it from your monitoring.

| Line | Do this |
|------|---------|
| `netie-X is not running`, `nginx is not running` | `sudo journalctl -u netie-X -n 50`, then `sudo systemctl restart netie-X` |
| `vault is locked` | `$S unseal` |
| `health is degraded` | Usually the vault or a service above. `sudo journalctl -u netie-dms -n 50` |
| `health is not answering` | DMS is down or starting. Wait a minute, then look at its log |
| `disk has N GB free` | Free space (`df -h`, old `before-restore-*` folders). On a full disk people are told the server cannot write; a restarted DMS stays down until there is room, then comes back by itself |
| `no backup yet`, `newest backup is N hours old` | `$S backup --check` |
| `the last daily backup failed` | `sudo journalctl -u netie-backup -n 30`. Good backups are kept; the bad one is named `.failed`. Then `sudo systemctl reset-failed netie-backup.service` |
| `certificate expires within 30 days` | `$S cert` with the new pair |

## What people see

| Event | What they see | Back when |
|-------|---------------|-----------|
| Server reboot | Asks in flight fail; then "502", then "vault is locked". People stay signed in | About 25 s after boot, once a person has unsealed |
| Database down | A sentence saying the database is not answering; nothing is run and nobody is signed out | When PostgreSQL is back |
| OpenVault down | "This was not run: the safety check refused it or could not be completed", within 3 s | When it is back and unsealed |
| Vault locked | "The vault is locked, so I did not give a figure" | As soon as it is unsealed |
| Disk full | "This server cannot write to its disk, so I did not give a figure" | When there is room |
| Many questions at once | "Still working ... your question waits its turn"; "busy, retry" only after 90 s in line | As turns come |
| Certificate renewal | Nothing | No outage |
