# SQL Server ODBC in the API image

**Keywords:** sqlserver, pyodbc, msodbcsql18, ACCEPT_EULA, unixodbc, Dockerfile, inplace TLS, guest trial
**Main idea:** App code already spoke SQL Server; the appliance image only shipped PyMySQL. Install `msodbcsql18` + `unixodbc` (founder EULA 2026-12-27) via Microsoft's `packages-microsoft-prod.deb` (Debian 13 / python:3.11-slim needs the 2025 key `EE4D7792F748182B`; `microsoft.asc` fails apt). Pin `pyodbc` on `dms-executor` + the API pip RUN so live/guest trial can connect. Live TLS now honours connect-page `settings.tls`. Not PASS: no live Azure SQL prove on this change.

PREFLIGHT: PARTIAL. `db_connector` / Studio / `same_meaning` already covered sqlserver; gap was the shipped image and inplace TLS settings.
