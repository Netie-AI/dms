# 2026-12-26 Unlinked EXISTS served a wrong total

Keywords: unlinked EXISTS, uncorrelated_subquery, JOIN-HOLE-01, rule 16, plain_path, _JoinRule, _evaluate_join_and_union, 7 vs 2, 4 vs 3

Main idea: An EXISTS with no outer-row tie is one constant TRUE or FALSE. Both join gates now find every `exp.Exists` in WHERE, whatever scalar expression wraps it (CASE, AND, OR, IS, COALESCE, nested FROM-less SELECT), and refuse `unverified_join:uncorrelated_subquery` unless it is tied to the outer row. Correlated EXISTS still answers. Not PASS: no live pack rerun.

PREFLIGHT: MISS. JOIN-HOLE-01 on file covered CTE self-joins, not this EXISTS hole. Earlier fix `c634dcb17` on `claude/integration-epic-178` never reached main.
