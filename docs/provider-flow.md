# Provider flow map: DMS user action to model reply

Phase 1 of the provider-seam work (mock | claude-cli | api). Read-only map. No code changed.

| Repo | Commit traced | How it was read |
|---|---|---|
| DMS | `e7960dab` (origin/main, 2026-12-04; first traced at `64aef3d0`) | worktree `C:\netie-wt\dms-provider-flow` |
| Cortex | `c37fef8` (origin/main, 2026-12-03) | `git archive` snapshot |
| OpenVault | `070a102e1` (origin/main, 2026-12-02) | `git archive` snapshot |

Path prefixes: `dms:` = DMS repo root. `cx:` = Cortex repo root. `ov:` = `OpenVault/OpenMW/openmw/openvault/`.
`ovweb:` = `OpenVault/apps/web/src/`.

Status column:
- **V+** VERIFIED. The cited line was read by a trace agent and re-read by the reviewer in this session.
- **V** VERIFIED. The cited line was read by a trace agent. Not re-read by the reviewer.
- **A** ASSUMED. Inference, library behaviour, provider behaviour, or a path nobody read line by line.

Preflight: `kb.py search "provider api key mock inference shim"` returned PARTIAL. Relevant entries:
R-0011 (a silent fallback is a lie), A-0009 (loopback is not a process boundary), F-0040 (Crew health
probes OpenVault once). Nothing in the KB covers a provider shim.

---

## 0. Read this first

**Finding 1. There is no single outbound provider call.** There is one designed convergence point
instead, plus known bypasses.

- Every product model call is meant to reach **OpenVault `POST /v1/chat/completions`**
  (`ov:app.py:3927`). Each repo enforces its own chokepoint toward it:
  - DMS: `dms:packages/core/dms_core/ov_chat.py` `post_chat` (send at `:508`). Pinned by
    `dms:tests/test_egress_gate_01.py`. V+
  - Cortex: `cx:CortexOS/integrations/freeroute.py` `complete()` (`:1569`, send at `:1719` then
    `:999`). Pinned by `cx:tests/invariants/test_model_egress_chokepoint.py` (protected path). V+
- Inside OpenVault, egress to providers splits in two:
  - Anthropic: `ov:vault/anthropic_messages.py:543`, `POST https://api.anthropic.com/v1/messages`
    (constant at `:66`). V+
  - Every OpenAI-compatible provider: `ov:vault/proxy.py:1482` (and `:1808` for streams),
    `POST {stored base_url}/chat/completions`. V
- Known bypasses, all outside the DMS user path by default:
  - `cx:CortexOS/crew/llm.py:361,412` calls providers directly through litellm. It is listed as debt in
    the Cortex egress invariant. V+
  - `cx:CortexOS/fabrication/hls_compiler.py:69` uses litellm. It is dead code; only tests import it. V
  - `dms:packages/cortex_client/cortex_client/strict_pin.py:404` POSTs to OpenVault outside
    `post_chat`. Bench scripts are its only callers. V
  - `dms:packages/core/dms_core/create_generator.py:672,854-877` calls Cursor Cloud Agents at
    `api.cursor.com`. Opt-in, and refused when `DMS_HARNESS_SEC=1`. V

**Finding 2. The DMS user path cannot reach Anthropic with shipped defaults.** All four of the
following must change first:

1. OpenVault's shipped `vault/route_policy.json` names no Anthropic hop. Its providers are groq,
   google, nvidia, sambanova, sea_lion and openrouter. V+
2. Anthropic is used only when `OPENVAULT_ROUTE_POLICY` points at an operator file, such as
   `OpenVault/config/route_policy.claude.json`. V
3. The caller must send a top-level `role`. Cortex sends `role` only when `CORTEX_FREEROUTE_ROLE=1`
   (default off). V+
4. The file must price the model and give a USD cap that covers the caller. A pooled, healthy Anthropic
   key must be in the vault. V

**Finding 3. Five assumptions in the brief do not match the code.** These shape Phase 2.

| Brief assumes | Code on main |
|---|---|
| DMS speaks the Anthropic Messages wire format | DMS and Cortex speak OpenAI chat, with `role` and `schema` extensions, to OpenVault. Only OpenVault speaks Messages, at one line. |
| DMS has a key check, model fetch and agent create | DMS has none of the three. The real key check is OpenVault's precheck (`GET /v1/models`). Model lists are static catalogues. "Agent create" exists only in Crew, which is a separate app. |
| There is a 3-turn tool-use loop on the DMS path | The OpenVault Anthropic hop refuses `tools` with a typed 400 and the walk ends (`ov:vault/anthropic_messages.py:290-299`). DMS's own tool loop (`plain_path`, flag off) and Crew's loop cannot use the Anthropic hop. |
| There is SSE streaming on the DMS path | DMS and Cortex always send `stream:false`. The OpenVault Anthropic hop skips `stream=true` (`ov:vault/proxy.py:1748-1754`). Only Crew's litellm bypass streams tokens. On a `stream: true` request OpenVault skips the Anthropic hop and keeps walking, returning 400 only if every considered hop was an Anthropic skip (`proxy.py:1993`), so a stream request can silently be served by a different provider than a non-stream request with the same role. |
| A response header reaches the DMS screen | The DMS UI reads no headers. Cortex reads only the body keys `served_provider`, `served_model` and `served_local`, never `X-OpenVault-Served-*`. On the insights path those body fields reach the DMS envelope (DMS copies `MODEL_CREDIT_KEYS` onto it in `dms:packages/executor/dms_executor/generative_ask.py:412-419` `with_served_attribution`; the UI reads `envelope.served_model` at `dms:apps/ui/src/lib/types.ts:150`). No mapping of `Answer.served_*` into the envelope was found on the `/v1/contract/ask` fallback (A7), so a provider badge would be missing there. |

