# Official DeepSeek Harness bake-off arm (`dsh`)

**Status:** Not PASS. Stub CI only. Live is disarmed until founder go for this fourth arm.

## What

`python -m evals.heldout bakeoff` now compares four harnesses on the same frozen shop questions and the same OpenVault role: `dms`, `plain`, `langgraph`, `dsh`. Wilson ranges and `--max-wrong` already loop `HARNESS_ARMS`, so `dsh` reports `k/n, 95% CI lo-hi` and aborts like the others.

Pinned dsh: PyPI `deepseek-harness-sdk==0.2.3a3` (npm `0.2.3-alpha.3`, source tag `dsh-v0.2.3-alpha.3`, commit `841f76d3c519`). Optional evals extra. Apps and packages do not import `deepseek_harness`. CI stub never launches Node, the SDK, or a dsh binary.

Live (secrets present, `--stub` absent): isolated `DSH_HOME` (never `~/.dsh`). A profile patch registers a custom OpenAI Completions provider with `apiKeyEnv: OPENVAULT_API_KEY` (the name, not the value), `baseURL` on a loopback translator, and `session-log-deepseek.enabled: false`. SQL tools are an in-repo stdio MCP (`evals.heldout.dsh_sql`) calling `execute_readonly` / `locate_db`. payroll is `ungranted`, not a run. No bash, no fs write, no `danger-full-access`, no web_search.

## OpenVault translator

Needed. Existing bake-off arms POST `{role, messages}` and reject a `model` field. Official dsh sends Chat Completions with `model`. OpenVault in this product has no `/v1/models` list and routes on `role`. The eval arm only starts a process-local `127.0.0.1` proxy that copies `messages`, injects the bake-off `--role` (default `claude`), and drops `model`. OpenVault config is not changed. Probe: GET `{OPENVAULT_URL}/v1/models`; a 200 list would skip the wrap.

## Ceiling

No paid live four-arm run in this PR. Stub canned 60/60 is not accuracy.
