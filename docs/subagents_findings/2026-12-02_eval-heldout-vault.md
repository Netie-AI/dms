# EVAL held-out vault

**Status:** Not PASS. Self-check is synthetic sqlite. No live OpenVault call. No held-out pack was scored.

## What

`DMS_HELDOUT_VAULT` defaults off and accepts only the exact string `1`. The vault under `evals/heldout` loads BIRD Mini-Dev by the pinned zip hash, a Spider 2.0-lite sqlite subset, and a sector folder. Gold refuses import from `apps/api` and `packages`.

Arms are plain Claude, DeepSeek, and Qwen (OpenVault roles, schema map only), upstream DB-GPT `chat_with_db_execute` with `model_name=proxyllm`, and DMS flags off and flags on at two API bases. The vault executes SQL and scores it. Rule-served matches are failures. Abstain is not correct. WRONG is its own count. Accuracy and cost display round down. `improved` is written only when the paired bootstrap interval is entirely above 0.

The learn log stores open-split misses (question, produced SQL, gold SQL, failure class). The sealed split is not written. If a plain arm beats both DMS arms on that split, the report recommends keeping connectors, grants, safe SQL execution, audit, and the OpenVault layer.

## Nightly skip

bird-nightly runs 46202558805, 46326725658, and 46607604046 were skipped. The job condition was `if: vars.DMS_BIRD_HARNESS == '1'` at `.github/workflows/bird-nightly.yml:32` on that revision, and the repo variable was unset. The same file then treated exit 2 as success. generality-live had only `workflow_dispatch` at line 8 and recorded zero runs. Both jobs now start on a cron. A missing secret prints the name and exits 1.

## Cost freeze

A scheduled run of bird-nightly or generality-live spends only when the repo variable `DMS_LIVE_EVAL_ARMED` is the exact digit `1`. Otherwise the job prints `live eval disarmed (founder cost freeze)` and exits 0, before checkout. An armed run with a missing secret still exits 1 and prints the name. Each armed run prints `cost_run serving= judge= total=` from OpenVault `est_cost_usd`. A judge step is a `cost_v1` step whose role or name contains judge. Display rounds toward zero. A missing stamp is `n/a`.

## Harness bake-off

`bakeoff` is a later command on the same frozen files. It compares dms / plain / langgraph. See `2026-12-02_harness-bakeoff.md`.

## Frozen plain arms

F-TBD-104 N1-N3 is accepted. `frozen` scores Claude, DeepSeek, and Qwen on any question file plus a separate reference file, both pinned by sha256. The scorer executes SQL. Buckets are correct, policy_refusal, wrong, missed, and ask_back. A policy refusal of an ungranted table counts as correct. SQL that names an ungranted table is wrong. The three arms run together. Each arm has its own `est_cost_usd` line. Without `--stub` the command prints the cost-freeze line and does not call a model.

## Ceiling

`OPENVAULT_URL` and `OPENVAULT_API_KEY` were unset here, so the prior 98-question comparison is `not_reproduced`. Spider sqlite stays `hash_unpinned` and is not downloaded. The sector slot is empty until an FDE lands a pack.