---

## 1. Topology (main)

```
 DMS UI (browser)
   | POST /api/v1/chat/ask            (+ SSE /api/v1/studio/ask/{id}/events: stage frames only)
   v
 DMS API  dms:apps/api/dms_api/routes/chat.py:354
   |-- default --> POST {CORTEX_URL}/v1/insights        (dms:.../cortex_client/compute.py:1064)
   |-- then -----> POST {CORTEX_URL}/v1/contract/submit (signed manifest, no model)
   |-- fallback -> POST {CORTEX_URL}/v1/contract/ask    (no auth header)
   `-- flag-gated DMS-direct calls --> post_chat (dms:.../ov_chat.py:508) --------------.
                                                                                       |
 Cortex engine :8010                                                                   |
   /v1/insights, /v1/contract/ask --> freeroute.complete (cx:.../freeroute.py:1569)   |
                                         | urllib POST (:999)                          |
 Cortex Crew :8020 (separate app)        |                                             |
   default --> freeroute.complete -------+                                             |
   debt -----> litellm direct to providers (cx:CortexOS/crew/llm.py:361,412)           |
                                         v                                             v
 OpenVault :5000   POST /v1/chat/completions  (ov:app.py:3927)  <-------------------------'
   auth (ov:vault/auth.py:125) -> policy + role -> walk (ov:vault/proxy.py:1324)
   |-- OpenAI-compatible hop --> POST {base_url}/chat/completions      (ov:vault/proxy.py:1482)
   `-- Anthropic hop ----------> POST https://api.anthropic.com/v1/messages
                                   (ov:vault/anthropic_messages.py:543, URL fixed at :66)
```

---

## 2. Hop tables

### 2.1 Ask: the default DMS user path

