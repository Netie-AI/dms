# Netie DMS: your setup, step by step (draft)

For: your project lead, IT or database contact, and the data steward (the business person who knows what the numbers mean).

DMS lets your team ask questions about your own data in plain words and get answers that show the SQL and rows behind every figure. A Netie engineer (your FDE) works with you for two weeks. This page says what you do, when, and how long it takes. Steps marked **with your FDE** are done together on a call or on site.

What DMS never does: change your database, store your password in plain text, or show an AI model your raw personal data.

## Before week 1 (about 2 hours of IT time)

1. **Agree the use case.** Tell your FDE the decision this is for (for example "weekly stock and margin review") and the 15 to 20 questions your team asks every week. Name one data steward.
2. **Sign the data terms.** Your contract covers: where your data copy lives (Malaysia region), that the FDE uses an AI assistant which sees table names, statistics and masked samples, and how the copy is removed when the contract ends.
3. **Create a read-only login** for Netie, SELECT only, on the tables you agree. Your FDE sends exact commands for your database (PostgreSQL, MySQL or MariaDB, SQL Server; Oracle by arrangement). Do not use an admin or application account.
4. **Open one network path** from the Netie DMS server to your database: a VPN, or an allow-listed address your FDE sends you separately. Only the database port is needed.
5. **Hand over the password safely.** Use the secure link your FDE sends, or type it yourself into the connect screen during the call. Never send it by email or chat.
6. **List the personal-data columns** (names, emails, phone numbers, ID numbers, salaries). They stay out of the grant unless a question needs them.
7. **Machine or sensor data?** Your OT lead and FDE follow the hardware guide so readings land in a database first. DMS never connects to machines.

## Week 1

| Day | You do | Time | With your FDE |
|---|---|---|---|
| 1 | Sign in to Studio with the email and password you create (the password never leaves your PC; you send only a scrambled code) | 15 min | yes |
| 2 | Watch the first connect; check the list of tables landed and their row counts | 30 min | yes |
| 3 | Nothing; DMS drafts what each table and column means | 0 | FDE alone |
| 4 | **Steward review**: go through the draft data map. Approve or correct each meaning and each link between tables ("one order has many lines"). Write your definitions in plain sentences ("revenue = shipped orders after discount, before tax") | 2 hours | yes |
| 5 | IT gets a short cleaning list (for example "300 orders have no customer id"). Fix at source where you can. Steward signs the question list and the expected answers for 15 to 25 questions | 1 hour | yes |

## Week 2

| Day | You do | Time | With your FDE |
|---|---|---|---|
| 6 | Steward approves worked examples for the weekly questions | 1 hour | yes |
| 7 | See the measured result on questions DMS has never seen. Any wrong answer stops handover until it is fixed | 30 min | yes |
| 8 | Ask your own questions in Studio. When a question can mean two things, DMS shows both readings; pick one and it remembers. Review the proven insights: each figure comes from SQL that ran twice and gave the same rows | 1 hour | yes |
| 9 | Review 3 to 5 process-improvement suggestions, each tied to one proven insight. Optionally generate a deck, a document or a small data app from those figures | 1 hour | yes |
| 10 | Handover: you receive the tenant sheet, the approved data map, the last measured result and the known limits. Name who owns the weekly refresh | 1 hour | yes |

## After handover

- **Weekly refresh.** DMS re-reads the granted tables in a window you agree. After each refresh and each upgrade, your FDE runs the question pack again and tells you the result. Any new wrong answer is fixed before you rely on that figure.
- **Schema changes.** If a table or column changes, tell your FDE; the data map is redrafted and your steward approves the change.
- **Exit.** Revoke the login. On your written request, Netie removes your data copy.

## How to read an answer

- Every answer shows the SQL and the rows it used. Click through to check any figure.
- "I need you to pick a reading" means the question had two meanings. That is DMS being careful, not failing.
- "I can't answer that from your data" means the data needed is not granted or does not exist. Ask your FDE to add it.

## Who to contact

Your FDE's name, email and response time are in the tenant sheet you receive on day 1.
