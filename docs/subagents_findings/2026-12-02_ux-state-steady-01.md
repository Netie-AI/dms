# UX-STATE-STEADY-01

**Status:** Not PASS. UI vitest for the chip, AsyncBoundary, library tree notice, Space list merge, and Spaces P0s. Playwright `e2e/state-steady.spec.ts` against a mocked API. No serving change. Stub 52 not remeasured.

PREFLIGHT: PARTIAL. studio-sell-walk and UX-TRUST-01 were on file. No prior finding for scope-chip null count or library Loading flash.

## What

The scope chip treated a missing source count as 0. A Library (and other list) reload replaced the last render with Loading. A later Space fetch could insert a row the user did not create.

`scopeChipLabel` now prints `… sources` until a settled load. `0 sources` is only the count 0. AppContext keeps the last settled `/library/sources` count per Space. AsyncBoundary can keep children (`keepLast`) and useAsync keeps the last payload on reload and across a route remount. Library keeps the last tree (in-page refetch and a module cache on remount). Space list adopt/poll/refresh is `applyFetchedSpaces`: a background fetch updates rows already shown and does not insert.

## Review

A null or undefined count must not match `0 sources`. A refetch with `keepLast` still contains the previous list. A failed refetch is the error only: last rows are not shown as current (`keepLast` does not paint children under `ErrorCopy`; Library hides `TreeRows` when `err` is set). A poll list that gains Harmoni does not add that row. Create still appends. One failed sources lookup still shows both Space names.

## Not a word rule

No question-text match. No new flag. No model id. Not PASS.