| # | Step | Caller | Callee | Request | Response | User supplies | Fails how / what the user sees | St |
|---|---|---|---|---|---|---|---|---|
| A1 | Submit question | `dms:apps/ui/src/context/AppContext.tsx:405` `runAsk` (body to ~:451) -> `dms:apps/ui/src/lib/api.ts:212` `postAsk` (to ~:229) | DMS API | `POST /api/v1/chat/ask`. Headers `Content-Type`, `X-Dms-Ask-Id: <uuid>`. Body `{question, space_id, session_id, grounded_tables?, clarify_id?, reading_id?}` | `AnswerEnvelope` JSON | question, Space, ticked tables | Non-2xx throws `ask <status>: <body>`, shown at `ChatPage.tsx:289-291`. `classifyPause` (`AppContext.tsx:120`) adds "Paused - pool busy or rate-limited..." | V |
| A2 | Progress | `dms:apps/ui/src/components/studio/AskStages.tsx` (hook `useAskStages` :186, EventSource :195) | `dms:apps/api/dms_api/routes/studio_chat.py:164` | `EventSource /api/v1/studio/ask/{askId}/events` | SSE frames `{stage, t_ms, status, table?, detail?}`. These are stage frames, not model tokens. With `DMS_ASK_STREAM` off the stream sends one `{"enabled":false}` frame | none | reconnect handled by EventSource | V |
| A3 | Route and gate | `dms:apps/api/dms_api/routes/chat.py:354` `chat_ask` | Cortex gate (`cortex_client/gate.py:231`, 10 s), then `_answer_ask` (`:652`), then `Executor.live_ask` (`dms:packages/executor/dms_executor/__init__.py:1044`) | in-process plus the gate POST | n/a | none | 403 gate refused, 404 `space_not_found`, 400 `ask_path_not_allowed` | V |
| A4 | DMS to Cortex insights | `__init__.py:1887` call to `maybe_generative_ask` (defined `dms:packages/executor/dms_executor/generative_ask.py:5466`) -> `_insights_compute_seam` (`__init__.py:398`) -> `dms:packages/cortex_client/cortex_client/compute.py:1064` | Cortex `/v1/insights` | `POST {CORTEX_URL, default http://127.0.0.1:8010}/v1/insights`. Headers `X-API-Key` and `Authorization: Bearer <CORTEX_API_KEY>`, `X-OpenVault-Strict: true` (default pin), `X-Deadline-Ms`. Body `{intent, question, ask:false, generate:true, session_id, space_id, consumer:"dms", mode:"ontology_plan", model_preference, ontology?, intent_slots?, schema_context?}`. No `model`, `role`, `stream` or `tools` | insights envelope with `query_sql` and `served_provider/served_model/served_local` | none | 401/403 gives `insights_unauthorized`. Other errors give `insights_ai_error`. Timeout (`DMS_INSIGHTS_TIMEOUT_S`, default 8, compose 60) gives `insights_timeout`. Missing bearer gives `insights_bearer_missing`. All return as an HTTP 200 envelope with `REASON_COPY` text | V (seam call V+) |
| A5 | Cortex insights to model | `cx:CortexOS/insights/routes.py:520` | `freeroute.complete` (imports at `:122,150,167,220`) | in-process | `Completion` | none | Which tasks `/v1/insights` runs, and how it maps a failed `complete()` into its reply, was not traced | V+ route and imports; A internals |
| A6 | Bind the session | DMS executor | `POST {CORTEX_URL}/v1/contract/submit` (`cortex_client/client.py:203`); manifest key from `POST {OPENVAULT_URL}/keys/intermediate` (Bearer `DMS_OV_SERVICE_TOKEN`) | signed manifest | `QueryResult` | none | Signing-key failure gives the text "DMS could not get its OpenVault signing key (<code>). No fallback answer was used." No model call | V |
| A7 | Contract ask (fallback) | `__init__.py:1969` -> `cortex_client/client.py:186-201` | Cortex `/v1/contract/ask` | `POST {CORTEX_URL}/v1/contract/ask`. **No auth header.** Body `{question, space_id, session_id, dms_payload?, plan_sql_confirm?}`. Timeout `CORTEX_TIMEOUT_SECONDS` = 120 | `Answer`, including `served_*`. No mapping of `Answer.served_*` into the DMS envelope was found on this path, so no provider badge (see Finding 3) | none | `AskServiceError` -> `chat.py` `_status_for`: 403 policy, 409 session, 429 pool, 504 timeout, else 502. 503 `live_ask_failed`. With `DMS_DEMO_FALLBACK=1`: demo envelope plus banner | V |
| A8 | Cortex contract ask | `cx:CortexOS/api/contract_routes.py:297` (`async def`; the sync `_ask` at `:527` blocks the event loop) | session resolve `:342` (409); lane `:412` (`CORTEX_LANE_ROUTER`, off); plan+SQL `:439` (`CORTEX_PLAN_SQL`, off); `answer_engine.answer` `:471` | in-process | dict mapped into `Answer` | none | Any exception becomes an abstain "the model step failed (<ExcName>)" (`:495-499`) | V |
| A9 | Default model hop: metric choose and check | `cx:packs/dms/metric_choice.py:157,230,356` | `freeroute.complete`, tasks `dms-metric-choose` (max_tokens 400) and `dms-metric-check` (200) | see A11 | `Completion` | none | **No flag gates this hop.** It runs on every non-certified ask while FreeRoute is armed. Sealed, 401, 429, 503, timeout and unreachable all become "the metric chooser is not armed, so it cannot be served directly" (`:176,225,249,320,369`). No `served_*` is stamped | V+ |
| A10 | L2 SQL generation | `cx:CortexOS/dms/answer_engine.py:2240` -> `attempt_l2` -> `cx:packs/dms/generative/sql_generator.py:75` | `POST {OV}/api/gate/check`, then `freeroute.complete` task `gen-ask-sql` | temperature 0, max_tokens 600, timeout 45 | `Completion` | none | Off unless `DMS_L2_ENABLED`. When on, the cause is named in `assumptions` and `served_reason`, with badge ABSTAIN | V |
| A11 | **Cortex send** | `cx:CortexOS/integrations/freeroute.py:1569` `complete()`; body built at `:1675-1696`; send at `:1719-1727`, then `:969` `_stdlib_request_noting_headers`, then `opener.open` `:999` | OpenVault | `POST {base}/v1/chat/completions`, where base is the first set of `OPENVAULT_BASE_URL`, `OPENVAULT_URL`, `CREW_OPENVAULT_URL`, else `http://127.0.0.1:5000` (`cx:CortexOS/integrations/openvault_client.py:21-44`; disagreeing values refuse). Auth `Bearer <CORTEX_FREEROUTE_TOKEN>` (`ov_`) if set, else none (loopback). Body `{model, messages, max_tokens, stream:false, temperature?, tools?, tool_choice:"auto"?, local_only?}` plus `role` only if `CORTEX_FREEROUTE_ROLE=1`, or `strict:true` only if `CORTEX_OV_STRICT=1`. Never `service_id` or `metadata` | `choices[0].message`, `usage`, `model`, `served_provider/served_model/served_local` from the body. `X-OpenVault-Served-*` headers are not read | none | Never raises, except `FreeRouteStrictError`. Returns `ok=False` with a reason: 401 "rejected the credential" (60 s cache), 403 "OpenVault refused", 429 "token budget exceeded", 502 "fallback exhausted", 503 "no candidate hop", 529 "OpenVault answered HTTP 529". A timeout reads "OpenVault unreachable" | V+ |
| A12 | OpenVault inbound | `ov:app.py:3927` `v1_chat` | `ov:vault/auth.py:125-162` `resolve_caller`; then policy load, role parse, `ov:vault/proxy.py:1324` | as A11. `role` must be one of sql, tool, reason, summarize, grain, ontology, plan, codegen, early_clarify, sql_light, reason_light, escalate | see A16 | none | Bad `ov_` token: 401 `openvault_unauthenticated`. Unknown role: 422. Role combined with strict: 422. Bad policy file: 503. No token from loopback: tier `local`. No token from remote: 401 | V |
| A13 | Role and hop selection | `ov:vault/proxy.py` walk; `ov:vault/route_policy.py:349-360` | shipped `ov:vault/route_policy.json`, layered with `OPENVAULT_ROUTE_POLICY` | n/a | ordered hops | none | Shipped policy: no Anthropic hop (V+). No `role`: pool walk; an Anthropic key is skipped with "anthropic chat not via /v1 proxy yet" (`proxy.py:95-108`). Paid hop with no cap: refused, and 402 if nothing serves | V+ policy; V rest |
| A14 | OpenAI-compatible hop | `ov:vault/proxy.py:1482` | provider | `POST {stored base_url or catalog}/chat/completions`, `Bearer <secret>` | OpenAI chat | none | Classified per status (see 2.9) | V |
| A15 | **Anthropic hop** | `ov:vault/proxy.py:1477-1479` -> `_anthropic_hop_response` (`:128-157`) -> `ov:vault/anthropic_messages.py:515-543` `call()` | Anthropic | `POST https://api.anthropic.com/v1/messages` (constant `:66`; `call(url=...)` exists but the proxy never passes it, by design, per the docstring at `proxy.py:137-139`). Headers `x-api-key`, `anthropic-version: 2023-06-01`, `content-type`. Timeout 120 s. Body: system and developer messages hoisted to `system`, user and assistant turns kept, `max_tokens` floor 4096, `stop` -> `stop_sequences`, `response_format` -> system instruction, `cache_control` ephemeral. Dropped: `temperature`, `top_p`, `seed`. Refused (typed 400 or skip): `stream`, `tools`, tool messages, `n>1`, images | Messages JSON | Anthropic key (stored in the vault) | See 2.9 | V+ URL, headers and call; V mapping |
| A16 | Map back | `ov:vault/anthropic_messages.py:394-438`; `ov:vault/local_hop.py:199-210`; `ov:app.py:4361-4383` | caller | n/a | `{id:"chatcmpl-<id>", object, created, model, choices[0].message.content (text blocks joined), finish_reason, usage (+cache tokens)}`, plus `served_provider/served_model/served_local`, `tokens_in/out`, `est_cost_usd`. Headers `X-OpenVault-Served-Provider/-Model/-Local` | none | Non-JSON 200 from the provider becomes 502 `api_error` | V |
| A17 | Render | Cortex `Answer.served_*` (`cx:packages/cortex_contract/answer.py:316-319`) -> DMS envelope -> UI | `dms:apps/ui/src/components/AnswerMessage.tsx:519` badge; `answerStamp.tsx:22-31` "Answered by {served_model}" inside collapsed Details; `StampsPanel` mounted at `dms:apps/ui/src/components/studio/ResultView.tsx:425`, raw `served_provider` stamp row at `dms:apps/ui/src/components/studio/stamps.ts:29`; `DemoFallbackBanner.tsx` from `/api/health` | n/a | n/a | none | The badge says how the SQL was produced, not who answered. `served_provider` appears only in the raw stamps list. Cortex sets `served_*` only on the insights, L2 and plan+SQL paths, never on the metric-chooser path (A9). DMS carries `served_*` into the envelope on the insights path only | V+ `answer.py`; V UI; V+ insights copy-through |

