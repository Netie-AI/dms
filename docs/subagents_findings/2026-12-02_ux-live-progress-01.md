# UX-LIVE-PROGRESS-01

Keywords: UX-LIVE-PROGRESS-01, AskStages, inFlight, streamOff, create-stages, sessions/progress, ask-breath

Main idea: Ask seeds "Understanding your question" the moment submit happens, even before SSE. A 404, flag-off frame, or EventSource error no longer sets `streamOff` or blanks the wait. Create (surface, app, docs) shows the same ladder while a run is in flight. Create live ticks come from dms#833 `GET /v1/studio/create/sessions/{id}/progress`. This PR does not mint a Create token or ship `GET /live/{token}`. CI Playwright runs `e2e/live-progress.spec.ts` (not skipped). Ask serving, SQL, badges and scorers were not touched. Not PASS.
