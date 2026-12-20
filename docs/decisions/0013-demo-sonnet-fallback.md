---
status: proposed
date: 2026-12-17
decision-makers: founder (2026-12-17 18:36 SGT)
outcome: On the demo tenant only, the CLI shim stays the primary DMS_LLM_DIRECT hop. When it fails, DMS may call Anthropic's OpenAI-compatible chat endpoint with ANTHROPIC_API_KEY. A customer tenant still refuses the flag. OpenVault remains the customer path.
---

# DR-0013 - Demo tenant may fall back from the CLI shim to Anthropic Sonnet

## Context and Problem Statement

CLAUDE.md rule 14 and PRODUCT_ROLES say DMS never holds or routes provider
keys; routing lives in OpenVault. `DMS_LLM_DIRECT` was demo hops with no
provider keys, loopback CLI shim only.

The founder, 17 Dec 2026 18:36 SGT: the Claude Code CLI shim (loopback :8091)
stays the primary DMS model path; when it fails, DMS falls back to a direct
Claude API call with Sonnet.

Without a recorded exception, a second-model review treats that hop as a
rule-14 break even when the founder ordered it.

## Decision

1. Customer installs leave `DMS_LLM_DIRECT` unset. OpenVault stays the model
   path. A non-demo `DMS_TENANT_ID` still refuses the flag.
2. Demo tenant only: hops may include
   `https://api.anthropic.com/v1|claude-sonnet-5-5|ANTHROPIC_API_KEY`. The
   named env is read at call time, sent as Bearer, never logged, never in an
   error code, body or reply. The env name is allowlisted to
   `ANTHROPIC_API_KEY`. An `ov_` value is not sent off-box. The host
   allowlist defaults to `api.anthropic.com`.
3. Loopback hops still send no key. The shim process still refuses to start
   if it sees `ANTHROPIC_API_KEY`; the API process may hold it.
4. This does not add a sixth port. Swap: turn the flag off.

## Confirmation

`tests/test_llm_direct_01.py`: Bearer only on the keyed hop; `OPENVAULT_API_KEY`
as `KEY_ENV_NAME` is refused with no HTTP; `ov_` values are not sent off-box;
Anthropic-compat body (temperature / json_schema strict) is adapted on that
hop only; customer tenant still refuses.
