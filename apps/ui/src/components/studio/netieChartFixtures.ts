import { validateNetieSpec, type NetieChartSpec, type NetieChartType } from "./netieChartSpec";

const INSIGHTS = [
  { text: "KL fill rate is the gap to close this week.", owner: "Ops", action: "Review the KL lane" },
  { text: "SG is stable. Leave the plan as it is.", owner: "Finance", action: "Hold budget" },
];

type Fixture = { spec: NetieChartSpec; rows: Record<string, unknown>[] };

const RESULT = "res_viz01_demo";

function spec(
  type: NetieChartType,
  rows: Record<string, unknown>[],
  rest: Record<string, unknown>,
): Fixture {
  const raw = {
    title: rest.title,
    result_id: RESULT,
    kpis: rest.kpis,
    insights: INSIGHTS,
    ...rest,
    type,
  };
  const checked = validateNetieSpec(raw, rows, RESULT);
  if (!checked.ok) throw new Error(checked.error);
  return { spec: checked.spec, rows };
}

const COUNTRY = [
  { country: "MY", region: "West", spend: 120, qty: 8 },
  { country: "SG", region: "East", spend: 80, qty: 5 },
  { country: "TH", region: "West", spend: 40, qty: 3 },
  { country: "MY", region: "East", spend: 30, qty: 2 },
];

const DAYS = [
  { day: "2026-01-01", spend: 10, qty: 2 },
  { day: "2026-01-02", spend: 16, qty: 3 },
  { day: "2026-01-03", spend: 12, qty: 2 },
  { day: "2026-01-04", spend: 22, qty: 4 },
  { day: "2026-01-05", spend: 18, qty: 3 },
];

const STEPS = [
  { step: "Start", delta: 100 },
  { step: "Returns", delta: -12 },
  { step: "Discount", delta: -8 },
  { step: "New", delta: 20 },
  { step: "End", delta: 0 },
];

const FUNNEL = [
  { stage: "Asked", count: 100 },
  { stage: "Quoted", count: 64 },
  { stage: "Won", count: 22 },
];

const SKU = [
  { sku: "A", day: "2026-01-01", spend: 4 },
  { sku: "A", day: "2026-01-02", spend: 6 },
  { sku: "A", day: "2026-01-03", spend: 5 },
  { sku: "B", day: "2026-01-01", spend: 2 },
  { sku: "B", day: "2026-01-02", spend: 3 },
  { sku: "B", day: "2026-01-03", spend: 8 },
];

export const NETIE_FIXTURES: Record<NetieChartType, Fixture> = {
  bar: spec("bar", COUNTRY, {
    title: "MY leads spend across four markets",
    x: "country",
    y: ["spend"],
    aggregations: { spend: "sum" },
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  line: spec("line", DAYS, {
    title: "Spend rose through the first week",
    x: "day",
    y: ["spend"],
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  area: spec("area", DAYS, {
    title: "Spend accumulated through the first week",
    x: "day",
    y: ["spend"],
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  stacked: spec("stacked", COUNTRY, {
    title: "Spend and quantity stack by country",
    x: "country",
    y: ["spend", "qty"],
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  scatter: spec("scatter", COUNTRY, {
    title: "Higher spend sits with higher quantity",
    x: "spend",
    y: ["qty"],
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  heatmap: spec("heatmap", COUNTRY, {
    title: "West MY is the hot cell",
    x: "country",
    y: ["spend"],
    series: "region",
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  waterfall: spec("waterfall", STEPS, {
    title: "Returns and discount cut the opening 100",
    x: "step",
    y: ["delta"],
    kpis: [{ label: "Net", column: "delta", fn: "sum" }],
  }),
  funnel: spec("funnel", FUNNEL, {
    title: "One in five asked deals is won",
    x: "stage",
    y: ["count"],
    kpis: [{ label: "Asked", column: "count", fn: "max" }],
  }),
  kpi: spec("kpi", COUNTRY, {
    title: "Total spend across the four rows",
    y: ["spend"],
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
  table_sparkline: spec("table_sparkline", SKU, {
    title: "SKU B is the late riser",
    x: "sku",
    y: ["spend"],
    kpis: [{ label: "Spend", column: "spend", fn: "sum" }],
  }),
};

export const NETIE_TYPES = Object.keys(NETIE_FIXTURES) as NetieChartType[];

export const MISSING_COLUMN_SPEC = {
  type: "bar",
  x: "missing",
  y: ["spend"],
  title: "This must not draw",
  result_id: RESULT,
};
