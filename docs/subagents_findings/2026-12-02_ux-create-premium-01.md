# UX-CREATE-PREMIUM-01

**Status:** Not PASS. Cursor v1 adapter, Create progress, and Studio preview. No live Cursor call. Armed grade52 not run.

PREFLIGHT: PARTIAL. create-surface-01, create-style-v2, create-app-01, and studio-sell-walk were on file. This pass is the Create generator UX and v1 completeness, not the ask scorer.

## What

`DMS_CREATE` stays default off. `DMS_CREATE_GENERATOR=cursor_api` still posts to `/v1/agents` and follow-ups to `/v1/agents/{id}/runs`. The silent 1s poll now ticks, and a v1 run stream is tried first (`GET /v1/agents/{id}/runs/{runId}/stream`). Artifact list/download is unchanged. `GET /v1/studio/create/sessions/{id}/progress` is Create-only. Studio shows a format picker, ask-breath progress, and a designed app/doc/slides preview using SimpleChart / chartFromRows. Failures are sentences. `DMS_HARNESS_SEC=1` still raises `cursor_direct_refused`. #690 is left alone; `create_surface.py` was not edited.

## Review

Recorded Cursor payloads only. Playwright mocks the Create API. No `CURSOR_API_KEY` in ticks or error copy.

## Not a word rule

No phrase list on the ask path. Create copy maps tokens the API already chose.

## Not PASS

No live Cursor key. Deck-engine governance is #690.
