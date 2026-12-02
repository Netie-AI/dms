# UX-ONBOARD-TOUR-01

**Status:** Not PASS. UI vitest and Playwright for the first-run tour passed locally. No serving change, no new flag. Stub 52 was not remeasured. Not PASS.

## What

Studio had no product tour. ReadyGuide is a numbered Getting started block, flag-gated, and easy to miss.

`apps/ui/src/lib/firstRunTour.ts` plus `FirstRunTour` is a 4-step card (5 when ReadyGuide is on in Operate mode): ask, Library/Spaces, Trust, and + New for a doc/deck/app. First visit shows it. Skip writes `dms-first-run-tour=done` so a reload stays quiet. Replay on Chat and Studio opens it again. Starter chips come from existing `suggestions` / `SUGGESTED_QUESTIONS`. Put-in-the-box fills the composer and does not Ask. Cream hrefs stay on Chat, Library, Spaces, Trust. Skip, Back, Next, Put in the box, and Replay use `max-lg:min-h-11` (44px) the same as the rest of this UI stack. Playwright covers 390x844.

## Not a word rule

No ask-path change. No new question list.

## Ceiling

ponytail: step index is a localStorage string. Upgrade: per-user server memory if a tenant wants the tour dismissed across browsers.
