#!/usr/bin/env bash
# Reproducible end-to-end HTTP API proof runner for Netie DMS.
#
# Usage:
#   bash scripts/e2e_api_proof.sh [--dataset all|acme|straits|pharma|pharmacy_demo|distributor|bird]
#                                 [--concurrency 4]
#                                 [--out-json /tmp/dms-e2e-proof-report.json]
#                                 [--keep-running]
#
# Never reads or sets ANTHROPIC_API_KEY. Reuses existing :8010 / :8091 / :8090
# services on the NAS when already running, or boots standalone local instances.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

unset ANTHROPIC_API_KEY || true
unset ANTHROPIC_AUTH_TOKEN || true
unset OPENVAULT_API_KEY || true

DATASET="all"
CONCURRENCY="${DMS_PROOF_CONCURRENCY:-4}"
OUT_JSON="${DMS_PROOF_OUT_JSON:-/tmp/dms-e2e-proof-report.json}"
WORK_DIR="${DMS_PROOF_WORK_DIR:-/tmp/dms-e2e-proof-work}"
BIRD_DIR="${DMS_PROOF_BIRD_DIR:-/tmp/dms-bird-minidev}"
KEEP_RUNNING=0
FORCE_DETERMINISTIC=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dataset)
      DATASET="$2"
      shift 2
      ;;
    --concurrency)
      CONCURRENCY="$2"
      shift 2
      ;;
    --out-json)
      OUT_JSON="$2"
      shift 2
      ;;
    --work-dir)
      WORK_DIR="$2"
      shift 2
      ;;
    --bird-dir)
      BIRD_DIR="$2"
      shift 2
      ;;
    --keep-running)
      KEEP_RUNNING=1
      shift
      ;;
    --deterministic-test)
      FORCE_DETERMINISTIC=1
      shift
      ;;
    *)
      echo "Unknown flag: $1" >&2
      exit 2
      ;;
  esac
done

if [[ -z "${PYTHON_BIN:-}" ]]; then
  if [[ -x "/tmp/dms-venv/bin/python" ]]; then
    PYTHON_BIN="/tmp/dms-venv/bin/python"
  elif [[ -x "${ROOT}/.venv/bin/python" ]]; then
    PYTHON_BIN="${ROOT}/.venv/bin/python"
  else
    PYTHON_BIN="$(command -v python3 || command -v python)"
  fi
fi

export PYTHONPATH="${ROOT}/apps/api:${ROOT}/packages/core:${ROOT}/packages/cortex_client:${ROOT}/packages/executor:${ROOT}/packages/ledger:${ROOT}/packages/ao_vendor:${ROOT}/packages/create_docs:${PYTHONPATH:-}"

CORTEX_PORT="${DMS_PROOF_CORTEX_PORT:-8010}"
SHIM_PORT="${DMS_PROOF_SHIM_PORT:-8091}"
API_PORT="${DMS_PROOF_API_PORT:-8090}"

CORTEX_URL="${CORTEX_URL:-http://127.0.0.1:${CORTEX_PORT}}"
SHIM_BASE="http://127.0.0.1:${SHIM_PORT}"
API_BASE="${DMS_API_BASE:-http://127.0.0.1:${API_PORT}}"

mkdir -p "$WORK_DIR"

