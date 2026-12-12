/**
 * Turn a validated Netie spec plus the full stored result into draw data.
 * Downsample is for drawing only. Totals use every row.
 */

import type { AggFn, NetieChartSpec } from "./netieChartSpec";

export const DRAW_CAP = 240;

export type Theme = {
  ink: string;
  muted: string;
  accent: string;
  warn: string;
  ok: string;
  danger: string;
  line: string;
};

export const CREAM: Theme = {
  ink: "#1a2332",
  muted: "#5a6578",
  accent: "#0d6b5c",
  warn: "#9a6b1a",
  ok: "#1f6b45",
  danger: "#9b2c2c",
  line: "#d4cfc4",
};

export type Prepared = {
  rows: Record<string, unknown>[];
  drawn: Record<string, unknown>[];
  fullCount: number;
  sampled: boolean;
  totals: { label: string; value: number }[];
  kpis: { label: string; value: number }[];
};

export function finiteCell(row: Record<string, unknown>, key: string): number | null {
  const value = row[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function labelOf(value: unknown): string {
  return value == null ? "" : String(value);
}

export function downsample<T>(items: T[], cap = DRAW_CAP): { drawn: T[]; sampled: boolean } {
  if (items.length <= cap) return { drawn: items, sampled: false };
  const drawn: T[] = [];
  for (let i = 0; i < cap; i++) drawn.push(items[Math.floor((i * items.length) / cap)]);
  return { drawn, sampled: true };
}

export function prepare(spec: NetieChartSpec, rows: Record<string, unknown>[]): Prepared {
  const aggregated = aggregate(spec, rows);
  const sorted = sortRows(spec, aggregated);
  const { drawn, sampled } = downsample(sorted);
  const totals = spec.y.map((name) => ({
    label: name,
    value: reduce(sorted, name, spec.aggregations[name] ?? "sum"),
  }));
  const kpis =
    spec.kpis.length > 0
      ? spec.kpis.map((kpi) => ({ label: kpi.label, value: reduce(rows, kpi.column, kpi.fn) }))
      : totals.map((item) => ({ label: item.label, value: item.value }));
  return { rows: sorted, drawn, fullCount: sorted.length, sampled, totals, kpis };
}

export function reduce(rows: Record<string, unknown>[], column: string, fn: AggFn): number {
  const values = rows.map((row) => finiteCell(row, column)).filter((n): n is number => n != null);
  if (fn === "count") return values.length;
  if (!values.length) return 0;
  if (fn === "sum") return values.reduce((a, b) => a + b, 0);
  if (fn === "avg") return values.reduce((a, b) => a + b, 0) / values.length;
  if (fn === "min") return Math.min(...values);
  return Math.max(...values);
}

export function formatTotal(n: number): string {
  return new Intl.NumberFormat("en-MY", { maximumFractionDigits: 2 }).format(n);
}

export function caption(prepared: Prepared, kind?: string): string {
  const bits = [`n=${prepared.fullCount}`];
  if (kind !== "funnel") {
    for (const item of prepared.totals) bits.push(`${item.label}=${formatTotal(item.value)}`);
  }
  if (prepared.sampled) bits.push(`drawing ${prepared.drawn.length} of ${prepared.fullCount}`);
  return bits.join(", ");
}

function aggregate(spec: NetieChartSpec, rows: Record<string, unknown>[]): Record<string, unknown>[] {
  const keys = Object.keys(spec.aggregations);
  if (!keys.length) return rows.slice();
  const groupCols = [spec.x, spec.series].filter((name): name is string => !!name);
  const groups = new Map<string, Record<string, unknown>[]>();
  const order: string[] = [];
  for (const row of rows) {
    const key = groupCols.map((name) => labelOf(row[name])).join("\0");
    if (!groups.has(key)) {
      groups.set(key, []);
      order.push(key);
    }
    groups.get(key)!.push(row);
  }
  return order.map((key) => {
    const bucket = groups.get(key) ?? [];
    const first = bucket[0] ?? {};
    const out: Record<string, unknown> = { ...first };
    for (const name of keys) out[name] = reduce(bucket, name, spec.aggregations[name]);
    return out;
  });
}

function sortRows(spec: NetieChartSpec, rows: Record<string, unknown>[]): Record<string, unknown>[] {
  if (!spec.sort) return rows;
  const { column, dir } = spec.sort;
  const sign = dir === "asc" ? 1 : -1;
  return rows.slice().sort((a, b) => {
    const av = a[column];
    const bv = b[column];
    if (typeof av === "number" && typeof bv === "number") return (av - bv) * sign;
    return labelOf(av).localeCompare(labelOf(bv)) * sign;
  });
}

export function palette(theme: Theme): string[] {
  return [theme.accent, theme.warn, theme.ok, theme.danger, theme.muted];
}

/** Plain ECharts option. No chart instance here. */
export function echartsOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  theme: Theme,
): Record<string, unknown> | null {
  const kind = spec.type;
  if (kind === "kpi" || kind === "table_sparkline") return null;
  const colors = palette(theme);
  const axis = {
    axisLine: { lineStyle: { color: theme.line } },
    axisLabel: { color: theme.muted },
    splitLine: { lineStyle: { color: theme.line, opacity: 0.5 } },
  };
  const base = {
    color: colors,
    animation: false,
    textStyle: { color: theme.ink, fontFamily: "Figtree, sans-serif" },
    grid: { left: 48, right: 16, top: 24, bottom: 36 },
    tooltip: { trigger: "axis" },
    xAxis: { type: "category" as const, ...axis },
    yAxis: { type: "value" as const, ...axis },
  };
  if (kind === "scatter") return scatterOption(spec, prepared, base);
  if (kind === "heatmap") return heatmapOption(spec, prepared, theme, base);
  if (kind === "waterfall") return waterfallOption(spec, prepared, theme, base);
  if (kind === "funnel") return funnelOption(spec, prepared, colors);
  if (kind === "stacked") return stackedOption(spec, prepared, base);
  return cartesianOption(spec, prepared, base);
}

function cartesianOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  base: Record<string, unknown>,
): Record<string, unknown> {
  const xKey = spec.x ?? "";
  const yKey = spec.y[0];
  const cats: string[] = [];
  for (const row of prepared.drawn) {
    const name = labelOf(row[xKey]);
    if (!cats.includes(name)) cats.push(name);
  }
  const seriesNames: string[] = [];
  const by = new Map<string, Map<string, number>>();
  const take = (name: string, cat: string, value: number) => {
    if (!by.has(name)) {
      by.set(name, new Map());
      seriesNames.push(name);
    }
    by.get(name)!.set(cat, value);
  };
  if (spec.series) {
    for (const row of prepared.drawn) {
      const value = finiteCell(row, yKey);
      if (value == null) continue;
      take(labelOf(row[spec.series]), labelOf(row[xKey]), value);
    }
  } else {
    seriesNames.push(yKey);
    const map = new Map<string, number>();
    by.set(yKey, map);
    for (const row of prepared.drawn) {
      const value = finiteCell(row, yKey);
      if (value == null) continue;
      map.set(labelOf(row[xKey]), value);
    }
  }
  const chartType = spec.type === "area" || spec.type === "line" ? "line" : "bar";
  const series = seriesNames.map((name) => ({
    name,
    type: chartType,
    areaStyle: spec.type === "area" ? {} : undefined,
    data: cats.map((cat) => by.get(name)?.get(cat) ?? 0),
  }));
  return {
    ...base,
    xAxis: { ...(base.xAxis as object), data: cats, name: spec.labels.x ?? xKey },
    yAxis: { ...(base.yAxis as object), name: spec.labels.y ?? yKey },
    series,
  };
}

function stackedOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  base: Record<string, unknown>,
): Record<string, unknown> {
  const option = cartesianOption({ ...spec, type: "bar" }, prepared, base);
  if (spec.series) {
    const series = option.series as { stack?: string }[];
    for (const item of series) item.stack = "s";
    return option;
  }
  const xKey = spec.x ?? "";
  const cats = prepared.drawn.map((row) => labelOf(row[xKey]));
  return {
    ...base,
    xAxis: { ...(base.xAxis as object), data: cats, name: spec.labels.x ?? xKey },
    yAxis: { ...(base.yAxis as object), name: spec.labels.y ?? spec.y.join(", ") },
    series: spec.y.map((name) => ({
      name,
      type: "bar",
      stack: "s",
      data: prepared.drawn.map((row) => finiteCell(row, name) ?? 0),
    })),
  };
}

function scatterOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  base: Record<string, unknown>,
): Record<string, unknown> {
  const yKey = spec.y[0];
  const xKey = spec.x ?? "";
  const points = prepared.drawn.flatMap((row) => {
    const x = finiteCell(row, xKey);
    const y = finiteCell(row, yKey);
    return x == null || y == null ? [] : [[x, y]];
  });
  return {
    ...base,
    xAxis: { type: "value", ...(omitType(base.xAxis)), name: spec.labels.x ?? xKey },
    yAxis: { ...(base.yAxis as object), name: spec.labels.y ?? yKey },
    series: [{ type: "scatter", data: points }],
  };
}

function heatmapOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  theme: Theme,
  base: Record<string, unknown>,
): Record<string, unknown> {
  const xKey = spec.x ?? "";
  const sKey = spec.series ?? "";
  const yKey = spec.y[0];
  const xs: string[] = [];
  const ys: string[] = [];
  const cells: [number, number, number][] = [];
  for (const row of prepared.drawn) {
    const xv = labelOf(row[xKey]);
    const yv = labelOf(row[sKey]);
    const value = finiteCell(row, yKey);
    if (value == null) continue;
    if (!xs.includes(xv)) xs.push(xv);
    if (!ys.includes(yv)) ys.push(yv);
    cells.push([xs.indexOf(xv), ys.indexOf(yv), value]);
  }
  const max = Math.max(...cells.map((c) => c[2]), 1);
  return {
    ...base,
    tooltip: { trigger: "item" },
    xAxis: { type: "category", data: xs, ...omitType(base.xAxis), name: spec.labels.x ?? xKey },
    yAxis: { type: "category", data: ys, splitLine: { show: false }, axisLine: { lineStyle: { color: theme.line } }, axisLabel: { color: theme.muted } },
    grid: { left: 48, right: 16, top: 24, bottom: 48 },
    visualMap: {
      min: 0,
      max,
      orient: "horizontal",
      left: "center",
      bottom: 8,
      inRange: { color: ["#e8e4db", theme.accent] },
      textStyle: { color: theme.muted },
    },
    series: [{ type: "heatmap", data: cells }],
  };
}

function waterfallOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  theme: Theme,
  base: Record<string, unknown>,
): Record<string, unknown> {
  const xKey = spec.x ?? "";
  const yKey = spec.y[0];
  const cats: string[] = [];
  const values: number[] = [];
  for (const row of prepared.drawn) {
    const value = finiteCell(row, yKey);
    if (value == null) continue;
    cats.push(labelOf(row[xKey]));
    values.push(value);
  }
  let cursor = 0;
  const helper: number[] = [];
  const plus: number[] = [];
  const minus: number[] = [];
  for (const value of values) {
    if (value >= 0) {
      helper.push(cursor);
      plus.push(value);
      minus.push(0);
      cursor += value;
    } else {
      helper.push(cursor + value);
      plus.push(0);
      minus.push(-value);
      cursor += value;
    }
  }
  return {
    ...base,
    xAxis: { ...(base.xAxis as object), data: cats, name: spec.labels.x ?? xKey },
    yAxis: { ...(base.yAxis as object), name: spec.labels.y ?? yKey },
    series: [
      { name: "base", type: "bar", stack: "w", silent: true, itemStyle: { color: "transparent" }, data: helper },
      { name: "up", type: "bar", stack: "w", itemStyle: { color: theme.ok }, data: plus },
      { name: "down", type: "bar", stack: "w", itemStyle: { color: theme.danger }, data: minus },
    ],
  };
}

function funnelOption(
  spec: NetieChartSpec,
  prepared: Prepared,
  colors: string[],
): Record<string, unknown> {
  const xKey = spec.x ?? "";
  const yKey = spec.y[0];
  const data = prepared.drawn.flatMap((row, i) => {
    const value = finiteCell(row, yKey);
    if (value == null || value <= 0) return [];
    return [{ name: labelOf(row[xKey]), value, itemStyle: { color: colors[i % colors.length] } }];
  });
  return {
    color: colors,
    animation: false,
    tooltip: { trigger: "item" },
    series: [
      {
        type: "funnel",
        left: "12%",
        top: 12,
        bottom: 12,
        width: "56%",
        minSize: "20%",
        sort: "descending",
        data,
        label: { color: "#1a2332", position: "inside" },
      },
    ],
  };
}

function omitType(axis: unknown): object {
  if (!axis || typeof axis !== "object") return {};
  const rest: Record<string, unknown> = { ...(axis as Record<string, unknown>) };
  delete rest.type;
  return rest;
}

export function sparklinePoints(values: number[]): string {
  if (!values.length) return "";
  const min = Math.min(...values, 0);
  const max = Math.max(...values, 0);
  const span = max - min || 1;
  return values
    .map((value, i) => {
      const x = values.length === 1 ? 20 : (i / (values.length - 1)) * 40;
      const y = 14 - ((value - min) / span) * 12;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

export function tableGroups(
  spec: NetieChartSpec,
  prepared: Prepared,
): { label: string; value: number; spark: number[] }[] {
  const xKey = spec.x ?? "";
  const yKey = spec.y[0];
  const order: string[] = [];
  const by = new Map<string, number[]>();
  for (const row of prepared.rows) {
    const name = labelOf(row[xKey]);
    const value = finiteCell(row, yKey);
    if (value == null) continue;
    if (!by.has(name)) {
      by.set(name, []);
      order.push(name);
    }
    by.get(name)!.push(value);
  }
  return order.map((label) => {
    const spark = by.get(label) ?? [];
    return { label, value: spark.reduce((a, b) => a + b, 0), spark };
  });
}

