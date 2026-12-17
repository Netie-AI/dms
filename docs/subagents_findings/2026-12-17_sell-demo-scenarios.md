# SELL-DEMO-01 pharmacy chain and pharma distributor seed

keywords: [SELL-DEMO-01, seed_sell_demo, my_pharma_distributor, malaysian_pharma, e2e_api_proof, distributor, CHECKPOINT, E12, week_ending]
main_idea: "One-command HTTP seed for two fictional MY sell demos. NAS @93b3daf: DuckDB CHECKPOINT so read_only probe works; E12 list-ask; week_ending typed date; q03 holding cost. Not PASS."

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

## Not done

Live `/v1/chat/ask` accuracy on a running DMS was not remeasured here. `cursor/e2e-proof-land-nl93` has no GitHub PR yet; merge when that draft is green.
