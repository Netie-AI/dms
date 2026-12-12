# VIZ-01 Netie chart spec

PREFLIGHT: PARTIAL. CHART-SPEC-01 and SimpleChart are on file. No ECharts renderer, no finding-as-title layout, no refuse sentence for a missing column.

Keywords: VIZ-01, DMS_NETIE_CHART, NetieChart, echarts, result_id, chart_error, downsample, KPI strip, insight cards

Main idea: `DMS_NETIE_CHART` defaults off (digit 1 only). Off, `attach_chart_spec` and SimpleChart stay as they were. On, one OpenVault `summarize` call sees names, types, row count, and result_id. Cell values are not in that body. The reply is kept only when every named column exists on the stored result and the shape can be drawn. A miss sets `chart_error` with a sentence (missing column named). Studio renders from the full stored rows; downsample is for drawing only; the caption shows exact totals. Types: bar, line, area, stacked, scatter, heatmap, waterfall, funnel, kpi, table_sparkline. Layout: finding title, KPI strip, chart beside insight cards with owner and action. Every chart carries `result_id`. Swap: the JSON spec is the interface; ECharts is one renderer. Playwright snapshots at 390 and 1440. Not PASS. Armed grade52 not run.
