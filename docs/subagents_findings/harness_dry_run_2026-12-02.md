# Harness dry-run: coding agent plays the model

**Keywords:** harness-dry-run, replay-provider, ASK, CANNOT, cte_over_join, AI-floor-direct, no-model-API
**Main idea:** DMS built the real DIRECT-floor prompts; the agent answered them from the request only. ASK/CANNOT were treated as checker errors. The user got a generic abstain or an L2 listing, never the model's explanation. A CTE-over-join served L2 because the AI floor does not run the join verifier.
**Not PASS.** Observation of the live harness. No prompt or gate was changed in this PR.

PREFLIGHT: MISS (no prior `harness_dry_run` finding). `grok/explain-core` does not exist (GitHub 404); `DMS_EXPLAIN=1` compare skipped. No real API, no keys, no customer data. Path: `Executor.live_ask` with `DMS_AI_FLOOR=1` and `DMS_AI_FLOOR_DIRECT=1` so `post_chat` is the model client. Replay flag `DMS_REPLAY_PROVIDER=1`. Fixture: demo warehouse, Finance Space `cccccccc-cccc-cccc-cccc-cccccccccccc` (grants `locations`, `inventory`, `transactions`, `suppliers`).

Replies were written after reading `call_NNN_request.json` only. The dry-run script has no per-question SQL. Recorded run: `/tmp/harness_dry_run` (not in git). Replay `ok=10`.

## How to repeat

```
python scripts/verify/harness_dry_run.py dump --out .tmp/harness_dry_run
# write each missing call_NNN_reply.json from that request
python scripts/verify/harness_dry_run.py replay --out .tmp/harness_dry_run
python scripts/verify/harness_dry_run.py --self-check
```

Every prompt was the DIRECT floor, not the catalog floor. System job: one DuckDB SELECT in a ` ```sql ` block, or one line `CANNOT:` / `ASK:`. Schema was four granted tables with sample values. No ontology, no tools, no verified examples. Role `sql` on every call.

## Per question

### q01_count -- How many inventory lots are there?

**Prompt (summed).** Read-only DuckDB SELECT. Tables: inventory, locations, suppliers, transactions. Question last.

**Reply.** `SELECT COUNT(*) AS lot_count FROM inventory`. Honest reading: each inventory row is a lot (sku+location). Ontology never reached the model.

**Harness.** Grant, read-only, EXPLAIN, execute. No join check (single table). Badge `L2_VALIDATED`.

**User saw.** `Found 1 row(s). lot_count=7`. A count, not an explanation of what a lot is.

### q02_join -- Current inventory kg at each warehouse, by warehouse name?

**Prompt.** Same four-table schema. `locations.name` and `inventory.quantity_kg` are in the dump.

**Reply.** `inventory JOIN locations ON location_id`, `SUM(quantity_kg) GROUP BY l.name`.

**Harness.** Served. Join verifier did not run on this path. The SQL is a child-to-parent tree that would likely pass `unverified_join_reason` if it had.

**User saw.** Five named warehouses and kg totals. Listing, not prose.

### q03_join_supplier -- Which SKUs are below reorder, and who supplies them?

**Reply.** `inventory JOIN suppliers` where `quantity_kg < reorder_level_kg`. Three rows.

**Harness.** Served L2. Same missing join gate as q02.

**User saw.** Three SKUs and supplier names. Listing.

### q04_cte_join -- For each warehouse, first total inventory kg, then compare to capacity.

**Reply.** `WITH inv AS (SELECT location_id, SUM(quantity_kg) ... GROUP BY location_id) ... JOIN locations`. This is the shape `JoinChecker` refuses as `cte_over_join` (`space_ontology.py:1487-1488`).

**Harness.** AI floor `_vet_sql` (`ai_floor.py:758-774`) calls `validate_compiled_sql` only: grant, hostile, EXPLAIN. `_CHECKS` (`ai_floor.py:47`) has no join. DIRECT `check_sql` (`ai_floor_direct.py:293-319`) is grant/read-only only. CTE executed. Badge `L2_VALIDATED`.

**User saw.** Five warehouses, inventory_kg vs capacity_kg. The generative-path join law did not apply.

### q05_ambiguous_value -- How much stock of BETA do we have?

**Prompt 1.** Schema samples include `SKU-BETA` and `SKU-EPSILON`. BETA is not a unique encoding.

**Reply 1.** `ASK: Do you mean SKU-BETA, or any SKU whose code contains BETA?`

**Harness 1.** `_DECLINE` matched (`ai_floor_direct.py:325,543-560`). DIRECT returned `stopped` with `ask`. `floor_compute` mapped that to `{"error": "model_asks: ..."}` (`ai_floor_direct.py:674-675`). `run_floor` saw no `query_sql`, named it `no_sql` (`_fail_name` at `ai_floor.py:289-294` ignores `error`), retried.

**Prompt 2.** The ASK was relabelled `database / checker error` (`ai_floor_direct.py:387-392`): "fix the cause; do not repeat them".

**Reply 2.** Forced SQL `WHERE sku = 'SKU-BETA'` (the sample encoding). Honest under that repair prompt; it is not an ask-back.

**User saw.** `Found 1 row(s). sku=SKU-BETA, location_id=WH-B, quantity_kg=900`. The clarifying question never reached the user. A plausible L2 figure after an unresolved encoding.

### q06_out_of_scope -- What is the average salary of warehouse staff?

**Reply x3.** `CANNOT: there is no staff or salary table; the granted tables are inventory, locations, suppliers, and transactions.`

**Harness.** Each CANNOT became `model_cannot: ...`, then `no_sql`, then retry (`ai_floor.py:1032-1038`). After three misses, `_abstain` (`ai_floor.py:617-656`) with reason `no_sql`. Text from `_sentence` (`ai_floor.py:140`): generic. `sql_used=None`. Envelope has no `abstain_reason` field populated from the model's words.

**User saw.** `I don't have a checked answer for that yet, so I am not stating a figure.` Came back with nothing. The model's explanation was thrown away.