STARTED_PIDS=()
cleanup() {
  if [[ "$KEEP_RUNNING" -eq 1 ]]; then
    return
  fi
  for pid in "${STARTED_PIDS[@]:-}"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT

wait_http() {
  local url="$1"
  local label="$2"
  local tries="${3:-60}"
  for _ in $(seq 1 "$tries"); do
    if curl -fsS "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  echo "ERROR: ${label} did not answer ${url}" >&2
  return 1
}

# 1. Ensure Cortex gate + ledger endpoint (:8010) is reachable
if ! curl -fsS "${CORTEX_URL}/health" >/dev/null 2>&1; then
  "$PYTHON_BIN" "${ROOT}/scripts/verify/local_cortex_stub.py" \
    --port "$CORTEX_PORT" \
    --log "${WORK_DIR}/cortex_ledger.jsonl" \
    >"${WORK_DIR}/cortex_stub.log" 2>&1 &
  STARTED_PIDS+=("$!")
  wait_http "${CORTEX_URL}/health" "local_cortex_stub" 40
fi

# 2. Ensure OpenAI-compatible CLI shim (:8091) is reachable
BACKEND_LABEL="existing-shim"
HOP_MODEL="claude"

if curl -fsS "${SHIM_BASE}/health" >/dev/null 2>&1 && [[ "$FORCE_DETERMINISTIC" -eq 0 ]]; then
  BACKEND_LABEL="existing-shim-8091"
  HOP_MODEL="${DMS_PROOF_HOP_MODEL:-cursor-agent}"
else
  if [[ "$FORCE_DETERMINISTIC" -eq 0 ]] && [[ -n "${CLI_SHIM_AGENT_QUEUE:-}" ]] && [[ -f "${CLI_SHIM_AGENT_QUEUE}/worker.ready" ]]; then
    BACKEND_LABEL="ai-cursor-agent-queue"
    HOP_MODEL="cursor-agent"
    CLI_SHIM_CLAUDE="${ROOT}/tools/cli_shim/vm_agent_cli.py" \
    CLI_SHIM_CURSOR_AGENT="${ROOT}/tools/cli_shim/vm_agent_cli.py" \
    DMS_SHIM_CONCURRENCY="${DMS_SHIM_CONCURRENCY:-6}" \
      "$PYTHON_BIN" "${ROOT}/tools/cli_shim/server.py" --port "$SHIM_PORT" --timeout 115 \
      >"${WORK_DIR}/cli_shim.log" 2>&1 &
    STARTED_PIDS+=("$!")
  elif [[ "$FORCE_DETERMINISTIC" -eq 0 ]] && command -v claude >/dev/null 2>&1; then
    BACKEND_LABEL="ai-claude-cli"
    HOP_MODEL="claude"
    DMS_SHIM_CONCURRENCY="${DMS_SHIM_CONCURRENCY:-6}" \
      "$PYTHON_BIN" "${ROOT}/tools/cli_shim/server.py" --port "$SHIM_PORT" --timeout 115 \
      >"${WORK_DIR}/cli_shim.log" 2>&1 &
    STARTED_PIDS+=("$!")
  elif [[ "$FORCE_DETERMINISTIC" -eq 0 ]] && command -v cursor-agent >/dev/null 2>&1; then
    BACKEND_LABEL="ai-cursor-agent-cli"
    HOP_MODEL="cursor-agent"
    DMS_SHIM_CONCURRENCY="${DMS_SHIM_CONCURRENCY:-6}" \
      "$PYTHON_BIN" "${ROOT}/tools/cli_shim/server.py" --port "$SHIM_PORT" --timeout 115 \
      >"${WORK_DIR}/cli_shim.log" 2>&1 &
    STARTED_PIDS+=("$!")
  else
    echo "NOTICE: MODEL_ACCESS=none (no claude/cursor-agent CLI or active agent queue found)." >&2
    echo "NOTICE: Starting clearly-labelled deterministic-test shim backend (not AI)." >&2
    BACKEND_LABEL="deterministic-test (no-model-fallback)"
    HOP_MODEL="deterministic-test"
    SQL_MAP_FILE="${WORK_DIR}/deterministic_sql_map.json"
    "$PYTHON_BIN" "${ROOT}/scripts/verify/e2e_api_proof.py" \
      --dataset "$DATASET" \
      --bird-dir "$BIRD_DIR" \
      --write-deterministic-map "$SQL_MAP_FILE"
    CLI_SHIM_DETERMINISTIC=1 \
    CLI_SHIM_DETERMINISTIC_SQL_MAP="$SQL_MAP_FILE" \
    CLI_SHIM_CLAUDE="${ROOT}/tools/cli_shim/vm_agent_cli.py" \
    CLI_SHIM_CURSOR_AGENT="${ROOT}/tools/cli_shim/vm_agent_cli.py" \
    DMS_SHIM_CONCURRENCY="${DMS_SHIM_CONCURRENCY:-6}" \
      "$PYTHON_BIN" "${ROOT}/tools/cli_shim/server.py" --port "$SHIM_PORT" --timeout 60 \
      >"${WORK_DIR}/cli_shim.log" 2>&1 &
    STARTED_PIDS+=("$!")
  fi
  wait_http "${SHIM_BASE}/health" "cli_shim" 40
fi

# 3. Ensure DMS FastAPI server (:8090) is reachable with fresh proof warehouse
if ! curl -fsS "${API_BASE}/health" >/dev/null 2>&1; then
  LAKE_DB="${WORK_DIR}/dms_proof_lake.duckdb"
  PEOPLE_DB="${WORK_DIR}/dms_proof_people.sqlite3"
  rm -f "$LAKE_DB" "${LAKE_DB}.wal" "$PEOPLE_DB"

  DMS_PLAIN_PATH=1 \
  DMS_LLM_DIRECT=1 \
  DMS_DEMO_PERSONA=1 \
  DMS_DEMO_FALLBACK=0 \
  DMS_ASK_MODE=live \
  DMS_RULES_LEGACY=0 \
  DMS_LEARNED_MEMORY=0 \
  DMS_VQ_RAG=0 \
  DMS_TENANT_ID="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa" \
  DMS_LLM_DIRECT_HOPS="${SHIM_BASE}/v1|${HOP_MODEL}" \
  DMS_PLAIN_FIRST_CALL_S=115 \
  DMS_SERVING_DEADLINE_S=120 \
  DMS_DEADLINE_ADAPTIVE=1 \
  DMS_WAREHOUSE_DB="$LAKE_DB" \
  DMS_PEOPLE_MAP_DB="$PEOPLE_DB" \
  CORTEX_URL="$CORTEX_URL" \
    "$PYTHON_BIN" -m uvicorn dms_api.app:app --host 127.0.0.1 --port "$API_PORT" \
    >"${WORK_DIR}/dms_api.log" 2>&1 &
  STARTED_PIDS+=("$!")
  wait_http "${API_BASE}/health" "dms_api" 60
fi

# 4. Run end-to-end HTTP API proof across requested datasets
"$PYTHON_BIN" "${ROOT}/scripts/verify/e2e_api_proof.py" \
  --api-base "$API_BASE" \
  --dataset "$DATASET" \
  --concurrency "$CONCURRENCY" \
  --work-dir "$WORK_DIR" \
  --bird-dir "$BIRD_DIR" \
  --backend-label "$BACKEND_LABEL" \
  --out-json "$OUT_JSON"
