# JOIN-VERIFIER-CTE-SCOPE

Keywords: unverified_join, CTE, UNION, LEFT JOIN, sqlglot scope, left_join_reconfirm, fan_trap, dms#638

PREFLIGHT: PARTIAL. join-hole-01 already sends a one-table UNION ALL through rowset_reconfirm and keeps a CTE self-join on the join gate. It did not open a CTE over a verified link, a multi-table UNION, or a LEFT JOIN ON filter.

`_JoinRule.check` used to refuse the whole statement on any WITH (`cte_over_join`) or any set operation (`set_operation`), and any non-equality in a LEFT JOIN ON (`left_join_filter`). Those are the blanket ask-backs in the armed dms#638 run.

The same FK, fan-out and double-count checks now run on each sqlglot scope. A passed CTE or set-operation branch is one source outside. A derived table in FROM stays on `_derived_shape`. A repeated parent column aggregated outside that scope is still `fan_trap` or `parent_rows_repeat`, and DISTINCT does not clear that repeat. A UNION of two tables that were never joined refuses. A set operation on one base table is `rowset_reconfirm`. A LEFT JOIN ON filter returns `unverified_join:left_join_reconfirm` and the ask card shows the SQL. DELETE stays `set_operation`. The JOIN-HOLE shapes still refuse. No new flag. No phrase rule.

Stub 52 flag-off, `grade52 --main`. Before at ab66c6c: correct=43 wrong=0 reconfirm=5 ai=0 rule=43. After at this change: correct=43 wrong=0 reconfirm=5 ai=0 rule=43. Rules did not grow. WRONG stayed 0. Not PASS.
