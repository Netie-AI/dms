# Malaysia warehouse on MySQL 8 (demo fixture)

Synthetic data for a Malaysian FMCG distributor, for the live-MySQL warehouse demo
(ticket 96). **Demo and eval fixture only.** Nothing in `packages/` or `apps/` reads it,
and DMS has no warehouse-specific logic (founder rule, 2026-12-18 20:51 SGT);
`tests/demo/test_mysql_warehouse.py` fails if a fixture name appears in product code.

| File | What it does |
|------|--------------|
| `seed.py` | Deterministic generator (`--seed 20261218`). Writes a MySQL 8 dump, or the same rows to DuckDB |
| `docker-compose.mysql.yml` | Local MySQL 8.0 on `127.0.0.1:3307`, loads the dump on first start |
| `initdb/01-readonly-user.sh` | Creates `dms_ro` with `SELECT, SHOW VIEW` on the demo database only |
| `.env.example` | The env names; copy to `.env` (git-ignored) |
| `load.py` | Loads the dump into any existing MySQL 8 and checks every table against the fingerprint |
| `connect_proof.py` | Read-only proof through the DMS connector: tables, row counts, writes refused |

The question pack and gold answers are in [`eval/mysql_warehouse/`](../../../eval/mysql_warehouse/README.md).
Dialect gaps are in [`docs/eval/MYSQL_DIALECT_GAPS.md`](../../../docs/eval/MYSQL_DIALECT_GAPS.md).

## The data

2025-01-01 to 2026-11-30 (23 months). Four warehouses: Shah Alam DC, Prai Hub,
Pasir Gudang DC, and Kuching Depot (opens 2025-07-01). 120 SKUs in 8 categories,
14 suppliers, 90 customers.

| Table | Rows | Notes |
|-------|-----:|-------|
| warehouses | 4 | |
| zones | 14 | ambient, bulk, chilled (two sites), returns |
| locations | 432 | `is_active` is `TINYINT(1)` |
| suppliers | 14 | contracted lead time |
| skus | 120 | `reorder_point`, `reorder_qty`, `lead_time_days`, `unit_cost`, `list_price` (MYR) |
| customers | 90 | channel: Modern Trade, Traditional Trade, E-commerce, HoReCa |
| inbound_receipts | 5,344 | one PO line each; `received_on` NULL while open |
| outbound_orders | 33,847 | status shipped, partial, cancelled, open (last day) |
| order_lines | 84,063 | `qty_ordered`, `qty_shipped` |
| stock_movements | 88,371 | OPENING, RECEIPT, SHIPMENT, ADJUSTMENT; signed `qty` |
| daily_stock_snapshots | 243,757 | end-of-day `on_hand_qty`, `on_order_qty` per warehouse and SKU |
| cycle_counts | 5,565 | weekly, `system_qty` vs `counted_qty` |

Exact counts and per-table hashes: `eval/mysql_warehouse/seed_fingerprint.json`.

Properties the tests hold:

- Same seed, byte-identical dump (`mysql_dump_sha256` in the fingerprint).
- The ledger ties: every snapshot equals the running sum of `stock_movements`.
- Seasonality: Chinese New Year, Hari Raya Aidilfitri, Deepavali, 11.11, 12.12, year end,
  weekends, 8% yearly growth.
- A few SKUs head to stockout: five SKUs surge from 2026-09-20, three of them supplied by
  the supplier whose lead time slips in the last quarter. Most of the zero-stock pairs on
  2026-11-30 are these SKUs. Four SKUs stop selling in March 2026 (dead stock), two are
  discontinued (`is_active = 0`).

## Run it (Lead)

MySQL and Docker are not available in the builder sandbox, so the steps below were not run
there. The generator, the DuckDB load, the gold answers and the connect-proof logic were
(see the PR body).

```bash
# 1. Generate the dump (about 20 MB, 15 to 60 s)
python scripts/demo/mysql_warehouse/seed.py --sql data/demo/mysql_warehouse/seed.sql

# 2a. Local MySQL 8 with Docker
cp scripts/demo/mysql_warehouse/.env.example scripts/demo/mysql_warehouse/.env  # set both passwords
docker compose -f scripts/demo/mysql_warehouse/docker-compose.mysql.yml \
    --env-file scripts/demo/mysql_warehouse/.env up -d
# wait for "healthy", then check the load against the fingerprint:
set -a; . scripts/demo/mysql_warehouse/.env; set +a
python scripts/demo/mysql_warehouse/load.py --verify-only

# 2b. Or an existing MySQL 8 server (admin login for the load only)
export MYSQL_WH_ADMIN_PASSWORD=... MYSQL_WH_PASSWORD=...
python scripts/demo/mysql_warehouse/load.py --host <host> --port 3306 \
    --admin-user <admin> --database mwh --create-readonly-user dms_ro
#    stock client instead of Python:
#    mysql -h <host> -u <admin> -p -e "CREATE DATABASE IF NOT EXISTS mwh"
#    mysql -h <host> -u <admin> -p mwh < data/demo/mysql_warehouse/seed.sql

# 3. Read-only connect proof through the DMS connector (as dms_ro)
export MYSQL_WH_PASSWORD=...
python scripts/demo/mysql_warehouse/connect_proof.py --tls unverified \
    --out data/demo/mysql_warehouse/connect_proof.json

# 4. Gold on real MySQL, SQL untranslated
python eval/mysql_warehouse/gold.py --engine mysql --check

# 5. Both live legs as a test
MYSQL_WH_LIVE=1 python -m pytest tests/demo/test_mysql_warehouse.py -q -k live
```

Run Python from the repo root with `PYTHONPATH` set to the package roots, as in CLAUDE.md
"Running the checks". `load.py`, `connect_proof.py` and `gold.py` read
`MYSQL_WH_HOST`, `MYSQL_WH_PORT`, `MYSQL_WH_DATABASE`, `MYSQL_WH_USER` and
`MYSQL_WH_PASSWORD` (`MYSQL_WH_ADMIN_*` for the load). Passwords are never printed.

The database is bound to loopback. It is not a web app, so the NAS three-way exposure
rule does not apply. Do not publish port 3307.
