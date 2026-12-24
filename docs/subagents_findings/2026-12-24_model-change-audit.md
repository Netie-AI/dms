# What breaks when the model changes (audit, 2026-12-24)

Read from dms at `claude/release-20261224` and cortex `main` (read only).
How to move to a new model: `docs/runbooks/new-model.md`.

| File | Assumption | What breaks |
|---|---|---|
| `dms_core/ov_chat.py` `direct_hops` | default hops `claude` then `cursor-agent`; 404/410 walks on | a retired model is replaced by another family with no word (unpinned; a pin stops it) |
| `dms_core/ov_chat.py` | NVIDIA and Gemini model ids are constants | that hop dies when the id is retired |
| exam shim on the NAS (not this repo) | ignores the request's `model` | every name, a made-up one too, is answered by `claude-sonnet-5-6`. A comparison "by model name" through it is not a comparison |
| `dms_executor/plain_path.py`, `inplace_ask.py` | OpenAI `tools` / `tool_calls` wire; 6 tool turns | a model that answers in text gets one nudge, then the ask is refused (safe) |
| `dms_executor/plain_path.py` `STATEMENT_TIMEOUT_S`=30 | one model call fits in 30 s (or `DMS_PLAIN_FIRST_CALL_S`) | a slower or more thinking model times out; seen under load in the A/A run |
| `dms_executor/ai_floor_direct.py` | `temperature: 0`, `max_tokens` 1500, JSON reply | a model that rejects `temperature`, or spends the budget thinking, returns nothing usable |
| `dms_executor/plain_path.py` `ov_chat` | `max_tokens` 4096 | same, on long answers |
| `onto_propose`, `onto_gap`, `estate_catalog`, `fde_advisor`, `qualifier_ai` | output budgets 2048 to 8192 | JSON cut at `finish_reason=length` (seen before) |
| `dms_core/deck_design.py` | 8000 tokens, JSON maybe fenced | cut deck spec |
| `dms_core/create_generator.py` | Anthropic `thinking: adaptive`, `code_execution_20250825`, skills container, assistant prefill | another provider, or a model without prefill, refuses the request |
| `dms_core/universal_connectors/harness.py` | `claude-sonnet-4-20250514` hardcoded | that leg fails once the id is retired |
| `scripts/verify/bird_run.py` | client model `haiku` by default | exam client silently becomes whatever the shim serves |
| cortex `CortexOS/config.py` | `gpt-4o-mini`, `gpt-4o` defaults | retired ids; DMS pin does not cover Cortex calls |
| cortex `CortexOS/crew/config.py` | pinned default ids per provider (`claude-sonnet-5`, `gemini-2.0-flash`, `llama-3.3-70b-versatile`, others) | each needs an env override when retired. `crew/llm.py` does refuse rather than fall back |
| cortex `CortexOS/crew/prompt_harness_climb.py` | "premium" decided by name prefixes | a new family name is classed wrong |
| cortex `CortexOS/rag/documents.py` | finish reason `""` or `stop` | a provider with another word for "done" loses cited answers (safe) |

Not audited: prompt wording quirks per model, refusal styles, effort settings
(DMS sends none).
