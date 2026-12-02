# ONTO-ALIAS-MODEL-01

**Status:** Not PASS. `tests/test_onto_alias_model_01.py` is in the onto draft run: 42 passed in 9.95s, including the existing #793 alias tests with the flag off. Full suite on the dirty tree: 8 failed, 7662 passed, 146 skipped, 111 xfailed, 4 errors, 2781.05s. Every failure and error was grade52 refusing uncommitted `apps/` or `packages/` (`grade52.py:2521`). After the commit, `tests/test_onto_alias_model_01.py`, `tests/test_onto_alias_01.py`, `tests/test_grade52.py`, `tests/test_grade52_armed.py`, `tests/test_grade52_model_requested.py` and `tests/test_aif_grade_01.py`: 62 passed in 100.77s. Live OpenVault was not called. grade52 was not a score.

## What

`DMS_ONTO_MODEL_ALIASES` defaults off. Only the exact digit 1 turns it on. `true`, `yes`, `on`, ` 1`, `1 ` and `01` stay off.

Off, `onto_propose._alias_names` is unchanged: label slug, `main_` / `public_` landing-prefix strip, then an English singular (`ies` to `y`, else drop a final `s`). A recorded reply that also lists aliases is ignored. `status` still becomes `statu`, and `análisis` still becomes `análisi`.

On, the draft call uses `OntologyDraftWithAliases` and appends `ALIASES_PROMPT`. Grain aliases are that reply's `aliases` plus the same landing-prefix strip. The English singular does not run. `statuses`, `analisis` and `pesanan` come from the recorded reply. `statu` and `análisi` are not stored. `main_orders` is stored as `orders`. A name two objects claim is still `ambiguous_alias`. Items stay proposed until `approve_version`.

The flag-off schema class stays `OntologyDraft`, so a flag-off prompt is still `SYSTEM_PROMPT` and `vendor_sha` stays `onto-propose-02/v1`.

## Ceiling

ponytail: a model alias that is not one token (space, a dot, or longer than 64) is dropped, not rewritten. The upgrade is a second draft turn that asks again, not a spelling rule.