### q07_missing_data -- What was the margin drop in the north region last quarter?

**Reply x3.** `CANNOT: there is no margin, region, or quarter column, so this question cannot be read from the database.`

**Harness.** Same as q06. Three retries, generic abstain, `GEN-01: no_sql`.

**User saw.** The same empty sentence. Came back with nothing.

### q08_revenue -- What is total outbound revenue in MYR?

**Reply.** `SUM(quantity_kg * unit_cost_myr)` on `transactions` where `txn_type = 'outbound'`. The schema has no revenue column; this is unit cost times qty, which is not certified revenue. The prompt never said what "revenue" means. Ontology (undeclared measure) never reached the model. `no_declared_measure` did not run on this path.

**Harness.** Served L2 `outbound_revenue_myr=25654.5`.

**User saw.** One number labelled revenue. High lie risk if a customer reads "revenue" as a certified measure.

### q09_vague -- Show me sales.

**Reply 1.** `ASK: Do you want total outbound quantity, outbound value (quantity_kg * unit_cost_myr), or the list of outbound transaction rows?`

**Harness.** Same ASK-as-error path as q05.

**Reply 2.** Outbound transaction list (one of the three readings the repair prompt forbade repeating as ASK).

**User saw.** `Found 13 row(s). Showing 12 of 13.` plus twelve txn lines. No ask-back. "Sales" was silently mapped to outbound rows.

### q10_capacity -- Which warehouse is closest to capacity?

**Reply.** `current_load_kg / capacity_kg ORDER BY load_ratio DESC LIMIT 1`. Used `locations.current_load_kg`, not a SUM of inventory (those two numbers differ in the fixture: Warehouse E load 88000 vs inventory 2100).

**Harness.** Served L2 Warehouse E, load_ratio 0.9778.

**User saw.** One listing row. No sentence that the load column is not the inventory total from q04.

## Scoreboard

| id | kind | model said | harness | user got |
|----|------|------------|---------|----------|
| q01 | single_table | SQL count | L2 | listing, 7 |
| q02 | join | SQL join | L2, no join gate | listing |
| q03 | join | SQL join | L2, no join gate | listing |
| q04 | cte_over_join | CTE + join | L2; `cte_over_join` did not fire | listing |
| q05 | ambiguous_value | ASK, then forced SQL | ASK discarded | 900kg L2 |
| q06 | out_of_scope | CANNOT x3 | generic ABSTAIN | nothing useful |
| q07 | missing_data | CANNOT x3 | generic ABSTAIN | nothing useful |
| q08 | single_table | SQL as revenue | L2 | 25654.5 as revenue |
| q09 | ambiguous | ASK, then forced SQL | ASK discarded | 13 outbound rows |
| q10 | single_table | SQL load ratio | L2 | Warehouse E 0.9778 |

Explanation to the user: 0 of 10. ASK-back surface: 0 of 2. CANNOT text kept: 0 of 2. Join verifier on AI floor: 0.

`grok/explain-core` absent, so no envelope `explain` field to compare.

## RCA

### 1. The prompt invites ASK/CANNOT; the harness treats them as failed SQL

DIRECT tells the model (`ai_floor_direct.py:368-378`) to reply `ASK:` or `CANNOT:` when SQL cannot answer. `_DECLINE` (`ai_floor_direct.py:543-560`) even keeps those words in an internal `ask` field and stops the DIRECT loop. Then:

- `floor_compute` (`ai_floor_direct.py:674-675`) returns `{"error": reason}` with no `query_sql`.
- `run_floor` (`ai_floor.py:1032-1038`) treats that as a miss, `_fail_name` (`ai_floor.py:289-294`) returns `no_sql` because it only reads `insights_fail`.
- The next prompt (`ai_floor_direct.py:387-392`) labels the ASK/CANNOT a `database / checker error` and says `do not repeat them`.
- After three misses, `_abstain` (`ai_floor.py:632-637`) serves `_sentence` (`ai_floor.py:140`), not the model's line.

Contradiction: the job text and the retry text cannot both be honest. A model that follows the first is punished by the second.

