import { useEffect, useRef, useState } from "react";
import {
  CREAM,
  caption,
  echartsOption,
  formatTotal,
  prepare,
  sparklinePoints,
  tableGroups,
  type Theme,
} from "./netieChartDraw";
import type { NetieChartSpec } from "./netieChartSpec";

type Props = {
  spec: NetieChartSpec;
  rows: Record<string, unknown>[];
};

function readTheme(el: HTMLElement | null): Theme {
  if (!el || typeof getComputedStyle === "undefined") return CREAM;
  const s = getComputedStyle(el);
  const pick = (name: string, fallback: string) => s.getPropertyValue(name).trim() || fallback;
  return {
    ink: pick("--color-ink", CREAM.ink),
    muted: pick("--color-ink-muted", CREAM.muted),
    accent: pick("--color-accent", CREAM.accent),
    warn: pick("--color-warn", CREAM.warn),
    ok: pick("--color-badge-ok", CREAM.ok),
    danger: pick("--color-danger", CREAM.danger),
    line: pick("--color-line", CREAM.line),
  };
}

/**
 * Finding as the title, KPI strip, chart beside insight cards (owner + action).
 * Draws from the full stored result. Downsample is for drawing only.
 */
export function NetieChartRefuse({ error }: { error: string }) {
  return (
    <p data-testid="netie-chart-error" className="mt-4 text-sm text-[var(--color-danger)]">
      {error}
    </p>
  );
}

export function NetieChart({ spec, rows }: Props) {
  const host = useRef<HTMLDivElement | null>(null);
  const plot = useRef<HTMLDivElement | null>(null);
  const [ready, setReady] = useState(false);
  const prepared = prepare(spec, rows);

  useEffect(() => {
    const option = echartsOption(spec, prepare(spec, rows), readTheme(host.current));
    const el = plot.current;
    if (!el || !option) {
      setReady(true);
      return;
    }
    let stop: (() => void) | undefined;
    let live = true;
    void import("./netieChartEcharts").then((mod) => {
      if (!live || !plot.current) return;
      stop = mod.mountChart(plot.current, option);
      setReady(true);
    });
    return () => {
      live = false;
      stop?.();
    };
    // Rows are the stored result. Length plus result_id is the draw identity.
  }, [spec.result_id, spec.type, spec.title, spec.x, spec.y.join("|"), spec.series, rows.length]);

  const insights = spec.insights;
  const kpis = prepared.kpis;

  return (
    <div
      ref={host}
      data-testid="netie-chart"
      data-chart-type={spec.type}
      data-result-id={spec.result_id}
      data-chart-ready={ready ? "1" : "0"}
      className="mt-4 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-3"
    >
      <h2
        data-testid="netie-chart-title"
        className="font-display text-lg font-semibold text-[var(--color-ink)]"
      >
        {spec.title}
      </h2>
      {kpis.length > 0 ? (
        <ul
          data-testid="netie-kpi-strip"
          className="mt-3 grid grid-cols-2 gap-2 lg:grid-cols-4"
        >
          {kpis.map((kpi) => (
            <li
              key={kpi.label}
              className="border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2"
            >
              <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
                {kpi.label}
              </p>
              <p className="mt-1 text-xl font-semibold tabular-nums text-[var(--color-ink)]">
                {formatTotal(kpi.value)}
              </p>
            </li>
          ))}
        </ul>
      ) : null}

      <div className={`mt-3 ${insights.length ? "lg:grid lg:grid-cols-[minmax(0,1fr)_16rem] lg:gap-3" : ""}`}>
        <div>
          {spec.type === "kpi" ? (
            <p data-testid="netie-kpi-card" className="py-6 text-center text-4xl font-semibold tabular-nums">
              {formatTotal(prepared.kpis[0]?.value ?? 0)}
            </p>
          ) : spec.type === "table_sparkline" ? (
            <SparkTable spec={spec} prepared={prepared} />
          ) : (
            <div
              ref={plot}
              data-testid="netie-chart-plot"
              className="h-56 w-full max-lg:h-48"
            />
          )}
          <p data-testid="netie-chart-caption" className="mt-2 text-xs text-[var(--color-ink-muted)]">
            {caption(prepared, spec.type)}
          </p>
        </div>
        {insights.length > 0 ? (
          <ul data-testid="netie-insight-cards" className="mt-3 space-y-2 lg:mt-0">
            {insights.map((card, i) => (
              <li
                key={`${card.text}-${i}`}
                className="border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2"
              >
                <p className="text-sm text-[var(--color-ink)]">{card.text}</p>
                <p className="mt-2 text-xs text-[var(--color-ink-muted)]">
                  {card.owner ? <span data-testid="netie-insight-owner">{card.owner}</span> : null}
                  {card.owner && card.action ? " - " : null}
                  {card.action ? <span data-testid="netie-insight-action">{card.action}</span> : null}
                </p>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </div>
  );
}

function SparkTable({
  spec,
  prepared,
}: {
  spec: NetieChartSpec;
  prepared: ReturnType<typeof prepare>;
}) {
  const groups = tableGroups(spec, prepared);
  return (
    <table data-testid="netie-spark-table" className="w-full text-sm">
      <thead>
        <tr className="text-left text-[11px] uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          <th className="pb-1 pr-4 font-semibold">{spec.labels.x ?? spec.x}</th>
          <th className="pb-1 pr-4 text-right font-semibold">{spec.labels.y ?? spec.y[0]}</th>
          <th className="pb-1 font-semibold">trend</th>
        </tr>
      </thead>
      <tbody>
        {groups.map((row) => (
          <tr key={row.label} className="border-t border-[var(--color-line)]">
            <td className="py-1 pr-4">{row.label}</td>
            <td className="py-1 pr-4 text-right tabular-nums">{formatTotal(row.value)}</td>
            <td className="py-1">
              <svg viewBox="0 0 40 16" className="h-4 w-10" aria-hidden="true">
                <polyline
                  fill="none"
                  stroke="var(--color-accent)"
                  strokeWidth="1.5"
                  points={sparklinePoints(row.spark)}
                />
              </svg>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
