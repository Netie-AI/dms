# IT security sheet: what DMS does with your data

Read from the code on 2026-12-24. It describes this version, not a plan. No independent
review or certification has been done. Line numbers are in the appendix.

## Sent to the AI model service

The provider is the one your administrator configures. For each question:

- your question, **as typed** (not masked), and your recent questions in the same conversation [1][2]
- names and types of the tables and columns the Space is granted, and definitions [3]
- a few sample values per column, and result rows, with recognised personal data masked [3][4]

## Masked before it is sent

Names, IC/NRIC, phone, email, bank account, date of birth, passport, address and pay [5].
Recognition is by column name and value shape. **It can miss**, for example an unusual column
name or a name typed inside free text or inside your question.

## What the person asking sees

The person who asked sees real values, except one person's pay, which is withheld from them
too [6]. A salary total is shown only for three or more people [7].

## Writing and deleting

Uploaded and copied data is opened read-only and questions run as SELECTs on granted tables [8]. Give DMS a read-only database login
as well.

## Where data sits

On the machine that runs DMS: a copy of the connected tables (DuckDB files), a Postgres
database for Spaces and the question log, and stored results.

## Logs and retention

- Each question is recorded with who asked, the SQL, the tables read and the row count [9].
  **No automatic deletion of this log was found.**
- Stored result files are deleted after 30 days by default (`DMS_RESULT_RETENTION_DAYS`) [10].

## Sign-in

DMS has its own sign-in, on when `DMS_SSO=1` [11]. The shipped compose file turns it on [12]
and the systemd start script refuses to start without it. Without either, it is off.

## Optional leave-the-machine check

With `DMS_EGRESS_GATE=1`, every model call first asks OpenVault for permission and is refused
without it. **Off by default** [13].

## Open, for the owner to decide

1. Which AI provider, which country it processes in, what it keeps and for how long, and
   whether it trains on the data. Not answered by the code.
2. How long the question log is kept, and who may read or delete it.
3. Whether the question text should be masked too.
4. Whether to turn the leave-the-machine check on by default.
5. PDPA: data processing agreement and breach process.
6. Pay: two totals can still be subtracted to work out one person's figure.

## Appendix: evidence

| # | File and line |
|---|---|
| 1 | `packages/executor/dms_executor/plain_path.py:343` |
| 2 | `packages/executor/dms_executor/plain_path.py:4681` |
| 3 | `packages/executor/dms_executor/plain_path.py:880` |
| 4 | `packages/executor/dms_executor/plain_path.py:5477` |
| 5 | `packages/core/dms_core/pii.py:43` |
| 6 | `packages/executor/dms_executor/plain_path.py:5490` |
| 7 | `packages/executor/dms_executor/pay_totals.py:34` |
| 8 | `packages/executor/dms_executor/demo_warehouse.py:241` (opened read-only, external access off) |
| 9 | `apps/api/dms_api/ask_audit.py:134` |
| 10 | `packages/executor/dms_executor/result_store.py:100` |
| 11 | `apps/api/dms_api/auth_sso.py:139` |
| 12 | `deploy/compose/docker-compose.yml:71`, `deploy/systemd/bin/start-dms.sh:19` |
| 13 | `packages/core/dms_core/ov_chat.py:429` |
