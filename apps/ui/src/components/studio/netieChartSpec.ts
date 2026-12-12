/**
 * VIZ-01. Same shape rules as packages/executor/dms_executor/netie_chart.py.
 * A spec that names a missing column is refused with a sentence.
 */

const ISO_DATE =
  /^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/;

export const NETIE_CHART_TYPES = [
  "bar",
  "line",
  "area",
  "stacked",
  "scatter",
  "heatmap",
  "waterfall",
  "funnel",
  "kpi",
  "table_sparkline",
] as const;

export type NetieChartType = (typeof NETIE_CHART_TYPES)[number];
export type ColumnType = "number" | "date" | "text" | "other" | "empty";
export type AggFn = "sum" | "avg" | "count" | "min" | "max";

export type NetieKpi = { label: string; column: string; fn: AggFn };
export type NetieInsight = { text: string; owner?: string; action?: string };

export type NetieChartSpec = {
  type: NetieChartType;
  x: string | null;
  y: string[];
  series: string | null;
  aggregations: Record<string, AggFn>;
  sort: { column: string; dir: "asc" | "desc" } | null;
  labels: { x?: string; y?: string };
  title: string;
  result_id: string;
  kpis: NetieKpi[];
  insights: NetieInsight[];
};

export type NetieCheck =
  | { ok: true; spec: NetieChartSpec }
  | { ok: false; error: string };

type Column = { name: string; type: ColumnType };

const AGG = new Set<AggFn>(["sum", "avg", "count", "min", "max"]);

export function looksLikeNetie(spec: unknown): boolean {
  if (!spec || typeof spec !== "object") return false;
  return typeof (spec as { type?: unknown }).type === "string";
}

export function columnTypes(rows: Record<string, unknown>[]): Column[] {
  const names: string[] = [];
  for (const row of rows) {
    for (const key of Object.keys(row)) {
      if (key && !names.includes(key)) names.push(key);
    }
  }
  return names.map((name) => ({ name, type: columnType(rows, name) }));
}

/** Null when the payload is not a Netie spec (CHART-SPEC-01 `kind` stays on SimpleChart). */
export function readNetieSpec(
  spec: unknown,
  rows: Record<string, unknown>[],
  resultId: string,
): NetieCheck | null {
  if (!looksLikeNetie(spec)) return null;
  return validateNetieSpec(spec, rows, resultId);
}

export function validateNetieSpec(
  spec: unknown,
  rows: Record<string, unknown>[],
  resultId: string,
): NetieCheck {
  if (!spec || typeof spec !== "object") return { ok: false, error: "chart spec must be an object" };
  const rec = spec as Record<string, unknown>;
  const parsed = parseSpec(rec);
  if (!parsed.ok) return parsed;
  const types = new Map(columnTypes(rows).map((col) => [col.name, col.type]));
  const names = [...types.keys()];
  const have = names.length ? names.join(", ") : "(none)";
  const { draft } = parsed;
  if (draft.x != null && !types.has(draft.x)) {
    return { ok: false, error: `column '${draft.x}' is not in the result (have: ${have})` };
  }
  for (const name of draft.y) {
    if (!types.has(name)) {
      return { ok: false, error: `column '${name}' is not in the result (have: ${have})` };
    }
  }
  if (draft.series != null && !types.has(draft.series)) {
    return { ok: false, error: `column '${draft.series}' is not in the result (have: ${have})` };
  }
  if (draft.givenId && draft.givenId !== resultId) {
    return { ok: false, error: "result_id does not match the stored result" };
  }
  const shape = shapeErr(draft, types);
  if (shape) return { ok: false, error: shape };
  for (const name of Object.keys(draft.aggregations)) {
    if (!types.has(name)) {
      return { ok: false, error: `column '${name}' is not in the result (have: ${have})` };
    }
    if (draft.aggregations[name] !== "count" && types.get(name) !== "number") {
      return { ok: false, error: `aggregation '${draft.aggregations[name]}' needs a number column` };
    }
  }
  if (draft.sort) {
    if (!types.has(draft.sort.column)) {
      return { ok: false, error: `column '${draft.sort.column}' is not in the result (have: ${have})` };
    }
    const allowed = new Set([draft.x, draft.series, ...draft.y].filter((n): n is string => !!n));
    if (!allowed.has(draft.sort.column)) {
      return { ok: false, error: `sort.column '${draft.sort.column}' is not x, y, or series` };
    }
  }
  for (const kpi of draft.kpis) {
    if (!types.has(kpi.column)) {
      return { ok: false, error: `column '${kpi.column}' is not in the result (have: ${have})` };
    }
    if (kpi.fn !== "count" && types.get(kpi.column) !== "number") {
      return { ok: false, error: "kpi.column must be a number" };
    }
  }
  return {
    ok: true,
    spec: {
      type: draft.type,
      x: draft.x,
      y: draft.y,
      series: draft.series,
      aggregations: draft.aggregations,
      sort: draft.sort,
      labels: draft.labels,
      title: draft.title,
      result_id: resultId,
      kpis: draft.kpis,
      insights: draft.insights,
    },
  };
}

