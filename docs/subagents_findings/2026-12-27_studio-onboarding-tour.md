# Studio animated intro + spotlight tour

**Keywords:** studio, onboarding, pipeline intro, spotlight tour, localStorage, prefers-reduced-motion
**Main idea:** First-run Studio is an Interactive walkthrough preview (connect -> schema -> ask -> export) plus a spotlight tour on real Studio anchors. Live line is Space name + source count only; no fabricated query rows. UI only. Replay from Guide.

Studio had no first-run walk. ReadyGuide stays flag-on and API-backed. The intro is a client card in `#studio-guide-slot`; the tour is a shell overlay. Dismiss persists `dms-studio-intro-dismissed` only. scrollIntoView runs once per tour step, not on every scroll. Step 1 omits Back so focus lands on Next. Reduced motion drops animation. Hidden mobile anchors fall back to a bottom popover.
