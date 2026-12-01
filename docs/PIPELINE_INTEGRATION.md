# Pipeline integration

DMS can sit as one step in a pipeline that already exists. The Python client
and the CLI do nothing until a process calls them. They call DMS's own
routes: the ask, the Space bench (`DMS_SPACE_BENCH=1`), and the semantic
import (`DMS_SEMANTIC_IMPORT=1`). The webhook routes below exist only when
`DMS_PIPELINE_HOOKS=1`. Unset, or `0`, those routes are 404 and the ask path
is unchanged.

The client never sends a model id or a provider id. Model routing stays in
OpenVault. DMS sends a role string on its own model calls. This package does
not.

## Install

```bash
pip install -e packages/dms_sdk
pip install -e packages/dms_airflow
# optional, for a real Airflow worker
pip install -e "packages/dms_airflow[airflow]"
```

`DMS_API_BASE` is the API origin. `DMS_API_TOKEN` is the bearer when the
deployment requires one. The CLI reads the token from the environment and
does not print it.

## CLI

```bash
dms ask --space S --question Q --json
dms bench run --space S --json
dms import --space S --file target/osi_document.json            # dry run
dms import --space S --file target/osi_document.json --apply    # writes
```

Exit codes are the typed outcome only. A WRONG count does not change the
code. Served is 0, error is 1, clarify is 2, reconfirm is 3, refused is 4.

POST is not retried. A second ask could append the ledger twice. GET proof
retries 502, 503, 504, and transport errors, with backoff.

## SDK

```python
from dms_sdk import DmsClient

client = DmsClient(base_url="https://dms.example.test", token=token)
envelope = client.ask(space_id="S", question="Q")
# envelope["outcome"] and envelope["route"]
proof = client.proof_fetch(space_id="S")
```

`semantic_import(..., dry_run=True)` is the default. It still posts the file
to `POST /v1/spaces/{id}/semantic-import` with `dry_run=true`, and the server
says what the file would change. `dry_run=False` writes. Both need the
steward grant and `DMS_SEMANTIC_IMPORT=1`; otherwise the outcome is `error`
with the HTTP status.

`benchmark_run` starts the Space's saved benchmark
(`POST /v1/spaces/{id}/benchmarks/runs`) and polls the run until it is
`done`, `cancelled` or `failed`. `wrong` is the run's WRONG count. With no
graded case the outcome is `error`, `code` is `benchmark_not_configured`,
and `wrong` is null. The client does not report WRONG=0 for a bench that
did not run. `wait_s` is an optional caller deadline; the run itself is
cancelled on the server.

## Airflow

Put the base URL on an Airflow connection (`conn_id`, for example
`dms_default`): host, schema `https`, and the bearer in the connection
password. Operators take that id. They do not embed a secret.

```python
from dms_airflow import DmsAskOperator, DmsBenchmarkOperator

ask = DmsAskOperator(
    task_id="dms_ask",
    conn_id="dms_default",
    space_id="S",
    question="Q",
)
bench = DmsBenchmarkOperator(
    task_id="dms_bench",
    conn_id="dms_default",
    space_id="S",
)
ask >> bench
```

`DmsBenchmarkOperator` fails the task when `wrong` is above 0. A missing
count fails too (`benchmark_wrong_untyped`), so an unconfigured bench does
not pass as a clean score.

`DmsSemanticSyncOperator` sends `osi_path` to the Space's semantic import as
a dry run. Set `apply=True` to write. An error outcome fails the task with
the server's code.

## dbt

dbt 1.12 writes `target/osi_document.json` on parse. The post-step is a dry
run by default: the server parses the file and writes nothing.

`dbt_project.yml`:

```yaml
on-run-end:
  - "{{ dms_semantic_sync() }}"
```

`macros/dms_semantic_sync.sql`:

```sql
{% macro dms_semantic_sync() %}
  {{ log("dms import runs after dbt as a dry run; pass --apply to write", info=True) }}
{% endmacro %}
```

Shell step, dry-run (the default recipe):

```bash
dms import --space "$DMS_SPACE" --file target/osi_document.json
```

Add `--apply` once a steward has read the dry run.

## Webhooks

`POST /v1/pipeline/webhooks` registers a URL for one Space. The body carries
`secret_ref`, an OpenVault reference (`service/kid` or a key id). A raw
secret field is rejected. The secret is resolved at delivery with
`GET /api/keys/{key_id}/secret` and is not stored, logged, or returned.

Events: `answer.served`, `clarify.needed`. A bench result is read from the
run (`dms bench run`), not pushed.

The body is canonical JSON (sorted keys, no extra space). Header
`X-Dms-Signature` is `sha256=` plus HMAC-SHA256 of those bytes. Delivery is
one POST, with no retry, on a worker thread after the ask has answered, so a
slow receiver does not hold the ask. The URL must be https and not this host
(`localhost`, loopback, link-local such as the cloud metadata address).

The payload has ids and the outcome (`space_id`, `event`, `outcome`,
`route`, `audit_id`, `run_id`). It has no row values unless the registration
sets `include_values` true. The stored proof still has no row values.

Flag off, every `/v1/pipeline/*` route is 404.