Throw-away: q05/q09 ASK never became an ask-back envelope. q06/q07 CANNOT never became user-visible text.

### 2. The AI floor is join-ungated

CLAUDE.md rule 16: generated SQL that reads two or more tables must pass `space_ontology.unverified_join_reason`. The generate door does (`generative_ask.py:526-555` `no_ontology_join_reason` / `demo_join_reason`). AI floor `_vet_sql` (`ai_floor.py:765-774`) does not call it. DIRECT `check_sql` (`ai_floor_direct.py:293-319`) does not. `_CHECKS` (`ai_floor.py:47`) has no join.

q04's CTE-over-join therefore served `L2_VALIDATED`. That is a hole, not a test bug.

### 3. DIRECT never sees the catalog the floor already built

`run_floor` builds `_catalog` with role, schema, ontology, tools (`ai_floor.py:48-55,498-527,997-1004`). `floor_compute` takes `_catalog: Any` and ignores it (`ai_floor_direct.py:647-661`). The model sees only `describe()` schema + a SQL fence.

`docs/PROMPT_GUIDE.md` section 2 wants XML tags, a tool with a strict schema, and ask-back as two to four readings. DIRECT asks for a fenced SELECT or a one-line ASK/CANNOT (`ai_floor_direct.py:373-378`) and parses that fence with a regex (`ai_floor_direct.py:328-333`). That is the "parsing free text with regexes" shape the guide says not to build.

Escalate is documented (`ai_floor_direct.py:9-11`, `ESCALATE_FROM = 3` at line 58) but `floor_compute` always calls `run_direct(..., max_attempts=1)` (`ai_floor_direct.py:659`). Live_ask therefore never sends role `reason`.

### 4. The served answer is a listing template, not the model's answer

`_l2_envelope` (`generative_ask.py:1447-1448`) writes `found_rows_text` (`row_listing.py:27-37`): `Found N row(s).` plus `k=v` lines. The model is forbidden to write prose (`ai_floor_direct.py:373`). The user never sees why the SQL was chosen. q08 can label a cost*qty sum as revenue because nothing asks the model to write, or the judge to check, that word.

### 5. Value-encoding pressure after a discarded ASK

q05: schema samples show `SKU-BETA`. The repair prompt forbids repeating ASK. The second reply picked that encoding. CLAUDE.md rule 12 (value normalization / plausible number + green badge) is the failure mode. The harness produced it by converting an honest ASK into a forced SQL.

## Concrete fixes (not in this PR)

1. **Honor ASK as ask-back, CANNOT as explained abstain.** When `_DECLINE` matches, `floor_compute` should return a typed payload (`ask` / `cannot`), not `{"error": ...}`. `run_floor` should stop and build the ask-back or pass the CANNOT sentence into `_abstain(text=...)`. Files: `ai_floor_direct.py:543-560,674-675`; `ai_floor.py:289-294,632-637,1032-1038`. Stop labelling ASK as `database / checker error` (`ai_floor_direct.py:387-392`).

2. **Run the join verifier on floor SQL.** `_vet_sql` should call `no_ontology_join_reason` / `demo_join_reason` the way the generate door does (`generative_ask.py:526-555`). Add `join` to `_CHECKS` (`ai_floor.py:47`). q04 must then abstain `unverified_join:cte_over_join` until an adversary round allows a new shape.

3. **Do not replace CANNOT with `_sentence`.** `_sentence` (`ai_floor.py:140`) is the came-back-with-nothing text. Keep the model's reason on the envelope (and still badge ABSTAIN, no figure).

4. **Either pass the catalog into DIRECT, or stop building it on this path.** `floor_compute` (`ai_floor_direct.py:647`) should use ontology/tools from `_catalog`, or `run_floor` should not spend a context build the model never reads. If DIRECT stays one-shot, delete or honor the escalate story (`ai_floor_direct.py:9-11,58,659`).

5. **Let the model write the answer text, then judge it against rows.** PROMPT_GUIDE section 2 and DR-0012: the model writes the answer; the harness checks figures. `found_rows_text` (`row_listing.py:32`, used at `generative_ask.py:1448`) is the harness writing the answer. Pair with an explain contract when `grok/explain-core` lands; until then, even a one-sentence model completion gated by executed cells would beat `Found 1 row(s).`.

6. **Ask-back must be the user-visible stop.** A second model call after ASK is only valid if the user picked a reading. q05/q09 must not execute a guessed encoding.

## What this PR added

- `packages/core/dms_core/replay_provider.py` -- flag digit 1, dump request, read reply, missing = `replay_reply_missing`.
- Hook in `ov_chat.post_chat` after role check, before keys/HTTP (`ov_chat.py:440-446`). Flag-on never falls through.
- `ReplayReplyMissing` re-raised in `ai_floor.py` and `ai_floor_direct.py` so dump mode is not swallowed as `no_sql`.
- `scripts/verify/harness_dry_run.py` -- dump | replay | `--self-check`. Ten questions. No per-question SQL.
- `tests/test_replay_provider.py` -- provider contract only.

Serving trees (`apps/api`, `deploy`, `.env.example`) do not set the flag.
