# 2026-12-13 e2e HTTP API proof on a Cloud Agent VM

Keywords: e2e_api_proof, CLI_SHIM_AGENT_QUEUE, DMS_LLM_DIRECT, inplace, BIRD, people_map, Farah, pharma, placeholder, F32 CTE, YYYYMM, digit_scan date, PII people-map

Main idea: Four datasets ran through POST /v1/chat/ask on this VM with DMS_LEARNED_MEMORY=0. Acme 11/11, Straits 10/10 (Farah reconcile 3/3), Pharma 8/8. BIRD Mini-Dev 20 cold was 10 correct, 4 wrong, 6 abstained, 0 placeholders. Hops went through :8091 CLI_SHIM_AGENT_QUEUE. Acme/Straits/Pharma used Gemini 4 Carbon via Task workers. BIRD hops used Grok 4.6 (parent) after Gemini quota exhausted. Product bugs: F32 treated CTE aliases as sheets; ISO date cells did not back year literals; people-map owner asks demoted as PII; YYYYMM missed the year pad; grouped bronze _src provenance needed _source_file. Not PASS.

PREFLIGHT: PARTIAL. Hits on uncap-rows-shim-scale, llm-direct-01, plain-figure-check-996, heldout-accuracy-01, people-map/inplace from open #1011.
