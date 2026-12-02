# FIGURE-DRILL-01 (LANE 10 DMS API)

**Status:** Not PASS. Offline tests only. Cortex contract PR for `figure_drill` / `refusal_evidence` was not found at write time. Not PASS.

PREFLIGHT: MISS. No prior finding for figure-to-rows paging, permalink, or refusal_evidence pass-through.

## What

Flag `DMS_FIGURE_DRILL`, default off, exact digit 1. Off, `POST /v1/chat/drillthrough` is the existing Cortex dump (byte-identical, extra body fields ignored). On, the route pages `{token, figure_ref, offset, limit}`, clips columns to the grant, lists ID-LABEL-01 declared label columns, and mints an HMAC permalink bound to caller, Space, inner token, and expiry. A client `filter` is refused. Envelope `figure_drill` and `refusal_evidence` pass through untouched only when the flag is on and Cortex sent them.

## Not a word rule

No question-text match. No SQL template. No model id. Paging and grant checks only.
