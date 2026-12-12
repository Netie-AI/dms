# DMS-PYSBX-01 analysis sandbox image.
#
# Build (from the repo root):
#   docker build -f deploy/sandbox/Dockerfile -t netie/dms-pysbx:0.1.0 .
# DMS starts it per run with the argv in dms_executor.py_sandbox.container_run_args:
# --network none, --user 65534:65534, --read-only, --cap-drop ALL,
# no-new-privileges, --memory = --memory-swap, inputs bind-mounted readonly.
# The bootstrap adds seccomp (no sockets, no new processes) inside the container.
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libgomp1: LightGBM's OpenMP runtime.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/*

COPY deploy/sandbox/requirements.txt /opt/dms/requirements.txt
RUN pip install --no-cache-dir -r /opt/dms/requirements.txt \
 && python -c "import duckdb, polars, pandas, pyarrow, statsforecast, statsmodels, sklearn, lightgbm"

COPY packages/executor/dms_executor/py_sandbox_boot.py /opt/dms/py_sandbox_boot.py
RUN chmod 0444 /opt/dms/py_sandbox_boot.py \
 && mkdir -p /in /out /scratch /job \
 && chown 65534:65534 /out /scratch

USER 65534:65534
WORKDIR /scratch
# No CMD that runs code: DMS always passes the bootstrap and a job config.
CMD ["python", "-c", "print('dms-pysbx: run through dms_executor.py_sandbox')"]
