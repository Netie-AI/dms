# A question that needs a query broke off on Gemini 3

**Keywords:** thought_signature, extra_content, Gemini 3, HTTP 400, openvault_non_retryable, tool_calls, plain_path, ov_chat, SIGNED-CALLS-01
**Main idea:** Gemini 3 signs its tool calls and refuses a conversation in which the signature does not come back. DMS rebuilt the call from id, name and arguments, so the signature was lost.

**Expected:** the model asks for a query, DMS runs it, the model writes the answer.
**Actual (live DMS on the NAS, 27 Dec 2026, OpenVault as the route):** the first turn answered 200, the second 400 `request rejected by upstream (non-retryable)`. Of five plain questions three ended with "I could not reach the AI service just now", two got the fallback text made by code.

**Repro without DMS:** one chat with a tool, then the same chat with the call and its result, both with role `tool`. Without `extra_content.google.thought_signature` beside the call: 400. With the signature that came with it: 200, six times of six, also from another key. With `skip_thought_signature_validator`, the word of Google's own documentation for a call without one: 200.

**Cause class:** a field of a provider that is not known here was dropped without a word on the way back.
**Mend:** `plain_path` keeps what came beside a call and sends it back. `ov_chat` puts the documented word beside a call that has none, because OpenVault picks the model for each turn. When the answer is a 400 it sends the same once more without them: Cerebras refuses a field that it does not know.
**Invariant:** assert what the customer gets. The test asks a question through `run_plain` and checks the text, the rows and the envelope.

**Seen beside it, not DMS code:** the first model of every OpenVault role (`nvidia/nemotron-3-ultra-550b-a55b`) answers 404 `model_unavailable` on all three keys, and a 400 of one model ends the walk, so the paid model after it is never asked.
