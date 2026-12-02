# NL-67a floor cache layout

Keywords: NL-67a, cache_control, ephemeral, prompt caching, ai_floor_direct, ai_floor, floor_cache, ov_chat, InsightsAskIn, bake-off

PREFLIGHT: PARTIAL. ai_floor.py already split a static prefix and left a hidden `floor_cache` key that Insights never posted. MISS for explicit `cache_control` on OV messages.

Main idea: DMS is a caller of OpenVault, not a router. Direct floor and sell-profile send `cache_control: {"type": "ephemeral"}` on the last stable block (schema / role+schema+ontology+tools). Question, date, attempts, and retrieved examples sit after that mark. InsightsAskIn (ask, consumer, generate, intent, question, session_id, space_id, plus schema_context) has no parts or system field; an extra key is 422 `unknown_request_fields`, so the Insights question stays the concatenated prefix and `sql_vote_messages` is stripped. Bake-off `evals/heldout/arms.py` lives on `cursor/harness-bakeoff-rca-2daa` (#834), not main: `sort_keys` puts `question` before `schema`; the shop pack is about 60 schema tokens, under the 512-token cache minimum. Frozen-60 is the real hit-rate check after OpenVault PR 1 is on the box. Stub 52 flag-off path is unchanged. Live two-call cache check is OpenVault, not this repo. Not PASS.
