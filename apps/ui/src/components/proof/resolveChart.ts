import { chartFromRows } from "@/components/studio/chartShape";
import { validateModelSpec, type ModelChartSpec } from "@/components/studio/chartSpec";
import type { ChartSpec } from "@/lib/types";

/** One chart object for the main answer and the proof panel. */
export type ResolvedChart = ChartSpec | ModelChartSpec;

export type ChartEnvelope = {
  chart?: ChartSpec | null;
  chart_spec?: unknown;
};

export function listRows(rows: unknown): Record<string, unknown>[] {
  if (!Array.isArray(rows)) return [];
  return rows.filter((row): row is Record<string, unknown> => !!row && typeof row === "object");
}

function servedChart(chart: ChartEnvelope["chart"]): ResolvedChart | null {
  if (!chart || typeof chart !== "object") return null;
  if (typeof chart.kind !== "string" || !chart.kind) return null;
  return chart;
}

/**
 * Precedence for the proof path (flag on):
 * 1. a user pick, when passed
 * 2. envelope.chart when it names a kind (the served chart on the envelope)
 * 3. validateModelSpec(chart_spec) (CHART-SPEC-01)
 * 4. chartFromRows (shape fallback)
 *
 * Main answer and proof panel both call this. SellAnswerCard keeps its own order.
 */
export function resolveChart(
  envelope: ChartEnvelope,
  rows: Record<string, unknown>[],
  pick?: ResolvedChart | null,
): ResolvedChart | null {
  if (pick) return pick;
  return servedChart(envelope.chart) ?? validateModelSpec(envelope.chart_spec, rows) ?? chartFromRows(rows);
}

/** Same function as resolveChart. Named so a test can lock main vs panel equality. */
export const resolveMainChart = resolveChart;
export const resolvePanelChart = resolveChart;
