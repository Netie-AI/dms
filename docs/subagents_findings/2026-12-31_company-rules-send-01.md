# COMPANY-RULES send budget (job 3)

Keywords: DMS_COMPANY_RULES, SEND_CHARS, rank, Chinese, plural, revenues, fiscal year

Main idea: Send every approved rule up to 24,000 characters. Rank (stemmed BM25, English plurals) only past that budget, and tell the model how many were left out. No new flag. Not PASS.

PREFLIGHT: HIT. Job 2 finding `2026-12-31_company-rules-01.md`. The gap was `SEND_MAX=12` exact-word rank.

## Tests

- 163 short rules + a Chinese question: the financial-year rule is in the prompt (failing on the 12-cap: zero overlap, nothing sent).
- English "revenues" keeps the "revenue" rule when the block is over budget.
- The prompt names the leftover count.

Invented rules only. No held-out eval questions.
