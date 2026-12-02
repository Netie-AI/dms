# Harness bake-off with per-question RCA

**Status:** Not PASS. Stub self-check and unit tests. Live OpenVault comparison is a separate run that needs `OPENVAULT_URL` and `OPENVAULT_API_KEY`.

## What

`python -m evals.heldout bakeoff` compares three harnesses on the same frozen questions and the same OpenVault role: the DMS context/SQL/repair loop, the DeepSeek-style one-shot (`plain`), and a LangGraph graph (plan -> SQL -> execute -> one repair -> answer). The scorer is the PR #821 frozen model-free grader. WRONG is never counted as correct.

`--one-by-one` (and the bakeoff path) writes `rca/<arm>/<qid>.md` and a JSONL line when the label is wrong, missed, or ask_back. Stage is pipeline fact, grouped as plan / schema-retrieval / sql-gen / execute / self-check / answer / ask-back. `--stop-on-fail` stops that arm only. `--max-wrong N` (default 5) aborts once WRONG hits N, writes the partial table plus RCA, and exits 1. After a full run each arm prints a Wilson 95% range per count; `--repeats` adds pass@k. Display never rounds up.

`frozen` without `--stub` stays disarmed. `bakeoff` without `--stub` names missing secrets and does not print values.

LangGraph is `langgraph==1.2.25` in the evals extra. Apps and packages do not import it.

## Ceiling

This VM had no OpenVault URL or key, so the live frozen-60 comparison is not a score here.
