PREFLIGHT: MISS. No prior finding for figure_drill UI, refusal_evidence, or a path view.

Keywords: LANE 11, proof-refusal-path-ui, figure_drill, refusal_evidence, PathView, DMS_FIGURE_DRILL, dms#852

Main idea: UI-only. Consumes lane 10 (dms#852) shapes: figure_drill {figure_ref, token, row_count}, refusal_evidence {code, label, numerator, denominator}, drillthrough {token, figure_ref, offset, limit} -> total, columns, label_columns, permalink_token. Flag is GET /v1/features figure_drill (DMS_FIGURE_DRILL digit 1), not a second flag. React Flow not added; path is a linear list. Flag off: Chat/AskStages/AbstainNote SSR markup is unchanged. Studio ResultView/ChatTurn not edited (lane 9); ProofPathSlot is the slot. Query tab payload is #858 displaySql, not raw sql_used. Reviewer-2 DISAGREE @94490bfc: unmatched chart points return null (no lone-drill fallback); inspector JSON strips tokens; omitted total is not displayed. Not PASS.
