FROM python:3.11-slim

WORKDIR /app
COPY pyproject.toml README.md alembic.ini ./
COPY packages ./packages
COPY apps/api ./apps/api
# plain_path.prompt_dir() reads <root>/prompts/plain (DMS_PLAIN_PATH). Without it
# every plain ask abstains schema_unavailable.
COPY prompts ./prompts
COPY contract ./contract
COPY alembic ./alembic
# docs/fde/RUNBOOK.md: the operator provisions a tenant inside this container
# (postgres is not published on the host).
COPY scripts/ops ./scripts/ops
# cortex-contract is private (Netie-AI/Cortex) and on no package index, so the
# build cannot fetch it. Whoever builds this image drops the wheel in
# deploy/wheelhouse/ first (CI does; the directory is otherwise empty and no
# wheel is ever committed). Not a new dependency: the pin is unchanged.
COPY deploy/wheelhouse /wheelhouse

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

# SQL Server / Azure SQL sources need Microsoft's ODBC Driver 18 on the
# image. Founder accepted the EULA (ACCEPT_EULA=Y) on 2026-12-27. Without
# this package every sqlserver connect fails closed with driver_missing even
# when pyodbc is installed. Use Microsoft's config .deb so Debian 12 (old
# key) and Debian 13 / python:3.11-slim trixie (microsoft-2025 key) both get
# the signing key that repo is actually signed with. curl is install-only.
# Swap: pymssql (no system driver; see packages/executor azure_sql).
RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    . /etc/os-release; \
    curl -fsSL -o /tmp/packages-microsoft-prod.deb \
      "https://packages.microsoft.com/config/${ID}/${VERSION_ID}/packages-microsoft-prod.deb"; \
    apt-get install -y --no-install-recommends /tmp/packages-microsoft-prod.deb; \
    rm -f /tmp/packages-microsoft-prod.deb; \
    apt-get update; \
    ACCEPT_EULA=Y apt-get install -y --no-install-recommends \
        msodbcsql18 unixodbc libgssapi-krb5-2; \
    lib="$(find /opt/microsoft /usr -name 'libmsodbcsql*.so*' -type f 2>/dev/null | head -n 1)"; \
    if [ -z "${lib}" ]; then \
      echo "msodbcsql shared library not found after install" >&2; \
      exit 1; \
    fi; \
    if ldd "${lib}" | grep -F 'not found'; then \
      echo "msodbcsql has unresolved shared libraries" >&2; \
      ldd "${lib}" >&2; \
      exit 1; \
    fi; \
    apt-get purge -y --auto-remove curl; \
    rm -rf /var/lib/apt/lists/*

# opentelemetry-api<1.46: same bound and reason as pyproject.toml (this image never installs the root project).
# pyodbc: SQL Server / Azure SQL (needs msodbcsql18 above). Same reason as
# PyMySQL: without it the appliance refuses every sqlserver source.
RUN set -eu; \
    pip install --no-cache-dir -c /tmp/cortex-contract.pin \
        -e ./packages/core \
        -e ./packages/cortex_client \
        -e ./packages/executor \
        -e ./packages/ledger \
        -e ./packages/ao_vendor \
        -e ./packages/create_docs \
        "fastapi>=0.110" "opentelemetry-api<1.46" "uvicorn[standard]>=0.27" "httpx>=0.27" "pydantic-settings>=2.2" \
        "duckdb>=1.0,<2" "psycopg[binary]>=3.1" "sqlalchemy>=2.0" "alembic>=1.13" "python-multipart>=0.0.9" \
        "pyarrow>=14" "PyMySQL>=1.1" "pyodbc>=5.1" "pypdf>=7.2,<8"; \
    rm -f /tmp/cortex-contract.pin

# pypdf: company rules (DMS_COMPANY_RULES) read PDF files with it; without it every
# PDF upload says "This server cannot read PDF files". Same pin as pyproject.toml.
# The build stops here unless the image itself can open a PDF.
RUN python -c "import io, pypdf; w = pypdf.PdfWriter(); w.add_blank_page(612, 792); b = io.BytesIO(); w.write(b); assert len(pypdf.PdfReader(io.BytesIO(b.getvalue())).pages) == 1; print('pypdf', pypdf.__version__)"

ENV PYTHONPATH=/app/apps/api:/app/packages/core:/app/packages/cortex_client:/app/packages/executor:/app/packages/ledger:/app/packages/ao_vendor:/app/packages/create_docs
EXPOSE 8080
# Entrypoint runs alembic upgrade head (idempotent) before uvicorn so a
# fresh postgres volume has dms.spaces without a manual migrate.
ENTRYPOINT ["/app/apps/api/entrypoint.sh"]
CMD ["uvicorn", "dms_api.app:app", "--host", "0.0.0.0", "--port", "8080"]