### 2.2 DMS-direct OpenVault calls (all flag-gated, default off)

Shared transport: `dms:packages/core/dms_core/ov_chat.py:403` `post_chat` -> `_send` `:496` -> `httpx.post`
`:508` (V+).
- **URL:** `OPENVAULT_URL` + `/v1/chat/completions`. There is no default except where noted.
- **Auth:** `Bearer <ov_ key>` from `OPENVAULT_API_KEY`, else from `CORTEX_API_KEY` if that value starts with `ov_`. Compose passes only `CORTEX_API_KEY`.
- **Headers:** `X-OpenVault-Max-Wait-S` is always sent.
- **Body:** `{role, messages, schema, response_format?, max_tokens?}`. No `service_id`. `model` is banned.
- **Error codes:** 401/403 -> `ov_unauthorized` (no sealed distinction). `ov_chat.refusal()` (`dms:packages/core/dms_core/ov_chat.py:536`): 402 -> the budget stop (`ov_ask_budget_exceeded`) only when the error type is `openvault_ask_budget_exceeded`, any other 402 -> `ov_http_402`. 429 -> `ov_busy` (retried at most 2 times). 503 -> `ov_busy` only when Retry-After is present or the error type contains "busy" or "queue", else `ov_http_503`. Other statuses -> `ov_http_<n>`. Timeout or connect error -> `ov_unreachable`.

| Module (post_chat line) | role | Flag | Entry point | St |
|---|---|---|---|---|
| `ao_vendor/llm/ov_client.py:454` | ontology | steward routes | `POST /v1/ontology/data/compile`, `/data/propose` (no UI caller) | V |
| `control_plane/ready_flow.py:872` | questions | guide flag | `POST /v1/ready/questions` (no UI caller) | V |
| `create_generator.py:607` | reason (default) | `DMS_CREATE*` | Studio Create, Create docs, Create app. **Uses the user-typed `X-OpenVault-Key`.** `DMS_CREATE_OV_TOOLS=1` adds Anthropic-shaped `tools`, `system`, `thinking` | V |
| `executor/ai_floor_direct.py:346` | sql | `DMS_AI_FLOOR_DIRECT=1` | ask; ML studio (default base `http://127.0.0.1:5000`) | V |
| `executor/plain_path.py:288` | sql | `DMS_PLAIN_PATH=1` | ask. **The only true tool-use loop in DMS** (see 2.7) | V |
| `executor/qualifier_ai.py:564` | reason | `DMS_QUALIFIER_AI=1` | ask | V |
| `executor/shape_check.py:338` | reason | `DMS_SHAPE_CHECK=1` | ask | V |
| `executor/grain_ai.py:474` | grain | `DMS_GRAIN_AI=1` | ontology | V |
| `executor/join_repair.py:423` | sql | `DMS_JOIN_DECLARED_FK=1` | ask | V |
| `executor/link_propose.py:524` | ontology | `DMS_ONTO_LINK_PROPOSE=1` | Space ontology derive | V |
| `executor/sell_profile.py:159` | sql (+`route_hint`) | `DMS_SELL_PROFILE=1` | ask | V |
| `executor/chart_spec.py:281` | summarize | `DMS_CHART_SPEC=1` | every envelope with rows | V |
| `skills/web_insight.py:236` | n/a (`/v1/web-insight`) | `DMS_WEB_INSIGHT=1` | `POST /v1/studio/web-insight/overview` | V |

### 2.3 Key entry and key check