type Draft = Omit<NetieChartSpec, "result_id"> & { givenId: string | null };

function parseSpec(
  rec: Record<string, unknown>,
): { ok: true; draft: Draft } | { ok: false; error: string } {
  const rawType = rec.type;
  if (typeof rawType !== "string" || !rawType) return { ok: false, error: "type is required" };
  if (!isType(rawType)) return { ok: false, error: `type '${rawType}' is not a Netie chart type` };
  if (typeof rec.title !== "string" || !rec.title.trim()) {
    return { ok: false, error: "title is required (the finding)" };
  }
  const title = rec.title.trim();
  if (title.length > 200) return { ok: false, error: "title is longer than 200 characters" };
  let x: string | null = null;
  if (rec.x == null || rec.x === "") x = null;
  else if (typeof rec.x === "string") x = rec.x;
  else return { ok: false, error: "x must be a column name" };
  let rawY: unknown = rec.y;
  if (typeof rawY === "string") rawY = [rawY];
  if (!Array.isArray(rawY) || !rawY.length) return { ok: false, error: "y is required" };
  const y: string[] = [];
  for (const item of rawY) {
    if (typeof item !== "string" || !item) return { ok: false, error: "y must be column names" };
    y.push(item);
  }
  let series: string | null = null;
  if (rec.series == null || rec.series === "") series = null;
  else if (typeof rec.series === "string") series = rec.series;
  else return { ok: false, error: "series must be a column name or null" };
  const aggs = parseAggs(rec.aggregations);
  if (!aggs.ok) return aggs;
  const sort = parseSort(rec.sort);
  if (!sort.ok) return sort;
  const labels = parseLabels(rec.labels);
  if (!labels.ok) return labels;
  const kpis = parseKpis(rec.kpis);
  if (!kpis.ok) return kpis;
  const insights = parseInsights(rec.insights);
  if (!insights.ok) return insights;
  const given = typeof rec.result_id === "string" && rec.result_id.trim() ? rec.result_id.trim() : null;
  return {
    ok: true,
    draft: {
      type: rawType,
      x,
      y,
      series,
      aggregations: aggs.value,
      sort: sort.value,
      labels: labels.value,
      title,
      kpis: kpis.value,
      insights: insights.value,
      givenId: given,
    },
  };
}

function isType(value: string): value is NetieChartType {
  return (NETIE_CHART_TYPES as readonly string[]).includes(value);
}

function parseAggs(
  raw: unknown,
): { ok: true; value: Record<string, AggFn> } | { ok: false; error: string } {
  if (raw == null || (typeof raw === "object" && !Array.isArray(raw) && Object.keys(raw).length === 0)) {
    return { ok: true, value: {} };
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { ok: false, error: "aggregations must be an object of column to fn" };
  }
  const value: Record<string, AggFn> = {};
  for (const [key, fn] of Object.entries(raw as Record<string, unknown>)) {
    if (!key) return { ok: false, error: "aggregations keys must be column names" };
    if (typeof fn !== "string" || !AGG.has(fn as AggFn)) {
      return { ok: false, error: `aggregation '${String(fn)}' is not sum, avg, count, min, or max` };
    }
    value[key] = fn as AggFn;
  }
  return { ok: true, value };
}

function parseSort(
  raw: unknown,
): { ok: true; value: NetieChartSpec["sort"] } | { ok: false; error: string } {
  if (raw == null || raw === "" || (typeof raw === "object" && !Array.isArray(raw) && Object.keys(raw as object).length === 0)) {
    return { ok: true, value: null };
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { ok: false, error: "sort must be {column, dir}" };
  }
  const rec = raw as Record<string, unknown>;
  if (typeof rec.column !== "string" || !rec.column) {
    return { ok: false, error: "sort.column must be a column name" };
  }
  const dir = rec.dir ?? "desc";
  if (dir !== "asc" && dir !== "desc") return { ok: false, error: "sort.dir must be asc or desc" };
  return { ok: true, value: { column: rec.column, dir } };
}

function parseLabels(
  raw: unknown,
): { ok: true; value: NetieChartSpec["labels"] } | { ok: false; error: string } {
  if (raw == null || (typeof raw === "object" && !Array.isArray(raw) && Object.keys(raw as object).length === 0)) {
    return { ok: true, value: {} };
  }
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { ok: false, error: "labels must be an object" };
  }
  const rec = raw as Record<string, unknown>;
  const value: NetieChartSpec["labels"] = {};
  for (const key of ["x", "y"] as const) {
    const item = rec[key];
    if (item == null || item === "") continue;
    if (typeof item !== "string") return { ok: false, error: "labels.x and labels.y must be strings" };
    value[key] = item;
  }
  return { ok: true, value };
}

