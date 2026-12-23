# AUD-02 / AUD-03 leak gate and result provenance

Keywords: AUD-02, AUD-03, eval_leak_gate, record_result, report_citation_gate, leaked, phrase-match allowlist, grade52

PREFLIGHT: MISS. No prior finding for an eval-text leak gate or a results manifest.

Main idea: The gate compares pack question, gold SQL, and answer strings with runtime files under packages, apps, deploy, and alembic. Normalised means lowercase with whitespace collapsed. A word 4-gram overlap at or above 0.8 is also a hit. Today's hits are allowlisted and that list only shrinks. The phrase-match allowlist is checked by the same command and only shrinks. The 52 pack manifest is leaked true, so a results citation of it fails. Flag-off `grade52 --main` was ai=0 rule=43 before these files and is unchanged because the ask path was not edited. Not PASS.

Hits on this tree: 19 (17 distinct strings). Files: `packages/executor/dms_executor/demo_pack.py`, `packages/executor/dms_executor/demo_ask.py`, `packages/cortex_client/cortex_client/compute.py`. No needle text in the allowlist.
