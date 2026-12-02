import { BarChart, LineChart, PieChart, ScatterChart } from "echarts/charts";
import {
  GridComponent,
  LegendComponent,
  TooltipComponent,
} from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import type { ResolvedChart } from "./resolveChart";

echarts.use([
  BarChart,
  LineChart,
  PieChart,
  ScatterChart,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  CanvasRenderer,
]);

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function label(v: unknown): string {
  return v == null ? "" : String(v);
}

function yKeys(chart: ResolvedChart): string[] {
  if (Array.isArray(chart.y)) return chart.y.filter(Boolean);
  return typeof chart.y === "string" && chart.y ? [chart.y] : [];
}

function optionOf(chart: ResolvedChart, rows: Record<string, unknown>[]): echarts.EChartsCoreOption | null {
  const kind = chart.kind;
  const xKey = chart.x;
  const ys = yKeys(chart);
  if (kind === "bignum") return null;
  if (!xKey || !ys.length || !rows.length) return null;
  const cats = rows.map((row) => label(row[xKey]));
  const seriesName = "series" in chart ? chart.series : null;

  if (kind === "pie") {
    const data = rows.flatMap((row) => {
      const value = num(row[ys[0]]);
      if (value == null || value <= 0) return [];
      return [{ name: label(row[xKey]), value }];
    });
    if (!data.length) return null;
    return {
      tooltip: { trigger: "item" },
      series: [{ type: "pie", radius: "65%", data }],
    };
  }

  if (kind === "scatter") {
    const data = rows.flatMap((row) => {
      const x = num(row[xKey]);
      const y = num(row[ys[0]]);
      if (x == null || y == null) return [];
      return [[x, y]];
    });
    if (!data.length) return null;
    return {
      tooltip: { trigger: "item" },
      xAxis: { type: "value" },
      yAxis: { type: "value" },
      series: [{ type: "scatter", data }],
    };
  }

  if (kind === "stacked") {
    if (seriesName) {
      const names: string[] = [];
      const by = new Map<string, Map<string, number>>();
      for (const row of rows) {
        const xv = label(row[xKey]);
        const name = label(row[seriesName]);
        const value = num(row[ys[0]]);
        if (value == null) continue;
        if (!by.has(xv)) by.set(xv, new Map());
        by.get(xv)!.set(name, value);
        if (!names.includes(name)) names.push(name);
      }
      const axis = [...by.keys()];
      return {
        tooltip: { trigger: "axis" },
        legend: { data: names },
        xAxis: { type: "category", data: axis },
        yAxis: { type: "value" },
        series: names.map((name) => ({
          type: "bar",
          stack: "proof",
          name,
          data: axis.map((xv) => by.get(xv)?.get(name) ?? 0),
        })),
      };
    }
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ys },
      xAxis: { type: "category", data: cats },
      yAxis: { type: "value" },
      series: ys.map((name) => ({
        type: "bar",
        stack: "proof",
        name,
        data: rows.map((row) => num(row[name]) ?? 0),
      })),
    };
  }

  if (kind === "multi_line") {
    if (seriesName) {
      const names: string[] = [];
      const axis: string[] = [];
      for (const row of rows) {
        const xv = label(row[xKey]);
        if (!axis.includes(xv)) axis.push(xv);
      }
      const by = new Map<string, Map<string, number>>();
      for (const row of rows) {
        const name = label(row[seriesName]);
        const value = num(row[ys[0]]);
        if (value == null) continue;
        if (!by.has(name)) {
          by.set(name, new Map());
          names.push(name);
        }
        by.get(name)!.set(label(row[xKey]), value);
      }
      return {
        tooltip: { trigger: "axis" },
        legend: { data: names },
        xAxis: { type: "category", data: axis },
        yAxis: { type: "value" },
        series: names.map((name) => ({
          type: "line",
          name,
          data: axis.map((xv) => by.get(name)?.get(xv) ?? null),
        })),
      };
    }
    return {
      tooltip: { trigger: "axis" },
      legend: { data: ys },
      xAxis: { type: "category", data: cats },
      yAxis: { type: "value" },
      series: ys.map((name) => ({
        type: "line",
        name,
        data: rows.map((row) => num(row[name])),
      })),
    };
  }

  const values = rows.map((row) => num(row[ys[0]]) ?? 0);
  const horizontal = kind === "hbar";
  return {
    tooltip: { trigger: "axis" },
    xAxis: horizontal ? { type: "value" } : { type: "category", data: cats },
    yAxis: horizontal ? { type: "category", data: cats } : { type: "value" },
    series: [
      {
        type: kind === "line" ? "line" : "bar",
        data: values,
      },
    ],
  };
}

/** Returns a dispose function, or null when this spec should use SimpleChart. */
export function mountChart(
  el: HTMLElement,
  chart: ResolvedChart,
  rows: Record<string, unknown>[],
): (() => void) | null {
  const option = optionOf(chart, rows);
  if (!option) return null;
  const inst = echarts.init(el);
  inst.setOption(option);
  const onResize = () => inst.resize();
  window.addEventListener("resize", onResize);
  return () => {
    window.removeEventListener("resize", onResize);
    inst.dispose();
  };
}
