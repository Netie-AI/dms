# SQL Server ODBC in the API image

**Keywords:** sqlserver, pyodbc, msodbcsql18, ACCEPT_EULA, unixodbc, Dockerfile, inplace TLS, guest trial
**Main idea:** App code already spoke SQL Server; the appliance image only shipped PyMySQL. Install `msodbcsql18` + `unixodbc` (founder EULA 2026-12-27) and pin `pyodbc` on `dms-executor` + the API pip RUN so live/guest trial can connect. Live TLS now honours connect-page `settings.tls`. Not PASS: no live Azure SQL prove on this change.

PREFLIGHT: PARTIAL. `db_connector` / Studio / `same_meaning` already covered sqlserver; gap was the shipped image and inplace TLS settings.
