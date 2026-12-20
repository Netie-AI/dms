# DMS-SEMANTIC-DRAFT-01

**Status:** Not PASS. `tests/test_semantic_draft_01.py` plus `tests/test_onto_autodraft_01.py` and `tests/invariants/test_auto_onto_proposed_only.py`: 19 passed. Live OpenVault was not called. Connect-v2 engines were not run. Not PASS.

## What

`DMS_SEMANTIC_DRAFT` defaults off. Only the exact digit `1` turns it on. `true`, `yes`, `on` and ` 1` stay off. `DMS_AUTO_ONTO` stays default off.

On, a Studio upload, a SQL-source land, or a connect-v2 `fire_auto_onto` queues the existing auto-onto job. The job stores a richer proposed layer: table and column descriptions, synonyms, unverified join candidates from measured inclusion, starter measures that parse and execute to one finite number, and starter notes (grain, date from SQL types). Structural fallback proposes `COUNT(*)` per table only. SUM and units come from the ontology model, then `_check_measure`. No English amount-token list. When the ontology role is unreachable, a structural draft from names, types and keys still stores `proposed` items with provenance `structural`. PII-classified columns never put sampled values into descriptions, synonyms or notes.

Off, `after_landing` returns None, connect does not queue a job, and `GET /v1/ontology/data/jobs` stays 404 `auto_onto_off`. Served ontology is still `Ontology.from_store` of approved items only.

## Audit (connect path on main `49243f3a`)

- Upload and SQL-source land call `auto_onto.after_landing` when `DMS_AUTO_ONTO=1`. Object payload `attributes` is always `[]`.
- Connect-v2 writes `dms.connect_onto_jobs` status `requested` and calls `connectors.fire_auto_onto`. Production never registers the hook, so connect does not draft.

## Ceiling

ponytail: structural keys are one unique non-null column. Composite keys stay for the model draft or the steward. Upgrade: measure unique column tuples.
