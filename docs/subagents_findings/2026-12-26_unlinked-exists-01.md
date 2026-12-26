# 2026-12-26 Unlinked EXISTS served a wrong total

Keywords: unlinked EXISTS, uncorrelated_subquery, JOIN-HOLE-01, rule 16, plain_path, _JoinRule, _evaluate_join_and_union, 7 vs 2, 4 vs 3

Main idea: An EXISTS with no outer-row tie is one constant TRUE or FALSE. On main `dbfcf1c` `_JoinRule.where_subquery` skipped inner-only conjuncts and returned, and `_evaluate_join_and_union._correlated` treated no outward column as fine. Default plain path served 7 for a true 2; generate / loop / contract / Yes served 4 for a true 3. After #1124, two more holes: same-table uncorrelated EXISTS skipped because `phys_tables < 2` and `_correlated` returned None when inner==outer; scalar `WHERE (SELECT EXISTS (...))` because `_held_in_exists` only walked parents. Both now refuse `unverified_join:uncorrelated_subquery`. Correlated EXISTS (including wrapped) and a correct join still answer. Not PASS: no live pack rerun.

PREFLIGHT: MISS. JOIN-HOLE-01 on file covered CTE self-joins, not this EXISTS hole. Earlier fix `c634dcb17` on `claude/integration-epic-178` never reached main.