function parseKpis(raw: unknown): { ok: true; value: NetieKpi[] } | { ok: false; error: string } {
  if (raw == null || (Array.isArray(raw) && raw.length === 0)) return { ok: true, value: [] };
  if (!Array.isArray(raw)) return { ok: false, error: "kpis must be an array" };
  const value: NetieKpi[] = [];
  for (const item of raw.slice(0, 8)) {
    if (!item || typeof item !== "object") return { ok: false, error: "each kpi must be an object" };
    const rec = item as Record<string, unknown>;
    if (typeof rec.label !== "string" || !rec.label.trim()) {
      return { ok: false, error: "kpi.label is required" };
    }
    if (typeof rec.column !== "string" || !rec.column) {
      return { ok: false, error: "kpi.column must be a column name" };
    }
    const fn = rec.fn ?? "sum";
    if (typeof fn !== "string" || !AGG.has(fn as AggFn)) {
      return { ok: false, error: `kpi.fn '${String(fn)}' is not sum, avg, count, min, or max` };
    }
    value.push({ label: rec.label.trim(), column: rec.column, fn: fn as AggFn });
  }
  return { ok: true, value };
}

function parseInsights(
  raw: unknown,
): { ok: true; value: NetieInsight[] } | { ok: false; error: string } {
  if (raw == null || (Array.isArray(raw) && raw.length === 0)) return { ok: true, value: [] };
  if (!Array.isArray(raw)) return { ok: false, error: "insights must be an array" };
  const value: NetieInsight[] = [];
  for (const item of raw.slice(0, 6)) {
    if (!item || typeof item !== "object") return { ok: false, error: "each insight must be an object" };
    const rec = item as Record<string, unknown>;
    if (typeof rec.text !== "string" || !rec.text.trim()) {
      return { ok: false, error: "insight.text is required" };
    }
    const row: NetieInsight = { text: rec.text.trim() };
    if (typeof rec.owner === "string" && rec.owner.trim()) row.owner = rec.owner.trim();
    if (typeof rec.action === "string" && rec.action.trim()) row.action = rec.action.trim();
    value.push(row);
  }
  return { ok: true, value };
}

function shapeErr(draft: Draft, types: Map<string, ColumnType>): string | null {
  const { type: kind, x, y, series } = draft;
  if (y.some((name) => types.get(name) !== "number")) return "y columns must be numbers";
  if (new Set(y).size !== y.length) return "y columns must be unique";
  if (x != null && y.includes(x)) return "x cannot also be a y column";
  if (series != null && (series === x || y.includes(series))) return "series cannot also be x or y";
  if (kind === "kpi") return y.length === 1 ? null : "kpi needs one y column";
  if (x == null) return "x is required";
  const xt = types.get(x);
  const cat = xt === "text" || xt === "date";
  if (kind === "bar" || kind === "waterfall" || kind === "funnel" || kind === "table_sparkline") {
    if (!cat) return `${kind} needs a text or date x`;
    if (y.length !== 1) return `${kind} needs one y column`;
    if (kind !== "table_sparkline" && series != null && types.get(series) !== "text" && types.get(series) !== "date") {
      return "series must be text or date";
    }
    return null;
  }
  if (kind === "line" || kind === "area") {
    if (xt !== "text" && xt !== "date" && xt !== "number") return `${kind} needs a text, date, or number x`;
    if (y.length !== 1) return `${kind} needs one y column`;
    if (series != null && types.get(series) !== "text" && types.get(series) !== "date") {
      return "series must be text or date";
    }
    return null;
  }
  if (kind === "scatter") {
    if (xt !== "number") return "scatter needs a number x";
    if (y.length !== 1) return "scatter needs one y column";
    if (series != null) return "scatter does not take a series";
    return null;
  }
  if (kind === "stacked") {
    if (!cat) return "stacked needs a text or date x";
    if (series == null) return y.length >= 2 ? null : "stacked needs two y columns, or one y and a series";
    if (types.get(series) !== "text" && types.get(series) !== "date") return "series must be text or date";
    return y.length === 1 ? null : "stacked with a series needs one y column";
  }
  if (kind === "heatmap") {
    if (series == null) return "heatmap needs a series column for the other axis";
    const st = types.get(series);
    if (st !== "text" && st !== "date" && st !== "number") {
      return "heatmap series must be text, date, or number";
    }
    return y.length === 1 ? null : "heatmap needs one y column";
  }
  return `type '${kind}' is not a Netie chart type`;
}

function columnType(rows: Record<string, unknown>[], name: string): ColumnType {
  let seen: ColumnType | null = null;
  for (const row of rows) {
    if (!Object.prototype.hasOwnProperty.call(row, name)) continue;
    const next = valueType(row[name]);
    if (next == null) continue;
    if (seen && seen !== next) return "other";
    seen = next;
  }
  return seen ?? "empty";
}

function valueType(value: unknown): ColumnType | null {
  if (value == null || value === "") return null;
  if (typeof value === "number" && Number.isFinite(value)) return "number";
  if (typeof value === "string") return ISO_DATE.test(value.trim()) ? "date" : "text";
  return "other";
}
