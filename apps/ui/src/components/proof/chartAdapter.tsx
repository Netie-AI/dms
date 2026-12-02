import { useEffect, useRef, useState } from "react";
import { SimpleChart } from "@/components/SimpleChart";
import type { ResolvedChart } from "./resolveChart";

type Props = {
  chart: ResolvedChart;
  rows: Record<string, unknown>[];
};

/**
 * ECharts when the proof flag is on. SimpleChart is the fallback: bignum,
 * a spec ECharts cannot draw, or a load miss. Swap: turn this module back
 * to SimpleChart only.
 */
export function ProofChart({ chart, rows }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const [fallback, setFallback] = useState(chart.kind === "bignum");

  useEffect(() => {
    if (fallback) return;
    const el = host.current;
    if (!el) return;
    let dispose: (() => void) | undefined;
    let alive = true;
    void import("./echartsSetup")
      .then((mod) => {
        if (!alive || !host.current) return;
        dispose = mod.mountChart(host.current, chart, rows) ?? undefined;
        if (!dispose) setFallback(true);
      })
      .catch(() => {
        if (alive) setFallback(true);
      });
    return () => {
      alive = false;
      dispose?.();
    };
  }, [chart, rows, fallback]);

  if (fallback) {
    return (
      <div data-testid="proof-chart" data-chart-kind={chart.kind} data-chart-adapter="simple">
        <SimpleChart chart={chart} rows={rows} />
      </div>
    );
  }

  return (
    <div data-testid="proof-chart" data-chart-kind={chart.kind} data-chart-adapter="echarts" className="mt-4">
      <div ref={host} className="h-60 w-full" />
    </div>
  );
}
