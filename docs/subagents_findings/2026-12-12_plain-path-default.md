# DMS_PLAIN_PATH default on

Keywords: DMS_PLAIN_PATH, default on, unverified_join, catalog FK, sample_rows, learned_memory, ask-back, BIRD, #986, #987, #988, #989, #990

Main idea: Product default is the direct AI path. Compact schema only (no raw rows). Catalog foreign keys are measured for rule 16 when the Space has no stored links. Learned SQL reruns live. Thin info asks back. Stacks #986-#990. Live BIRD 98 not remeasured (no key, no Claude spend). Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-02_plain-path-01.md`

## RCA (blocking checks on the old default path)

Baseline from dms#647, BIRD Mini-Dev 98 @ `77fcad37`: default 7/98 EX (7.1%), 3 WRONG; plain model 72/98 (73.5%); merged-but-off plain path 59 to 64%. Median latency 15 to 18 s vs 1.6 s. Gate-cost classes on the default path: qualifier 33, unverified_join 28, fk_intact 11, serving deadline 7.

1. Default off. `packages/executor/dms_executor/plain_path.py` `enabled()` (was exact raw string `1`). Unset sent every new question through rule lanes (qualifier gates 33 of the 98). Fix: on unless digit `0`. Pytest pins `0` at import, in a module autouse (module fixtures ask before function autouse), and per test with its own `MonkeyPatch` so lake teardown is not under a test's patches. Stub 52 and CI pytest shards also pin `0` because they have no model.
2. Empty ontology refuses every 2-table join. `plain_path.py` `_join_reason` called `unverified_join_reason` with `Ontology()` when `load_space_ontology` returned None. `space_ontology.py` `usable_links` (~671) requires `cardinality=="many_to_one"`. `unverified_join_reason` (~1783). That is the 28 unverified_join class: BIRD sqlite files declare FKs the model can see in the schema map, then the gate ignored them. Fix: build objects from PKs and links from declared FKs (`_ontology_from_schema`), measure with `Ontology.verify` on the same connection SQL will run on (`_SqliteDescribe` because `DESCRIBE` is DuckDB-only, `_columns` at `ontology.py` ~841), then the same allowlist. A join with no declared FK still refuses (`test_unverified_join_does_not_run`, guessed `people JOIN notes`).
3. Raw rows in the prefix and a `sample_rows` tool. `_build_map` `<sample_rows>` and `_sample_tool`. The ask is to send a compact map, never raw rows; aggregation stays in SQL. Removed the tag and the tool. Column value samples (3 per column) stay for encoding (rule 12).
4. Learned cache was few-shot only. `exact_action` in `learned_memory.py` ~239 was wired on the AI floor (`ai_floor.py` ~1071) and not on the plain path. Fix: rerun saved SQL live before the tool loop when `DMS_LEARNED_MEMORY=1` and one intent matches. Storage flag stays digit 1.
5. Ask-back only for ungranted tables. Empty result / no SQL / tool cap abstained with no card. Fix: those three (and `identical_sql`) attach a clarify block. `DMS_ASKBACK_CARDS` stays opt-in.

Not weakened: `fk_intact` (verify still measures it; 11 of 98 stay a real gate), figure-in-rows + `list_quantities` fail-closed (#988), contract/invariants, OpenVault routing.

## Remaining failures

- Live BIRD 98 EX after this change: unmeasured here.
- `fk_intact` still refuses a join whose child keys miss the parent.
- `list_quantities` extra hop: a check that errors abstains (`figure_check_unavailable`).
- Qualifier gates return if someone sets `DMS_PLAIN_PATH=0`.
- Stub 52 with product default on and no model is reconfirm=52. CI pins 0.

## Tests

`tests/test_plain_path_01.py`, `tests/test_plain_tools_wire_978.py`. Prompt pack VERSION 3.
