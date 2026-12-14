# Data access request: letter and checklist

Send this to the customer's IT or DBA contact at least 3 working days before day 1. Fill the angle brackets. It is built from the security notes in [RUNBOOK.md](RUNBOOK.md) (lines 196-219), so every promise in it matches what DMS does on main.

## Letter

Subject: Read-only data access for the Netie DMS deployment starting <date>

Dear <name>,

Thank you for working with us on <use case>. To start on <date>, we need read-only access to the data listed below. This letter says exactly what we ask for, what our software does with it, and what it never does.

**What we ask for**

1. A dedicated database login for Netie with SELECT only, on the tables listed in the attached sheet. Please do not give us an owner, DBA or application account.
   - PostgreSQL: `GRANT USAGE ON SCHEMA <schema> TO <netie_ro>;` then `GRANT SELECT ON <table>, <table> TO <netie_ro>;`
   - MySQL or MariaDB: `GRANT SELECT ON <db>.<table> TO '<netie_ro>'@'<allowed host>';`
   - SQL Server: add the login to `db_datareader`, or grant SELECT per table.
2. A network path from our DMS server to your database: a site-to-site VPN, an allow-listed address (we will send it separately, not in this letter), or a bastion you control. We need no inbound access into your network beyond that one database port.
3. A list of the columns that hold personal data (names, emails, phone numbers, national ID numbers, salaries), so we can leave them out of the grant unless a question needs them.
4. One named data steward from the business side, about 2 hours on day 4 and 1 hour on each of days 5, 7 and 10, to confirm the meaning of the data and sign the question list.

**What our software does**

- It reads the granted tables once (`SELECT * FROM <table>`) plus catalog information, and keeps a copy inside your tenant on our server in <region>. Every question is answered from that copy, never by sending generated SQL to your database.
- An AI model (Claude, through our key vault) sees table and column names, profile statistics and masked sample values. It does not see raw personal data.
- Every answer carries the SQL and rows behind it, and an audit log records who asked what.

**What it never does**

- Write to, change or delete anything in your database.
- Store your password in plain text. Please put it into our key vault through the secure link we send, or type it once into the connect screen. Please do not send it by email or chat.
- Use your data for any other customer, or keep it after the contract ends. On exit, you revoke the login and we remove the copy on your written request.

Please reply with the login name, the network path you prefer, the table list, the personal-data columns and the steward's name.

Regards,
<FDE name>, Netie

## Checklist (FDE ticks before day 1)

- [ ] Login is dedicated, SELECT only, on the named tables
- [ ] Engine and version are in the supported list (RUNBOOK.md, engine matrix)
- [ ] Network path agreed and tested with the connect test (`POST /v1/connect/test`, `apps/api/dms_api/routes/connect.py:385`)
- [ ] Password delivered through OpenVault or typed once; never in chat, email, tickets or shell history
- [ ] TLS mode agreed and written down (until dms#772 merges, TLS is not verified by default)
- [ ] Personal-data columns listed; grant excludes them unless a question needs them
- [ ] Steward named and the four sessions booked
- [ ] Data residency (region) agreed in writing
- [ ] Customer consent that the FDE uses an AI agent (README.md, "Before you open it")
- [ ] Exit terms written: revoke login, removal on written request with founder approval
- [ ] For sensor or machine data: the landing database exists (see [HARDWARE_SENSORS.md](HARDWARE_SENSORS.md))
