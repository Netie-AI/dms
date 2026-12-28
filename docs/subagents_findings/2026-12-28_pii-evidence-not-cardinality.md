# 2026-12-28 PII judged by evidence, not cardinality or bare headers

Keywords: DMS_PII_BY_DATA, FREE_TEXT_MAX, scan_column_values, classify_column, generic name, DisplayName, sibling, withhold-only unknown, BIRD Mini-Dev

Main idea: `DMS_PII_BY_DATA=1` on BIRD Mini-Dev (`ced4cce`) doubled `pii` abstains 26 to 54 and killed 19 previously correct answers because free-text `> 5000` distinct was treated as personal without a scan, and bare `name` / `date` / `DisplayName` headers were personal with no value or sibling evidence. Paged deadline-aware DISTINCT scan returns `clear` | `personal` | `unknown`. Unknown withholds that output only. Generic name/date need a person-entity sibling or a hard PII value. Steward `pii` marks stay refuse-closed. Unit tests only. Live Mini-Dev unmeasured. Not PASS.

PREFLIGHT: PARTIAL. Hits on harness-precision-01 (place/org names), bird-where-the-points-go (question-word PII cost), personal_output 1090. Gap was the cardinality shortcut and generic headers.
