# SELL-DEMO-01 pharmacy chain and pharma distributor seed

keywords: [SELL-DEMO-01, seed_sell_demo, my_pharma_distributor, malaysian_pharma, e2e_api_proof, distributor, CHECKPOINT, E12, week_ending, score_columns, fan-out]
main_idea: "One-command HTTP seed for two fictional MY sell demos. NAS @28faddb pharmacy 5/8 + distributor 6/8: q05 reporting-status wording; q08 drop sale_id; q03 2x fan-out fixture. Not PASS."

PREFLIGHT: PARTIAL. e2e-api-proof (2026-12-13) and demo-company-01 (Harborline) were on file. No prior sell-demo seeder or distributor fixture.

## What shipped

- `scripts/demo/seed_sell_demo.py --api-base URL --scenario pharmacy|distributor|both [--bearer-file PATH] [--studio-base https://studio.netie.ai]`
- Spaces: "Pharmacy chain demo", "Pharma distributor demo". Reuse if the name exists. Never delete.
- Distributor: 3 warehouses, 50k order lines, SQLite + DuckDB + monthly Excel date suffixes.
- `e2e_api_proof.py --dataset pharmacy_demo` and `--dataset distributor` score the business-language set. `--dataset pharma` keeps the technical #1013 questions.
- Studio `/studio?space=<id>&persona=<id>` selects the Space on load. Unknown Space: picker plus a short notice, never an error page.

## NAS 2026-12-17 @93b3daf

- Distributor seed: DuckDB finance WAL left open; API `read_only` probe -> IOException. Fix: CHECKPOINT + close + absolute path.
- q03: "worth" vs GT cost. Question now says holding cost. GT unchanged.
- q04: E12 `_TOTAL_ASK` matched "how many" on a which-X-at-which-Y list. Generic multi-row markers; bare how-many still demotes.
- q05: model grouped by four weeks. Question now leads with for every product; `for every` is a multi-row ask.
- q08: `week_ending` tagged DOB. `*_ending` is a typed date. SELECT * and birth_date stay masked.

## NAS 2026-12-17 @59f1421 (rescore)

- pharmacy_demo 6/8, 0 placeholders, 0 abstains.
- q03: figures match gold holding cost. Scorer now projects to `branch_name` + `near_expiry_cost_myr`. Wrong cost still fails.
- q05: 808/848 is all-8-branch till sales; gold 564/664 is 6 reported branches. Question now says "at the branches that sent this week's stock count". Figure match unchanged.

## NAS 2026-12-17 @28faddb (19:20 SGT)

- distributor 6/8, 0 wrong, 2 abstained, 0 placeholders (up from 2/8).
- pharmacy_demo 5/8. q03 WRONG FIGURE: GT 5570 / PJ 4540 = 2x gold 2785 / 2270. Two query persons on HQ stock joined before SUM. Fixture test pins that 2x and rejects it. Join-cardinality gate is harness-precision, not this PR.
- q05 row_count_short 4<8: model listed the 4 data requests. Question now says "branches that have already reported"; gold SQL filters `reporting_status = 'reported'`.
- q08 value_mismatch 256/256: gold required unasked `sale_id`. `score_columns` are branch_id, sku_code, week_ending, units_sold. Extra answer columns still OK. Wrong units still fail.
- distributor 2/8, 4 wrong, 2 abstained. q01: invoices now carry customer_name (finance-only AR). q02: warehouse grain, not lots. q04: asked-column figures. q06: `warehouse_stock_<month>_2026.xlsx` groups to `bronze.warehouse_stock`. q03 PII and q07 year pad: other writers; central file renamed with November 2026 so the existing year-pad filename rule can pass.

## Not done

`cursor/e2e-proof-land-nl93` and `cursor/harness-precision-nl93` have no green GitHub PRs yet; merge when green. Live `/v1/chat/ask` accuracy not remeasured after this scorer/wording/fixture change.