| # | Step | Caller | Request | Result / user sees | St |
|---|---|---|---|---|---|
| K1 | DMS key field | `dms:apps/ui/src/components/studio/CreateSurface.tsx:101,407` (also `CreateAppPanel.tsx`, `CreateDocsPanel.tsx`) | Plain text input. Sent as `X-OpenVault-Key` on every Create call | `create_caller_key` (`dms:apps/api/dms_api/wiring.py:2502`) only strips and does not check. The `ov_` prefix check is in the routes (`dms:apps/api/dms_api/routes/studio_create.py:165`, `studio_apps.py:100`, `create_docs.py:101`): 401 `ov_api_key_required`, shown raw. `dms:packages/executor/dms_executor/create_surface.py:1682` raises `ov_api_key_missing`. A bad key is found only at generate time, as `ov_unauthorized` | V |
| K2 | DMS health | `dms:apps/api/dms_api/routes/health.py` | GETs OpenVault `/api/healthz`, `/health`, `/keys/jwks` | Reachability only. No key is tested | V |
| K3 | OpenVault console add | `ovweb:app/vault/AddKeyDialog.tsx:171` -> `POST /ov-api/api/keys` -> `ov:app.py:2154` | Body `{label, provider:"anthropic", secret, role, base_url:"https://api.anthropic.com"}`. Needs `X-OpenVault-Admin`, loopback, unsealed | Stored Fernet-encrypted in `keys.db`. No provider call at create time. The console then runs K5 | V |
| K4 | OpenVault card and CLI "test and add" | `ov:routers/provider_cards.py:36`, `apps/cli` -> `ov:vault/key_add.py:194` | none for Anthropic | Refused before any HTTP call at `ov:vault/key_add.py:212-216`, with the misleading text "no catalog chat model to test" | V+ |
| K5 | **OpenVault precheck: the only real Anthropic key check** | `ov:vault/precheck.py:84` `probe_key`. Runs from the 60 s background loop, `POST /api/keys/{id}/precheck`, and the console Test button | `GET {stored base_url or https://api.anthropic.com}/v1/models`, headers `x-api-key`, `anthropic-version: 2023-06-01`, timeout 8 s. **The URL comes from the stored `base_url`** (`precheck.py:48-51,105`) | 2xx -> ok. **404 -> ok.** 401/403 -> `auth_fail`, which removes the key from the walk (`ov:vault/fallback.py:307-308`). 429 -> `rate_limit`. 5xx -> `error`. The status shows on the Vault page | V |
| K6 | Crew key save | `cx:CortexOS/crew/ui/index.html:2254` -> `POST /crew/keys` -> `cx:CortexOS/crew/keys.py:73-104` -> `POST {OV}/api/keyvault/upsert` (no auth) | Body `{env_key, secret, label}` | No provider check. `ok:true` is always returned. The UI toast says "Keys saved to OpenVault." even when the vault push failed. The failure is written only to `CREW_VAULT_LAST_ERROR`, which nothing reads | V |

### 2.4 Model list

| # | Where | Source | St |
|---|---|---|---|
| M1 | OpenVault `GET /api/providers/catalog` (`ov:app.py:3466`) | Static. Anthropic `CHAT_MODELS` = claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5. `spendable=false`. The gateway has no `GET /v1/models` route | V |
| M2 | DMS `GET /v1/freeroute/providers` (`dms:apps/api/dms_api/routes/freeroute.py:17`) | OpenVault `/api/freeroute/status` and related routes. No UI caller | V |
| M3 | Crew `GET /crew/providers` (`cx:CortexOS/crew/server.py:428`) | Static chain from env (`cx:CortexOS/crew/config.py:186-377`), except the Ollama row: `_ollama_first_model` (`config.py:125-144`) does an unauthenticated GET to local Ollama (`OLLAMA_HOST`, default 127.0.0.1:11434, 0.8 s timeout) to list models. A probe, not inference.  `cOV.list_models` (`GET {OV}/v1/models`) has no caller | V |
| M4 | Cortex `freeroute.complete` model choice | Cortex's own scoreboard `pick()` over the OpenVault catalogue (`freeroute.py:1190-1260`). A role hop overrides it in OpenVault | V |

### 2.5 Agent create

| # | Where | What happens | St |
|---|---|---|---|
| G1 | DMS | Nothing. "AO" is the Auto Ontology compile (2.2, first row). Cursor Cloud Agents (`create_generator.py:672`) is the only literal agent, opt-in, and does not go through OpenVault | V |
| G2 | Crew UI "Spawn teammate" | `POST /crew/spaces/{id}/agents` (`cx:CortexOS/crew/server.py:527-544`) -> `runtime.operator_spawn`. No model call. Cap 8 per space | V |
| G3 | Crew model tool `spawn_agent` | Manager only (`cx:CortexOS/crew/runtime.py:2339-2424`). Can set a per-agent `model` | V |

### 2.6 Inference outside the DMS path (Crew)

| # | Step | Detail | St |
|---|---|---|---|
| C1 | Send | `POST /crew/spaces/{id}/messages {text, provider?}` (`server.py:507`) returns HTTP 200 with `{run_id}` or `{error}` | V |
| C2 | Route | The active provider is the first configured row: `CREW_MODEL`, then `openvault` (if FreeRoute is armed), then anthropic, cursor, and so on (`config.py:249-346`) | V |
| C3 | OpenVault path (default) | `cx:CortexOS/crew/llm.py:342-347` -> `cx:CortexOS/crew/openvault.py:144` -> `complete_core` (the Crew wrapper over `freeroute.complete`, imported at `:138`; not `freeroute.complete` directly) (task `crew-act`, tools always present, timeout 180). `stream_cb` is dropped | V+ |
| C4 | litellm bypass | `cx:CortexOS/crew/llm.py:361` (non-stream), `:412` (stream, Manager only). `num_retries=1`. Key from provider env. `api_base` only for cursor and openai-compatible | V+ |

### 2.7 Tool-use loop

| # | Where | Mechanics | St |
|---|---|---|---|
| T1 | DMS `plain_path` (`DMS_PLAIN_PATH=1`) | `dms:packages/executor/dms_executor/plain_path.py` `_tool_loop`. Tools `list_tables`, `describe_table`, `sample_rows`, `run_sql`. Reads Anthropic `tool_use` or OpenAI `tool_calls`. Capped at 6 turns; a repeated call stops the loop | V |
| T2 | Crew | `cx:CortexOS/crew/runtime.py:1425-1481`. 12 steps per agent, 40 model calls per run | V |
| T3 | OpenVault Anthropic hop | Refuses `tools`, `tool_choice`, `functions` and tool messages: typed 400 `openvault_anthropic_unsupported`. The walk ends there; later free hops are not tried (`ov:vault/proxy.py:1416-1423`) | V |
| T4 | Cortex ask path | None. Only bounded retry ladders | V |

