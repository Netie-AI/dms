# Accuracy levers on the AI floor

PREFLIGHT: PARTIAL. SQL-vote agreement is on file. Value match (#596) and feedback (#604) are open drafts, not merged.

`DMS_SELF_CONSISTENCY`, `DMS_VALUE_LINK`, and `DMS_LEARNED_MEMORY` are off unless the value is the digit 1. They run inside `run_floor`. Off, the floor loop is the same harness.

Self-consistency samples three diverse prompts only after a sanity miss or `ambiguous: true`. Temperature is on the catalog and stripped before the Insights POST, because Cortex 422s an unknown field. A majority is the SQL-vote bar. No majority clarifies. `SELECT 3` does not agree.

Value link profiles distinct text and numeric ranges once per database file and calls PR #596 `match_prompt`. The block is `<values>`. Person columns are not profiled.

Learned memory stores SQL only when the confirmer is the asker and the question plus intent match the governed answer. A Yes on a generic reading stores nothing. Retrieval is `<examples>`. An exact question is re-executed. Stored rows are not kept.

Scripted delta (`scripts/verify/accuracy_levers_delta.py`): control wrong, each lever correct, generic Yes refused. Not a live Claude call.

Stub 52 on `8f879aa` with every lever flag unset: correct=43 wrong=0 reconfirm=5 ai=0 rule=43. Same split as the floor. Not PASS.

Fix round 2026-11-30, on main's `run_floor` (stacked on #660 and #662). The levers were written against the old floor and are re-applied onto the run_sql harness. The temperature sentence above no longer holds: no compute applies one, so the vote sends prompts only and the envelope stamps `n`, `ran`, and `agreed` (`test_vote_catalog_carries_no_temperature_or_model`). A disagreeing vote abstains; the clarify card it returned was never stored, so a pick would 404, and its readings could be the placeholder "reading 1" (`test_disagreement_abstains_instead_of_serving`). A vote that ran nothing keeps the floor's repair (`test_vote_that_ran_nothing_keeps_the_floor_repair`). Two memory intents no longer return placeholder readings; both reach the model as examples (`test_two_intents_clarify_and_fix_reruns`). Value link read dob and salary ranges and cached the profile by file only, so a narrower Space saw a wider Space's values (`test_value_link_reads_no_personal_range`, `test_value_link_injects_real_values_and_caches`). A Fix is bound to its Space and masked. `value_match.py` is a copy of the open #596 module; whichever lands second resolves an add/add conflict.
