# Action connectors NL110

Keywords: DMS_ACTION_CONNECTORS, action connector, policy gate, spend cap, audit receipt, ov_chat, default-off

Main idea: Generic JSON manifests plus a standalone policy/spend evaluator, human confirm, and append-only SHA-256 audit. The model drafts the payload through `ov_chat.post_chat`. Routes stay unmounted while the flag is not the digit 1. Live HTTP needs a second flag. Do not scrub whole audit records with a "secret" substring matcher: `secret_ref_checked` becomes `redacted`.

Not PASS.
