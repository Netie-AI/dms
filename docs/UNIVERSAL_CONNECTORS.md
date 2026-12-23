# Universal source connectors (NL-113)

Flag: `DMS_UNIVERSAL_CONNECTORS`. Off unless the value is the exact digit `1`.
Off, no route is mounted and imports have no side effects.

DMS reads **metadata** from customer sources (not only SQL) into one
`UniversalSourceCatalog` (`schema_version`: `universal_source_catalog.v1`).
A pure-AI mapper then proposes ontology objects, links and measures. Connectors
are read-only: they never write to a source. Samples, when taken, are masked
before they leave the connector.

## Kinds

| kind | native metadata |
|------|-----------------|
| `dynamodb` | ListTables, DescribeTable, optional bounded Scan for field discovery |
| `mongodb` | collections, indexes, bounded document sample; nested docs are `nested` relationships |
| `salesforce` | REST sobjects + describe; optional SOQL `COUNT()` when opted in; no DML |
| `mssql` | INFORMATION_SCHEMA / sys catalog views; partition row counts |
| `openapi` | OpenAPI 3 / Swagger 2; YAML only if PyYAML is installed |

Optional drivers (`boto3`, `pymongo`, `pyodbc`/`pymssql`) load inside the
connector on first real call. Tests inject a `Transport` and do not need them.

## Credentials

Connection fields are **references** (`region_env`, `{ "env": "NAME" }`,
`secret_ref`). Values resolve at call time. Catalogs, proposals, and logs never
include the resolved secret, a token, or a connection string.

## API

Prefix `/v1/universal-connectors`.

- `GET /kinds` — supported source kinds
- `POST /catalog` `{kind, connection, options}` — `UniversalSourceCatalog`
- `POST /map` `{catalogs: [...]}` — ontology proposal + harness provenance

`POST /map` does not write to the ontology store and does not call
`routes/ontology.py`. The proposal is data for a later steward step.

## Mount snippet (not applied in this PR)

`apps/api/dms_api/app.py` has no auto-discovery. Wire later, in one coordinated
change, with:

```python
from dms_api.routes import universal_connectors as universal_connectors_routes
universal_connectors_routes.mount_if_enabled(app)
```

`mount_if_enabled` returns True only when the flag is `1`.

## Mapper and harness

Meaning (objects, links, measures) is read by the model. Provider order:

1. NAS Claude Code Sonnet shim (`hop=shim`, the local CLI shim `ov_chat` uses)
2. OpenVault Claude Sonnet (`hop=claude_api`, keys stay in OpenVault)
3. Cursor shim (`hop=cursor_shim`)

Every hop calls `dms_core.ov_chat.post_chat`. There is no second HTTP client.

Every result records `provider`, `model`, `hop`, `fallback_used`,
`prompt_sha256`, `response_sha256`, `latency_ms`. If every hop fails the
mapper returns a typed error. There is no keyword or column-name fallback.

The mapper prompt is structural. It names no industry, dataset, or product
domain. Invented entity or field references are dropped onto `unresolved`.

## Tests

```
python -m pytest tests/test_universal_connectors_nl113.py -q --tb=short -p no:cacheprovider
```

Offline: mock transports and recorded fixtures under
`tests/fixtures/universal_connectors/`. No network, no real credentials.
