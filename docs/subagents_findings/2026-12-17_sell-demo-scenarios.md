# SELL-DEMO-01 pharmacy chain and pharma distributor seed

keywords: [SELL-DEMO-01, seed_sell_demo, my_pharma_distributor, malaysian_pharma, e2e_api_proof, distributor]
main_idea: "One-command HTTP seed for two fictional MY sell demos (pharmacy chain Seri Medika, distributor Sinar Medisupply). Idempotent by Space name. 8+8 ground-truth questions. e2e --dataset distributor. Not PASS."

PREFLIGHT: PARTIAL. e2e-api-proof (2026-12-13) and demo-company-01 (Harborline) were on file. No prior sell-demo seeder or distributor fixture.

## What shipped

- `scripts/demo/seed_sell_demo.py --api-base URL --scenario pharmacy|distributor|both [--bearer-file PATH] [--studio-base https://studio.netie.ai]`
- Spaces: "Pharmacy chain demo", "Pharma distributor demo". Reuse if the name exists. Never delete.
- Distributor: 3 warehouses, 50k order lines, SQLite + DuckDB + monthly Excel date suffixes.
- `e2e_api_proof.py --dataset pharmacy_demo` and `--dataset distributor` score the business-language set. `--dataset pharma` keeps the technical #1013 questions.
- Studio `/studio?space=<id>&persona=<id>` selects the Space on load. Unknown Space: picker plus a short notice, never an error page.

## Not done

Live `/v1/chat/ask` accuracy on a running DMS was not measured here. Deterministic-test backend would not prove model accuracy.