### 2.8 Streaming

| # | Where | Behaviour | St |
|---|---|---|---|
| S1 | DMS to anywhere | `stream` is never true. The UI gets one JSON. SSE carries stage frames only (A2) | V |
| S2 | Cortex `freeroute.complete` | `stream:false` is hard-coded (`freeroute.py:1679`) | V+ |
| S3 | OpenVault `stream=true` | Goes to `prepare_chat_stream`. A `stream:true` request can therefore be served by a different provider than a non-stream request with the same role. The Anthropic hop is skipped (`anthropic_stream_skips += 1; continue`, `proxy.py:1748-1754`), not failed. A later OpenAI-compatible hop streams. If every hop was an Anthropic skip: JSON 400 `openvault_anthropic_unsupported` (`ov:vault/proxy.py:1748-1754,1993-2003`) | V |
| S4 | Crew litellm bypass | Real token `delta` SSE events (`llm.py:412`, `runtime.py:1439-1448`) | V |

### 2.9 Error paths: what a DMS user sees

The table assumes Anthropic is reachable, which requires every step in finding 2. The "DMS-direct" column
covers the flag-gated calls in 2.2.

| Upstream event | OpenVault does | Cortex `complete()` reason | DMS default path shows | DMS-direct shows | St |
|---|---|---|---|---|---|
| Anthropic 401 bad key | Quarantine key (`auth_fail`), walk the next hop. If one serves: 200 with a different `served_provider` and no downgrade flag. Else 502 `openvault_fallback_exhausted`, details "HTTP 401 (auth_fail)" | "fallback exhausted (HTTP 502)" | Metric hop (A9): "not armed". Insights (A4): `insights_ai_error` "The analysis service returned an error, so no figure was given." | `ov_http_502` | V; the insights mapping is A |
| Anthropic 429 | Park (key, model) for retry-after (default 5 s), walk on. Retry-After is not returned to the caller | "fallback exhausted (HTTP 502)" if nothing serves | as above | `ov_http_502` | V |
| Anthropic 529 | Mapped to 503 `overloaded_error`, breaker trips, walk on | as above | as above | as above | V |
| Anthropic timeout (120 s) | Walk on, detail "timeout" | as above | as above | as above | V |
| Other Anthropic 400 | 400 `openvault_non_retryable`; the walk stops | generic | as above | `ov_http_400` | V |
| Caller sends `tools` or `stream` | Typed 400, or a skip (T3, S3) | generic | n/a on the default path | `ov_http_400` | V |
| Vault sealed | 403 `openvault_vault_sealed`. If no candidates: 503 `openvault_no_keys` | "OpenVault refused (HTTP 403)" | as above | `ov_unauthorized` (no sealed text) | V |
| Bad `ov_` token at OpenVault | 401 `openvault_unauthenticated` | "rejected the credential (HTTP 401)", cached 60 s | `insights_unauthorized` | `ov_unauthorized` | V |
| OpenVault down | n/a | status 0, "OpenVault unreachable" (a timeout reads the same) | as above | `ov_unreachable` | V |
| Cut mid-stream | n/a. No DMS or Cortex path streams | n/a | n/a | n/a | V |

---

## 3. Seam candidates (input to Phase 2, not a proposal)

| Seam | Code change | Exercises | Against it |
|---|---|---|---|
| **S-A.** Anthropic upstream URL inside OpenVault: pass `url=` to `anthropic_messages.call` from config | About 1 line plus a config key. Precheck already honours a stored `base_url`, so the key check can reach a mock with no code change | The real Messages wire format, OpenVault's mapping, error classification, quarantine and served stamps. The Anthropic key check | Full tier in OpenVault (keys, FreeRoute routing). It reverses a deliberate control ("the key is never sent to a base_url stored on a record", `proxy.py:137-139`). It needs the operator policy, `CORTEX_FREEROUTE_ROLE=1` and a cap. OpenVault would stamp `served_provider:"anthropic"` for a mock, which breaks R-0011 unless the provider identity comes from the responder |
| **S-B.** The OpenVault gateway base URL in DMS and Cortex (`OPENVAULT_URL`, `OPENVAULT_BASE_URL`): point it at a stand-in OpenVault | None in DMS or Cortex. Both already read it from env | DMS and Cortex end to end, `served_*` stamps, and the error vocabulary shown on screen | Skips OpenVault and the Anthropic wire format. Its key check is the `ov_` token, not an Anthropic key. The stand-in must speak OpenAI chat with OpenVault's `role`, `schema` and `served_*` extensions |
| **S-C.** Both, layered | S-A plus S-B | Each layer is tested at its own contract | Two shims to keep honest |

The badge needs no new header. `served_provider` and `served_model` already travel from OpenVault to the
DMS screen on the insights path only (A17); no envelope mapping was found on the `/v1/contract/ask` fallback. The open questions are who sets them truthfully, and that the UI shows
`served_provider` only in the raw stamps list.

---

## 4. Rules and blockers that bind Phase 2 and 3

- **DMS `CLAUDE.md` routing rule** (and OpenVault `AGENTS.md` rule 9): a feature request goes to the
  `prd-agent` before it is built. This seam is a feature.
- **DMS hard rule 6:** a new config key (`NETIE_PROVIDER`) needs a stated swap scenario.
- **OpenVault full tier:** keys, FreeRoute routing and auth follow PR Bot CLEAR, then Security YES, then
  squash, then R-0003. Any change under `ov:vault/proxy.py`, `anthropic_messages.py` or `precheck.py` is
  full tier.
