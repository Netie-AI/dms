# DMS images and Postgres 18

Keywords: dms-api, dms-ui, APP_UID, /v1/ready, pgvector, DMS_WAREHOUSE_DB, DMS_SKILLS_DIR, DMS_ORACLE_WAREHOUSE, DMS_EXPORT_DIR

PREFLIGHT: MISS. No prior finding for the GHCR images or the Postgres 18 pin.

The API image and the UI image are multi-stage and run as uid/gid 1200. The process does not own `/opt/venv`, `/app` (except `/app/data`), or `/etc/nginx/conf.d`. `packages: write` is only on `publish-images`, which runs on a push to main. The API HEALTHCHECK is GET /v1/ready, which stays out of the OpenAPI document. CI builds the cortex-contract wheel into deploy/wheelhouse, installs that wheel in the API image, runs alembic upgrade head on pgvector/pgvector:0.8.7-pg18, smokes both images, and pushes ghcr.io/netie-ai/dms-api and ghcr.io/netie-ai/dms-ui on a main push.

There is no DMS_WAREHOUSE_DIR, DMS_INGEST_DIR, DMS_EXPORT_DIR reader, or DMS_LAKE_PATH. DMS_WAREHOUSE_DB is the ingest file. DMS_ORACLE_WAREHOUSE is the serving file when set. DMS_SKILLS_DIR is the skills store. Unset, the warehouse file is data/dms_demo.duckdb under the repo, the serving discovery still looks at D:\Cortex\data\dms_demo.duckdb, and skills use the process temp dir. Excel export returns bytes and writes no directory.

Stub grade52 --main, flags off, before the image commit: ai=0 rule=43. Not PASS.
