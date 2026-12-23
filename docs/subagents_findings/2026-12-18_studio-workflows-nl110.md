# studio-workflows-nl110

Keywords: DMS_STUDIO_WORKFLOWS, ForecastActionPanel, action cards, board deck, NL-110, grounding, DMS_LLM_DIRECT, run_gated_sql, data verify
Main idea: Default-off Studio workflows harness (`DMS_STUDIO_WORKFLOWS=1`) adds recommend + one-click deck. Figures bind to grant-checked executed Space rows via `wiring.run_gated_sql` (not caller rows/summary/SQL literals). That runner also runs rule 16 (`replay_join_reason`) so a fan-out join cannot become a card figure. Deck Data Verify re-runs SQL and drops ungrounded action cards before PPTX/PDF/Web. Generate uses the Create caller OpenVault key, not `ov_direct`. UI verified badge requires executed rows. Empty, ungranted, or unverified-join SQL abstains. No domain hardcoding. Not PASS.

PREFLIGHT: PARTIAL. ml-studio-01, llm-direct-01, create-surface-01, ux-live-progress-01 on file. Review DISAGREE on #1045: client evidence was trusted; deck skipped figure check.