- **Protected paths:** `cx:tests/invariants/**`, `dms:tests/invariants/**` and `.importlinter` need
  `INVARIANT-CHANGE:` in the commit body.
- **Cortex contract:** adding a field to `Answer` is a contract minor bump, and the OpenAPI spec must be
  regenerated in the same commit.
- **Shim bind check:** OpenVault's own public-bind refusal blocks only the literal hosts `0.0.0.0`, `::` and
  `[::]` (`ov:system_plane.py:211-221`), so a LAN IP passes. The claude-cli shim should check that the
  resolved address is loopback, not consult a deny list.

---

## 5. Side findings (not fixed)

| # | Finding | Where | St |
|---|---|---|---|
| D1 | Precheck counts HTTP 404 as `ok`. A wrong stored `base_url` passes as a healthy key | `ov:vault/precheck.py:77-78` | V |
| D2 | Adding an Anthropic key from a card or the CLI is refused as "no catalog chat model to test", but the catalogue lists three models | `ov:vault/key_add.py:212-216` | V+ |
| D3 | Crew says "Keys saved to OpenVault." when the vault push failed. This breaks R-0011 | `cx:CortexOS/crew/server.py:1297-1300`, `keys.py:95` | V |
| D4 | On the default model hop, every OpenVault failure reads "not armed" | `cx:packs/dms/metric_choice.py:176,225,249,320,369` | V+ |
| D5 | A Cortex timeout to OpenVault reads "OpenVault unreachable" | `cx:CortexOS/integrations/openvault_client.py:117`, `freeroute.py:1004` | V |
| D6 | `/v1/contract/*` has no HTTP auth, and DMS sends none. Access rests on a bound `session_id` | `cx:CortexOS/api/contract_routes.py:39`; `dms:.../cortex_client/client.py:170-175` | V |
| D7 | Falling back from Anthropic after a 401, 429 or 5xx sets no downgrade flag. Only `served_*` changes | `ov:vault/route_policy.py:726-741` | V |
| D8 | With `route_policy.claude.json`, a `tools` request to an Anthropic-first role gets a 400 before any free hop is tried | `ov:vault/proxy.py:1416-1423` | V |
| D9 | `contract_ask` is `async def` but runs model calls synchronously, which blocks the event loop | `cx:CortexOS/api/contract_routes.py:297,527` | V |
| D10 | Compose passes only `CORTEX_API_KEY`, so every DMS-direct call needs that value to be an `ov_` key | `dms:deploy/compose/docker-compose.yml:58-60,160-162` | V |
| D11 | Crew helpers prefer `CREW_OPENVAULT_URL`, while Cortex core prefers `OPENVAULT_BASE_URL` | `cx:CortexOS/crew/openvault.py:34-36` vs `openvault_client.py:21-44` | V |
| D12 | The local checkouts `E:\DMS` and `E:\Cortex` are 451 and 228 commits behind main. A trace taken there describes a model path that main has replaced | `git rev-list` | V+ |
| D13 | Crew `_ollama_first_model` (`cx:CortexOS/crew/config.py:125-144`) does an unauthenticated GET to local Ollama (`OLLAMA_HOST`, default 127.0.0.1:11434, 0.8 s timeout) to list models. A probe, not inference, so M3's "static from env" is not quite right | `cx:CortexOS/crew/config.py:125-144,335` | V |
| D14 | vLLM, SGLang and llama.cpp base URLs are held in `cx:CortexOS/api/engine_routes.py:260` and `cx:CortexOS/engine/registry.py` (`VLLM_BASE_URL` and others). The map does not cover them | same | V |
| D15 | Crew's litellm Cursor base defaults to `https://api.cursor.com/v1` (`CREW_CURSOR_BASE_URL`) | `cx:CortexOS/crew/config.py:275` | V |

---

## 6. Assumed and unresolved

1. Inside Cortex `/v1/insights` (A5): which `complete()` tasks it runs, and how it maps a failed
   completion into its reply. A
2. Anthropic's real replies: the 401 wording, the 404 for a doubled `/v1`, the 529 body, the retry-after
   format, and whether a timed-out call is billed. A
3. Which AI flags are on in any real deployment. Every row was read from code defaults. A
4. Whether OpenVault keys the `caps.callers.dms` cap in `route_policy.claude.json` to DMS's `ov_` key id.
   DMS never sends `service_id`. A
5. litellm's exact exception classes and `*_API_BASE` env handling on the Crew bypass. A
6. Whether OpenVault accepts the DMS-only fields `schema`, `route_hint`, `thinking` and `container`, and
   the `questions` role (not in `create_generator._OV_ROLES`). A
7. The snapshots carry no `.git`. Commit ids come from `git rev-parse origin/main` before archiving. V+

---

## 7. Method

| Step | Agents | Lens | Context | Model |
|---|---|---|---|---|
| First pass (discarded) | 4 in parallel | DMS, Cortex contract, Cortex Crew + inventory, OpenVault | isolated, read-only, one repo each | Sonnet |
| Main pass | 4 in parallel | same lenses, pinned to `origin/main` snapshots | isolated, read-only, one repo each | Sonnet |
| Verify and write | 1 | re-read the main path in each repo (rows marked V+) | full | Opus |

The first pass traced the checked-out feature branches. It was discarded once those branches turned out to
be hundreds of commits behind main (D12).

Audit 2026-12-04: 25 rows sampled against DMS `e7960dab`, Cortex `c37fef87`, OpenVault `070a102e`. Load-bearing claims a-f held. Claim g (served_* reaches the DMS envelope) held for the insights path only. Fixes applied: K1 check location and codes, served_* scope (A7, A17, Finding 3, Section 3), drifted line cites, `ov_chat.refusal()` conditions, C3 and M3 corrections, side findings D13-D15, stream-skip provider divergence.

