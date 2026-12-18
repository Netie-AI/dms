# studio-workflows-nl110

Keywords: DMS_STUDIO_WORKFLOWS, ForecastActionPanel, action cards, board deck, NL-110, grounding, DMS_LLM_DIRECT
Main idea: Default-off Studio workflows harness (`DMS_STUDIO_WORKFLOWS=1`) adds `GET /v1/studio/workflows/status`, `POST /v1/studio/workflows/recommend` (pure-AI action cards grounded in verified rows via existing `ov_chat.post_chat` / `DMS_LLM_DIRECT`), and `POST /v1/studio/create/docs/runs` (one-click deck through `create_docs.harness` without editing that file). Empty evidence abstains. No domain hardcoding. UI self-gates in `ForecastActionPanel`. Not PASS.

PREFLIGHT: PARTIAL. ml-studio-01, llm-direct-01, create-surface-01, ux-live-progress-01 on file. No prior finding for studio-workflows action cards.
