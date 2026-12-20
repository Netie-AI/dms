# Deck engine variety + in-repo local HTTP engine (NL108)

**Keywords:** deck_engine, layout_variety, spec_issues, DECK_ENGINE_URL, python-pptx, ASGITransport
**Main idea:** `spec_issues` now rejects repetitive content layouts on decks of four or more slides. An in-repo FastAPI service implements the four-route `DECK_ENGINE_URL` contract with no model and no keys; compose picks layouts from data shape and copies every figure from evidence.

## What
- Variety gate in `packages/core/dms_core/deck_design.py`: consecutive repeat, overuse (>2 on <=12 slides), low variety (<4 distinct layouts when there are >=5 content slides). Cover/closing excluded. 1-3 slide fixtures skip it.
- Design-turn `_RULES` tell the model to map message type to layout ids and never repeat consecutively.
- `packages/core/dms_core/deck_engine_local.py` + `scripts/run_deck_engine.py`: GET /skills, POST /compose, POST /check, POST /render. Native `CategoryChartData` charts. Flag stays off.

## Not
- No warehouse or domain templates in `packages/` or `apps/`.
- Did not touch `create_app_run.py` or `create_generator.py`.
- `DMS_CREATE_DECK_ENGINE` still exact digit 1 plus URL.

Not PASS. Live OpenVault design turn unmeasured.
