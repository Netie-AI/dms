# MODIFICATIONS

Vendored from `https://github.com/NVIDIA/auto-ontology` at
`eb8dd0621d07db3033fe3fddc68f62ff72614610` (Apache-2.0).
DMS does not depend on that repository. The pin is `ao_vendor.VENDOR_SHA`.

Not copied: UI (`frontend/`), auth, Helm charts and release workflows,
MCP (`mcp/`), Alembic, the server, the DAL, connectors for engines other
than the caller's DuckDB connection, embeddings, the vector index, and the
`apache-ossie` git dependency.

Unicode dashes and arrows in copied sources were rewritten to ASCII
(`--`, `-`, `->`, `...`). `LICENSE` and `OPEN_SOURCE_NOTICE` are unchanged.

## Copied with that ASCII rewrite, plus the package rename `auto_ontology` -> `ao_vendor`

- `ao_vendor/catalog/constants.py`
- `ao_vendor/catalog/parsers/sqlglot_extractor.py` (no package imports; error strings split so a line stays within 100 characters; the text is the same)
- `ao_vendor/semantic/constants.py` (comment: the DAL module that defined the other SqlAttribute sources was not vendored)
- `ao_vendor/semantic/models.py`
- `ao_vendor/semantic/date_format.py`
- `ao_vendor/semantic/domain.py` (`load_domain_summary` still reads `.semantic_summaries/` when called; compile does not call it)
- `ao_vendor/semantic/prompts/system_prompt.txt` and `system_prompt.txt.license`
- `ao_vendor/utils/sample_values.py`
- `ao_vendor/utils/sql_identifiers.py`

## Copied, then retargeted

- `ao_vendor/semantic/deterministic.py`
- `ao_vendor/semantic/term_extractor.py`
- `ao_vendor/semantic/fk_suggester.py`

`langchain_core.messages` is now `ao_vendor.llm.messages`.
`auto_ontology.utils.llm_invoke` is now `ao_vendor.llm.ov_client`.
One FK-suggester prompt line is wrapped so it fits the repo line length.
The prompt still names the same evidence. No new word list was added.

## Replaced

