# Studio animated intro + spotlight tour

**Keywords:** studio, onboarding, pipeline intro, spotlight tour, localStorage, prefers-reduced-motion
**Main idea:** Replace the empty first-run Studio with a CSS/SVG pipeline intro (connect -> ask/verify -> reports) and a spotlight tour on real Studio anchors. UI only. Replay from Guide. Not PASS.

Studio had no first-run walk. ReadyGuide stays flag-on and API-backed. The intro is a client card in `#studio-guide-slot`; the tour is a shell overlay. Dismiss persists `dms-studio-intro-dismissed` / `dms-studio-tour-done`. Reduced motion drops animation. Hidden mobile anchors fall back to a bottom popover.
