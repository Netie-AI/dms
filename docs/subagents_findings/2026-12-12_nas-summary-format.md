# NAS table summary format, chart x, space-fit smoke

Keywords: placeholder_answer, Here are the query results, 110277.305, 110,277.31, grouping_part, CompanyName, CustomerID, bronze.stock, act_as_user, #1007

Main idea: First top-5 after start was the table placeholder because settle treated that sentence as a valid answer (no digits). It now fails and repairs. Money is written 110,277.31; the figure check matches the row numerically, including a check that splits on commas. Chart x prefers CompanyName over CustomerID. act_as_user asks stock questions in Warehouse Ops and never names bronze. Not PASS.

PREFLIGHT: HIT `docs/subagents_findings/2026-12-12_nas-table-chart.md`.