- `auto_ontology/utils/llm_invoke.py` is not copied. `ao_vendor/llm/ov_client.py` posts to `{OPENVAULT_URL}/v1/chat/completions` with bearer `OPENVAULT_API_KEY`, else `CORTEX_API_KEY`, and only a value that starts `ov_` (OpenVault verifies the chat bearer against its issued-key store; a signing-service token is 401, #481). No `ov_` key is `ao_ov_api_key_missing`. A 401/403 is `ao_ov_unauthorized`, an unreachable host `ao_ov_unreachable`; either stops the sends. `compile_catalog` raises `AoCompileRefused` on any failed call, on unparseable output (`ao_model_output_invalid`), and on tables with zero successful calls (`ao_no_model_calls`), so no proposal is returned or stored. The JSON body is `role=ontology`, `messages`, and `schema` (the pydantic class name). `temperature` and `max_tokens` are accepted by `get_llm_client` and not sent. A body key `model`, `model_id`, `model_name`, `served_model`, `served_provider`, `provider`, or `strict` raises `model_key_refused`. Import builds no client and reads no env. `DMS_AO_RESPONSE_FORMAT` defaults to off (only the digit `1` turns it on). Off, the body stays those three fields and a string reply is `json.loads` only. On, the body also has `response_format` with `type` `json_schema` and `json_schema.name` / `json_schema.schema` from `model_json_schema()` of the pydantic class (no `strict`, no model id). The same flag allows one retry when that string is not JSON: drop one leading fence line and one trailing fence of three backticks, then `json.loads` again. Anything still unparseable is `ao_model_output_invalid`, and a refused compile still stores nothing.
- `ao_vendor/llm/messages.py` is the `SystemMessage` / `HumanMessage` pair those modules construct.

## Rewritten to drop pandas, the connector registry, and the DAL

- `ao_vendor/catalog/table_filter.py`: same allow/deny rules on lists of dicts. No pandas.
- `ao_vendor/catalog/normalize.py`: same nullable coercion and base-table fill. `table_type` is casefolded (`BASE TABLE` -> `base table`). No pandas and no numpy. `created` is left as text when present.
- `ao_vendor/catalog/extract.py`: reads `information_schema` and `duckdb_constraints()` through the connection passed in. Does not import `duckdb` and does not open one. Coverage check is the same fail-closed rule. No query log is read (`queries` is `[]`).
- `ao_vendor/semantic/visit_enter.py`: `process_table` still runs FK suggestion, then column specs, then term extraction. It returns `CompiledTable` instead of writing the graph. Sampling is `SELECT DISTINCT ... LIMIT 1000` plus a count of distinct values on the caller connection. The upstream low-cardinality probe, JSONB unit walk, embedder, and store writes are not ported. `ponytail:` the sample cap is 1000 and a failed column is skipped.
- `ao_vendor/semantic/semantic_fk.py`: candidate hits are primary-key columns of other tables, not a vector search. `_llm_pick_hit` and the sample-membership SQL are the upstream steps. The probe runs with `conn.execute` when the LLM returns null. Join-default selection stays in memory. Nothing is merged into a store. Embed endpoint and model config are not read.
- `ao_vendor/semantic/bridge_tables.py`: `propose_bridge_attributes` returns proposed SqlAttributes. Empty input does no call. Unparseable SQL is dropped (sqlglot, duckdb dialect) instead of the server validator. The owner term is the first target term. The reranker is not vendored.
- `ao_vendor/compile_run.py`: new driver. Declared FKs are re-parsed with `extract_tables_and_columns` so the sqlglot parser is on the compile path. Status written into the payload is `proposed`. Each term carries `key`: the declared catalog primary key, else `pk_column_names` from the `FkAndPkResult` reading `process_table` already made (no second call). A table with neither is omitted from `terms` and listed in `unkeyed`.
- `ao_vendor/semantic/fk_suggester.py` and `visit_enter.py`: the same reading's `pk_column_names` is returned on `PotentialFkResult` and `CompiledTable`. The UUID foreign-key filter is unchanged.

## Sample values to the model (PII-01, dms#272)

- `ao_vendor/utils/sample_guard.py` is new, not upstream. `compile_catalog(..., sample_guard=)` binds a guard for the compile, the same way the client is bound. With no guard bound, or a guard that raises, prompts carry no sample values.
- `visit_enter._profile`: `sample_values` is now the guard's output, which is what every prompt reads. `probe_values` is the full local sample, and it is empty for a column the guard calls personal. `is_unique` and the date `format` are still computed from the full local sample.
- `fk_suggester._format_sample_values` and `semantic_fk._llm_pick_hit` pass their sample values through the guard as well. `semantic_fk._match_hit_by_samples` (local SQL on the caller connection) reads `probe_values`, else `sample_values`, so a personal-data column is not probed.
- `deterministic.py` is unchanged. Its description and samples-suffix prompts read the profiling `sample_values`, which are already guarded.

## DMS entry

- `packages/executor/dms_executor/ao_compile.py` is new, not vendored. `compile_source` imports `ao_vendor` only when `DMS_AO_COMPILE=1`. Off returns `status=off` and does not touch the connection. `OntologyProposal.served` cannot be true. `compile_source` passes `model_samples` as the guard: `dms_core.pii.classify_column` decides, a personal-data column sends up to 3 `DMSMASK_<kind>_<nn>` placeholders, and any other column sends its first 20 values. The guard is bound on both the default and the resilient path.
- `DMS_AO_COMPILE_RESILIENT` defaults to off. Off, `default_transport` keeps its 60 second cap and any failure still refuses the whole compile. On, the caller passes the deadline (no fixed cap; a timeout is `ao_ov_timeout`), a 429 or transient error is retried (Retry-After is honoured), one validation miss is sent back with field paths only, and a failed table is a gap. A proposal is `partial` when some tables compiled and `refused` only when none did. `compile_ontology_proposal` then compiles the Space's granted tables and the route does not answer 500.

## One OpenVault client, deadlines, bounded workers (DMS-OV-WAIT-01, dms#692)

- `ao_vendor/llm/ov_client.py`: `default_transport` no longer posts with its own `httpx` call. It sends through `dms_core.ov_chat.post_chat`, the one DMS OpenVault chat helper, with the client's own headers (`auth=False`). Every send carries `X-OpenVault-Max-Wait-S` and a timeout of that wait plus `UPSTREAM_S` (60 s). No send is left without a timeout; resilient mode with no caller deadline used to post with `timeout=None`. Flag off, OpenVault may queue for its default wait (120 s), a timeout is still `ao_ov_unreachable`, and a status is still `ao_ov_http_<status>`. Flag on, the queue wait is the caller deadline and a timeout is `ao_ov_timeout`.
- A busy OpenVault (429, or a 503 that names a wait) is retried inside the helper only when `Retry-After` plus 0-20% jitter fits the deadline, at most twice. It then reaches this client as `ao_ov_busy` with `retry_after`. `ao_ov_busy` is not in `_RETRYABLE`, so this client does not stack a second retry layer on it, and it is not sticky.
- `_send_with_retry` does not retry when a named `Retry-After` would end past the caller deadline (`_retry_fits`), so the compile never sleeps past it. `_httpx_timeout` is removed.
- `ao_vendor/semantic/deterministic.py`: `_generate_column_descriptions` submits each batch through `contextvars.copy_context().run`, so worker threads keep the bound client, the compile deadline and the sample guard. A bare `pool.submit` started each worker with none of them.
- DMS side, not vendored: the ontology compile route always has a total deadline (`DMS_AO_COMPILE_DEADLINE_S`, default 300 s when unset or unreadable), bound for every OpenVault call in the compile on both the flag-off and resilient paths.

## Every send declares its egress (EGRESS-GATE-01, F-TBD-69 under dms#272)

- `ao_vendor/llm/ov_client.py`: `default_transport` passes `post_chat` an `Egress` declaration: the body's role (`ontology`) and the content classes the ontology steps send (question, schema, samples). With `DMS_EGRESS_GATE=1`, a leave the OpenVault gate does not allow is `egress_denied:<why>` here, sticky like the other fatal codes, so the compile stops and stores nothing. Flag off, the send is unchanged.
