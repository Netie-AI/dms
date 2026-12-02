# Proof answer surface (LANE 9)

Keywords: proof panel, Grafana inspector, DMS_PROOF_PANEL, resolveChart, TanStack Table, ECharts, ChatTurn, AnswerMessage

Main idea: Flag `DMS_PROOF_PANEL` default off, exact digit 1 only. GET `/v1/features` key `proof_panel`. On, Studio non-sell answers and Chat replace closed Details with an open Data / Query / Stats / Sources panel. One resolver (`components/proof/resolveChart.ts`) is the only precedence for `envelope.chart`, `chart_spec`, and `chartFromRows`. SellAnswerCard is untouched. No model call. Not PASS.

G1 verified on origin/main `90f37dfc`: `ChatTurn.tsx` non-sell branch renders `result.text` plus clarify / access / follow-ups, no table, chart, SQL, or sources.

G2 verified: `AnswerMessage.tsx` shows `SimpleChart` from `envelope.chart`; closed `AnswerDetails` wraps `ResultView`, which builds a chart from `chart_spec` / `chartFromRows`.

Display bar (reviewer-2 DISAGREE@c892ae0a): Query runs `displaySql` (DSN, password=/token= assignments, provider key prefixes). Sources are allowlisted labels only: no origin_uri, no snippet, member only when it is a column on the executed rows. Copy uses the same SQL string. Identifier grant in SQL stays a Cortex job. Not PASS.