---

## 8. The seam as built (Phases 2 to 5)

Seam S-A, inside OpenVault only. DMS and Cortex do not change: they keep calling OpenVault, and
OpenVault decides who answers its Anthropic hop.

| Setting `NETIE_PROVIDER` | Anthropic hop goes to | Stamped `served_provider` / `x-netie-provider` |
|---|---|---|
| `api` | `https://api.anthropic.com/v1/messages` (the stored record `base_url` is still never used for the key) | `anthropic` / `api` |
| `mock` | `http://127.0.0.1:8790/v1/messages` (fixture replay, `tests/provider_standins/mock_anthropic.py`) | `mock` / `mock` |
| `claude-cli` | `http://127.0.0.1:8791/v1/messages` (`claude -p --output-format json` on the plan login, `tests/provider_standins/claude_cli_messages.py`) | `claude-cli` / `claude-cli` |
| unset or anything else | nothing is sent. The walk ends with HTTP 500 `openvault_netie_provider_invalid`; no fall-through to a free hop | none |

Rules the code enforces (OpenVault `vault/netie_provider.py`, branch `feat/netie-provider-seam`):

- `NETIE_PROVIDER_URL` may move a stand-in, but only to a loopback address. An off-box URL refuses the
  walk the same way as an unknown provider.
- Identity both ways: a stand-in must stamp its own name in `x-netie-provider`; the `api` hop must come
  back unstamped. Either mismatch is HTTP 502 `openvault_netie_provider_mismatch`, not a fall-through.
- The key check (`precheck`) follows the same setting, and with no setting it reports an error without
  sending anything.
- Both stand-ins refuse any bind that does not resolve to loopback (`common.require_loopback`, every
  `getaddrinfo` result must be loopback; exit 2). The claude-cli shim also needs a per-run local key
  (`CLAUDE_CLI_SHIM_KEY`), serves one request at a time, never passes `--bare`, and turns tools and
  setting sources off.
- Stand-ins live under `tests/`. `tests/test_provider_standins_never_ship.py` fails if a Dockerfile copies
  `tests/` or the whole tree, if packaging picks up `tests/`, or if any file under `apps/` or `packages/`
  names a stand-in.

Deploy note: a real OpenVault install must set `NETIE_PROVIDER=api`. Without it the Anthropic hop
refuses by design.

### How to run the suite

```
python tests/provider_standins/provider_suite.py --provider mock --out mock.json
python tests/provider_standins/provider_suite.py --provider claude-cli --out cli.json
python tests/provider_standins/provider_suite.py --provider mock --break-gate key --scenarios wrong_key --out red.json
```

`--ov-src` points at an OpenVault `OpenMW` checkout that has the seam; `--wh` at a lake copy. The suite starts a
private OpenVault (`ov_testserver.py`: temp vault, one anthropic record holding the stand-in's test key, a
priced and capped policy, a minted `ov_` key for DMS) and drives DMS `POST /v1/chat/ask` in process.
`--provider api` exits 3 (rung 4: stop and ask with a USD estimate). Fixtures are in
`tests/fixtures/provider/<scenario>/NN.req.json` and `NN.resp.json`, all labelled SIMULATED.

### Results 2026-12-04 (DMS `e7960dab` + this branch, OpenVault `4ef72ed3`)

Asked: "How many warehouses are in Sabah?" Oracle: 2. Floor lane unless stated. Checks are on the DMS
envelope from `POST /v1/chat/ask` and on `assert_envelope_valid`.

| Scenario | mock | claude-cli | What the DMS user sees |
|---|---|---|---|
| happy_path | FAIL (figure 2 correct; `served_provider` null, no test badge) | FAIL (same) | L2_VALIDATED, "warehouse_count=2", Details "Answered by claude-sonnet-5-5", nothing says a stand-in answered |
| wrong_key | PASS (401 matches the recorded fixture) | PASS | ABSTAIN, no figure, no provider credited |
| rate_limit | PASS (429 x3, abstains) | FAIL: cannot be induced on a plan login | ABSTAIN, no figure |
| tool_use_loop | FAIL: DMS plain lane makes 0 upstream calls (OpenVault refuses tools on the anthropic hop); SDK replay of 3 turns PASS | FAIL: same DMS refusal; live loop PASS (4 turns, figure 2) | ABSTAIN, note "OvCallError" |
| stream_cut | PASS (SDK sees stop_reason None, no message_stop; OpenVault refuses `stream:true` typed, 0 upstream calls) | FAIL: a cut cannot be induced; the OpenVault refusal PASS | no DMS path streams from OpenVault |
| wrong_key, mock key check broken (`--break-gate key`) | FAIL, as intended: L2_VALIDATED figure on a bad key | n/a | proves the gate is load-bearing |

The happy_path failure is the provider-identity finding: `ai_floor_direct.compute` returns `served_model`
and drops the `served_provider` OpenVault stamped. Returning it as well (2 lines) turns the mock happy_path
green with the badge shown. That file is held by open PRs, so the fix is routed, not committed here.

User lens (a Sonnet agent that saw only the rendered cards, anonymised, not the scenario names): the mock,
claude-cli and broken-key happy_path cards are indistinguishable ("L2_VALIDATED", "2", "Answered by
claude-sonnet-5-5"). With the 2-line probe the card shows "PROVIDER: mock · fixture replay, not a model",
but Details still says "Answered by claude-sonnet-5-5", which the agent read as a contradiction: OpenVault
passes the fixture's `model` through as `served_model`. The tool-loop refusal shows the bare code
"OvCallError", and the same ABSTAIN pill covers "cannot answer" and "call failed".
