# API image. Build context is the repo root.
# cortex-contract is private and on no index. CI builds one wheel into
# deploy/wheelhouse/ and this image installs that file. No wheel is committed.
#
# Same-pod defaults: this process listens on 8080, Cortex on 127.0.0.1:8010,
# OpenVault on 127.0.0.1:5000. A runtime env var overrides each of them.
# No secret and no .env is copied in.

FROM python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d AS build

WORKDIR /app
COPY pyproject.toml README.md alembic.ini ./
COPY packages ./packages
COPY apps/api ./apps/api
COPY contract ./contract
COPY alembic ./alembic
# Whoever builds this image drops the wheel in deploy/wheelhouse/ first
# (CI does; the directory is otherwise empty and no wheel is ever committed).
COPY deploy/wheelhouse /wheelhouse

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

# The wheel goes in FIRST, by exact local path, with no index in play, and the
# build fails unless the wheelhouse holds exactly one. Letting the main install
# resolve cortex-contract (even with --find-links) would also search PyPI, where
# the name is unclaimed: a cortex-contract 1.2.1+ published there would win and
# land in the appliance. Once the pinned wheel is installed, the main install
# finds the requirement satisfied, and the constraint file freezes it to that
# exact version so no index candidate can replace it.
#
# This RUN is the whole wheel-and-pin step and nothing else; a Docker-free test
# (tests/test_bank04_tls_appliance.py) extracts it and runs it under `sh -eu`
# against a stub pip. The version comes from `pip show`, i.e. the package
# metadata. `pip freeze` is NOT used: a package installed from a wheel path is
# frozen as `cortex-contract @ file:///...`, never `cortex-contract==1.2.0`, so
# grepping freeze for `==` matched nothing and aborted the build. tr drops the
# CR that pip prints when this runs on Windows (the test); it is a no-op here.
RUN set -eu; \
    n="$(find /wheelhouse -maxdepth 1 -name 'cortex_contract-*.whl' | wc -l | tr -d ' ')"; \
    if [ "${n}" -ne 1 ]; then \
        echo "deploy/wheelhouse must hold exactly one cortex_contract wheel, found ${n}" >&2; \
        exit 1; \
    fi; \
    pip install --no-cache-dir --no-index --no-deps /wheelhouse/cortex_contract-*.whl; \
    v="$(pip show cortex-contract | sed -n 's/^Version: //p' | tr -d '\r')"; \
    if [ -z "${v}" ]; then \
        echo "cortex-contract is not installed after the wheelhouse install; cannot pin it" >&2; \
        exit 1; \
    fi; \
    echo "cortex-contract==${v}" > /tmp/cortex-contract.pin; \
    if [ ! -s /tmp/cortex-contract.pin ]; then \
        echo "the cortex-contract constraint file is empty" >&2; \
        exit 1; \
    fi

RUN set -eu; \
    pip install --no-cache-dir -c /tmp/cortex-contract.pin \
        -e ./packages/core \
        -e ./packages/cortex_client \
        -e ./packages/executor \
        -e ./packages/ledger \
        "fastapi>=0.110" "uvicorn[standard]>=0.27" "httpx>=0.27" "pydantic-settings>=2.2" \
        "duckdb>=1.0,<2" "psycopg[binary]>=3.1" "sqlalchemy>=2.0" "alembic>=1.13" "python-multipart>=0.0.9"; \
    rm -f /tmp/cortex-contract.pin

RUN chmod 755 /app/apps/api/entrypoint.sh

FROM python:3.11.14-slim-bookworm@sha256:65a93d69fa75478d554f4ad27c85c1e69fa184956261b4301ebaf6dbb0a3543d

# NAS volumes are owned by 1200. Override only when the host user is different.
ARG APP_UID=1200
ARG APP_GID=1200

RUN groupadd --gid ${APP_GID} --system dms \
    && useradd --uid ${APP_UID} --gid ${APP_GID} --system --create-home --home-dir /home/dms --shell /usr/sbin/nologin dms

WORKDIR /app
# Source and the venv stay root, mode as installed, with group/other write
# removed. uid 1200 can read and execute them. It cannot rewrite the API.
COPY --from=build /opt/venv /opt/venv
COPY --from=build /app /app

# Writable by the process: the warehouse directory and the home directory.
# The default warehouse file is /app/data/dms_demo.duckdb
# (demo_warehouse.demo_fixture_path). A mounted volume replaces this directory.
RUN find /opt/venv /app -perm /022 -exec chmod go-w {} + \
    && mkdir -p /app/data \
    && chown -R ${APP_UID}:${APP_GID} /app/data /home/dms

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONPATH=/app/apps/api:/app/packages/core:/app/packages/cortex_client:/app/packages/executor:/app/packages/ledger \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/home/dms \
    CORTEX_URL=http://127.0.0.1:8010 \
    OPENVAULT_URL=http://127.0.0.1:5000

USER ${APP_UID}:${APP_GID}
EXPOSE 8080
# Hits the process readiness path. READY-04 stays off this check.
HEALTHCHECK --interval=5s --timeout=5s --start-period=40s --retries=6 \
    CMD ["/usr/local/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/v1/ready', timeout=4)"]
ENTRYPOINT ["/app/apps/api/entrypoint.sh"]
CMD ["uvicorn", "dms_api.app:app", "--host", "0.0.0.0", "--port", "8080"]
