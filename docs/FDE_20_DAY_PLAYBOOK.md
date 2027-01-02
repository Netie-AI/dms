# 20-day FDE customer deployment kit

Audience: a Netie forward-deployed engineer (FDE) landing DMS at a customer
over 20 working days. This page is the calendar and the CLI for the go-live
readiness harness. Who may do what is still [docs/fde/README.md](fde/README.md).
Step detail for connect, ontology and handover is [docs/fde/RUNBOOK.md](fde/RUNBOOK.md).
Install is [DEPLOY.md](DEPLOY.md). Upgrade and rollback is [fde/UPGRADE.md](fde/UPGRADE.md).

This kit does not replace `scripts/fde/**`. Those field kits stay the
survey / connect / scan / budget / upgrade commands. This package walks the
longer engagement and writes one go-live report.

Flag: `DMS_FDE_DEPLOY_KIT`. Default off. Only the digit `1` turns it on.
Unset, `true`, `yes`, `01`, and `0` refuse the CLI with `fde_deploy_kit_disabled`
(exit 2) and write nothing.

## What you are building

DMS is a governed harness. The model writes the SQL and the answer. The FDE
builds context: granted tables, an approved ontology, steward definitions,
verified examples, and a held-out pack with WRONG = 0.

The customer's dedicated Grok Bot agent, taught by Netie Lead, installs and operates its DMS.
The Claude Duet builds DMS: one Claude Code session builds and another reviews, both pinned
to `claude-opus-5-6` with no fallback. See [fde/README.md](fde/README.md).

House rules (same as the existing FDE docs):

- WRONG = 0. A confident wrong number blocks go-live.
- Build context, never answers. No keyword or phrase rule, no per-question
  SQL template, no special case for this customer.
- The customer's steward approves. The FDE drafts.
- Never print a secret, a token, or a connection string.
- Flags default off. Record every flag you turn on.

## CLI

This lane is CLI only. It does not mount a FastAPI router and it does not
edit `apps/api/dms_api/app.py`. There is no mount snippet.

```
DMS_FDE_DEPLOY_KIT=1 python -m dms_core.fde_kit run \
  --engagement engagement.yaml --out out/

DMS_FDE_DEPLOY_KIT=1 python -m dms_core.fde_kit run \
  --engagement engagement.yaml --out out/ --stage inventory

DMS_FDE_DEPLOY_KIT=1 python -m dms_core.fde_kit report --out out/
```

`--stage` is one of `inventory`, `profile`, `readiness`, `drill`, `report`.
Omit it to run all five in order.

Exit codes: `0` ok, `2` flag off, `3` input invalid, `4` a stage failed or
blocked.

## 20-day calendar (default)

Override per engagement with a `calendar` list in `engagement.yaml`.

| Days | Stage | Done when |
|---|---|---|
| 1-2 | inventory | every source (SQL, files, and later DynamoDB, MongoDB, Salesforce, REST) is listed with a catalog and a credential *ref* |
| 3-5 | profile | per-entity counts, nulls, distincts, duplicate keys, type consistency; PII candidates flagged by the model with reasons |
| 6-9 | readiness | ontology proposal, steward review recorded, coverage and unresolved links listed |
| 10-12 | readiness | held-out test-suite file: WRONG = 0 |
| 13-15 | report inputs | insights, generated app and deck checks against verified results |
| 16-17 | drill | dry-run and rollback in a sandbox; rollback restored the snapshot hash |
| 18-19 | report inputs | customer UAT, fixes to context (descriptions, definitions, examples) |
| 20 | report | go-live readiness report; a named human signs |

## Stages

1. **inventory.** Read YAML or JSON. Output per-source status. If
   `dms_core.universal_connectors` is installed it is imported lazily.
   Otherwise catalogs are JSON files in UniversalSourceCatalog form
   (`schema: netie.universal_source_catalog/1`, `entities` with columns,
   types, row estimates). Credentials stay refs (`ov://...` or `password_env`).
2. **profile.** Structural stats from the catalog and an optional stats file.
   PII candidates come from the AI harness only. Raw rows are not sent unless
   `opt_in_rows: true`.
3. **readiness.** Coverage, unresolved links, steward approvals, test-suite
   counts (`pass` / `wrong` / `abstain`). Does not import
   `dms_core.onto_readiness`. If that lane wrote a JSON report, point
   `readiness.onto_readiness_report` at it. WRONG > 0 blocks.
4. **drill.** Accept drill result JSON, or call `dms_core.writeback` lazily
   against a sandbox target when that module exists. Pass only if rollback
   restored the snapshot hash.
5. **report.** Markdown + JSON: stage status, blockers, evidence hashes, AI
   judgements with provider provenance, steward sign-offs, go / no-go.
   The recommendation is advisory. A named human signs.

## AI harness

Meaning (PII, readiness prose, go/no-go reasons) is a model call. Before the run,
the operator selects one route and one model in the `ai` section of `engagement.yaml`:

- `openvault`: OpenVault (`post_chat` default `ov_` path; OpenVault owns the key)
- `shim`: NAS Claude Code shim (`dms_core.ov_chat` local CLI shim, loopback, no key)
- `cursor_shim`: Cursor shim (loopback, no key)

The kit calls only the selected route and asks for the selected full model name.
The reply must report that exact served model. If no model or route is selected,
the call fails, the served model differs, or the reply names no model, the CLI exits 4.
There is no fallback to another model, route or keyword rule. Changing the model or
route is an operator action before a new run.

If the engagement omits `ai.model`, the existing `DMS_MODEL_PIN_FILE` supplies it.
If both are set they must agree. The pin file's `last_good` is never used here.

DMS never reads `ANTHROPIC_API_KEY` or any other provider key.

Every result records `provider`, `model` (the served model), `hop`
(`shim` | `claude_api` | `cursor_shim`), `fallback_used` (always false),
`prompt_sha256`, `response_sha256`, `latency_ms`.

Offline tests inject `FakeHarness`. Live hops are not used in CI.

## Engagement file

Start from `scripts/fde/templates/engagement.yaml` and add catalog paths.
Never put a password in the file. Use `password_env` or `credential_ref`.

```yaml
schema: netie.fde.engagement/1
name: acme
steward: Ada Steward
ai:
  route: openvault
  model: "<full model name selected by the operator>"
sources:
  - name: orders_db
    kind: sql
    credential_ref: ov://creds/orders-ro
    catalog: catalogs/orders.json
profile:
  stats: profile_stats.json
readiness:
  ontology_proposal: ontology_proposal.json
  test_results: test_results.json
  steward_approvals: steward_approvals.json
drill:
  results: drill_ok.json
  sandbox_target: sandbox
insights:
  checks: insights_checks.json
uat:
  notes: uat.json
```

## Who does what (unchanged)

| Action | Agent / this CLI | Needs a person |
|---|---|---|
| Run the five stages on catalogs, stats, and result files | yes | |
| Unseal OpenVault, add a key, mint a token | never | the operator |
| Approve an ontology item or a verified example | never | the customer's steward |
| Sign the go-live report | never | a named human |
| Read raw customer rows, print a secret, write to the customer database | never | |

After go-live, the next skill is still `/fde-ontologise` for a later re-pull,
and `/fde-deploy` for an upgrade. Monitoring is a weekly re-pull and a pack
re-run after every re-pull and every DMS upgrade.

## Tests

```
DMS_SKIP_CONTROL_PLANE_TESTS=1 python -m pytest tests/test_fde_20day_kit_nl113.py -q
```

No network. No real credentials. Evidence hashes are stable on the fixtures.
