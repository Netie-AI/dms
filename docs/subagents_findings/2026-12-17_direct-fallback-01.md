# DIRECT-FALLBACK-01 keyed Sonnet hop

Keywords: DIRECT-FALLBACK-01, DMS_LLM_DIRECT_HOPS, KEY_ENV_NAME, ANTHROPIC_API_KEY, api.anthropic.com, DMS_LLM_DIRECT_KEYED_HOSTS, served_provider, anthropic-api, claude-code, EGRESS-GATE-01

Main idea: CLI shim stays the primary `DMS_LLM_DIRECT` hop. An optional third field `url|model|KEY_ENV_NAME` reads that env at call time, sends Bearer only to an allowlisted host (default `api.anthropic.com`), never logs the key, and stamps `served_provider` (`claude-code` vs `anthropic-api`). Walk on shim down/timeout/5xx/busy/empty, not on 400. Customer tenant still refuses the flag. Not PASS.

PREFLIGHT: HIT. `llm-direct-01` already had hops, keys-file nvidia/gemini, walk on 429/402/404/410/5xx/timeout/empty, and `served_provider`. This ticket adds env-var keys plus the Anthropic host allowlist.

## What

- `packages/core/dms_core/ov_chat.py`: third field is `ANTHROPIC_API_KEY` only (or keys-file aliases `nvidia`/`gemini`). `OPENVAULT_API_KEY` and any other env name refuse `llm_direct_key_env_refused`. An `ov_` value is never sent off-box. Loopback still sends no key.
- Allowlist default `api.anthropic.com`; extend `DMS_LLM_DIRECT_KEYED_HOSTS`. Other keyed hosts: `llm_direct_keyed_host_refused`.
- Anthropic OpenAI-compat adapter (that hop only): drop `temperature` when `< 1`, drop `top_p`, set `json_schema.strict=true`.
- Rule 14 exception recorded in CLAUDE.md and DR-0013. Customer tenant still refuses.
- Off-box hops ask the leave gate when `DMS_EGRESS_GATE=1`. Loopback does not.
- Example: `DMS_LLM_DIRECT_HOPS=http://127.0.0.1:8091/v1|claude,https://api.anthropic.com/v1|claude-sonnet-5-5|ANTHROPIC_API_KEY`. Set the key on the API process only; the shim still refuses to start if it sees that env.

## Tests

`tests/test_llm_direct_01.py` (mocked HTTP). Existing keys-file and walk tests kept.

## Remaining

Live NAS walk with a real shim down then Sonnet. Not PASS.
