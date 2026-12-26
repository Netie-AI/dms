# 2026-12-26 Unlinked EXISTS served a wrong total

Keywords: unlinked EXISTS, uncorrelated_subquery, JOIN-HOLE-01, rule 16, plain_path, _JoinRule, _evaluate_join_and_union, 7 vs 2, 4 vs 3

Main idea: An EXISTS on a second table with no outer-row tie is one constant TRUE or FALSE. On main `dbfcf1c` `_JoinRule.where_subquery` skipped inner-only conjuncts and returned, and `_evaluate_join_and_union._correlated` treated no outward column as fine. Default plain path served 7 for a true 2; generate / loop / contract / Yes served 4 for a true 3. Fix: require a verified-link correlation or refuse `unverified_join:uncorrelated_subquery` on both gates. Correlated EXISTS and a correct join still answer. Not PASS: no live pack rerun.

PREFLIGHT: MISS. JOIN-HOLE-01 on file covered CTE self-joins, not this EXISTS hole. Earlier fix `c634dcb17` on `claude/integration-epic-178` never reached main.
