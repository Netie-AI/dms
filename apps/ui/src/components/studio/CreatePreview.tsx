import { SimpleChart } from "@/components/SimpleChart";
import { chartFromRows } from "./chartShape";
import { validateModelSpec, type ModelChartSpec } from "./chartSpec";
import type { ChartSpec } from "@/lib/types";

export type CreatePart = {
  id: string;
  title: string;
  body?: string;
  sql?: string;
  rows?: Record<string, unknown>[];
  charts?: CreateChart[];
};

export type CreateChart = {
  label?: string;
  title?: string;
  type?: string;
  kind?: string;
  x?: string;
  series?: string[];
  y?: string[] | string;
  rows?: Record<string, unknown>[];
};

export type CreateArtifact = {
  kind?: string;
  title?: string;
  parts?: CreatePart[];
};

function asRows(value: unknown): Record<string, unknown>[] {
  if (!Array.isArray(value)) return [];
  const rows: Record<string, unknown>[] = [];
  for (const item of value) {
    if (item && typeof item === "object" && !Array.isArray(item)) {
      rows.push(item as Record<string, unknown>);
    }
  }
  return rows;
}

function kpi(rows: Record<string, unknown>[]): { label: string; value: string } | null {
  if (!rows.length) return null;
  const last = rows[rows.length - 1];
  for (const [key, value] of Object.entries(last)) {
    if (typeof value === "number" && Number.isFinite(value)) {
      return {
        label: key,
        value: new Intl.NumberFormat("en-MY", { maximumFractionDigits: 2 }).format(value),
      };
    }
  }
  return null;
}

export function chartFor(
  part: CreatePart,
  chart?: CreateChart,
): { chart: ChartSpec | ModelChartSpec; rows: Record<string, unknown>[] } | null {
  const rows = asRows(chart?.rows).length ? asRows(chart?.rows) : asRows(part.rows);
  if (!rows.length) return null;
  const kind = String(chart?.kind || chart?.type || "");
  const x = typeof chart?.x === "string" ? chart.x : "";
  const series = Array.isArray(chart?.series) ? chart.series : [];
  const yList = Array.isArray(chart?.y) ? chart.y : typeof chart?.y === "string" ? [chart.y] : series;
  const title = chart?.label || chart?.title || part.title;
  const seriesName = kind === "stacked" || kind === "multi_line" ? (series[0] ?? null) : null;
  const model = validateModelSpec(
    kind && x && yList.length ? { kind, x, y: yList, series: seriesName, title } : null,
    rows,
  );
  if (model) return { chart: { ...model, title }, rows };
  const guessed = chartFromRows(rows);
  if (!guessed) return null;
  return { chart: { ...guessed, title }, rows };
}

function Figure({ part, chart }: { part: CreatePart; chart?: CreateChart }) {
  const drawn = chartFor(part, chart);
  if (!drawn) return null;
  return (
    <figure className="create-figure">
      <SimpleChart chart={drawn.chart} rows={drawn.rows} />
    </figure>
  );
}

function PartBody({ part }: { part: CreatePart }) {
  const charts = part.charts ?? [];
  const rows = asRows(part.rows);
  const metric = kpi(rows);
  const auto = !charts.length && rows.length >= 2;
  return (
    <>
      {metric ? (
        <p className="create-kpi">
          <span>{metric.label}</span>
          <strong>{metric.value}</strong>
        </p>
      ) : null}
      {part.body ? <p className="create-copy">{part.body}</p> : null}
      {charts.length
        ? charts.map((chart, index) => (
            <Figure key={`${part.id}-c${index}`} part={part} chart={chart} />
          ))
        : auto ? <Figure part={part} /> : null}
    </>
  );
}

export function CreatePreview({
  kind,
  artifact,
  onPick,
}: {
  kind: string;
  artifact: CreateArtifact;
  onPick?: (id: string) => void;
}) {
  const parts = artifact.parts ?? [];
  const title = artifact.title || "Draft";
  const format = kind === "slides" || kind === "doc" || kind === "app" ? kind : "doc";

  function heading(part: CreatePart) {
    if (!onPick) return <h4>{part.title}</h4>;
    return (
      <h4>
        <button type="button" className="create-preview-pick" onClick={() => onPick(part.id)}>
          {part.title}
        </button>
      </h4>
    );
  }

  if (format === "slides") {
    return (
      <article className="create-preview is-slides" data-testid="create-preview" data-kind="slides">
        <header className="create-preview-head">
          <p className="create-kicker">Deck</p>
          <h3>{title}</h3>
        </header>
        <div className="create-slides">
          {parts.map((part, index) => (
            <section key={part.id} className="create-slide" data-testid="create-slide">
              <p className="create-slide-num">
                {index + 1} / {parts.length}
              </p>
              {heading(part)}
              <PartBody part={part} />
            </section>
          ))}
        </div>
      </article>
    );
  }

  if (format === "app") {
    return (
      <article className="create-preview is-app" data-testid="create-preview" data-kind="app">
        <header className="create-preview-head">
          <p className="create-kicker">App</p>
          <h3>{title}</h3>
        </header>
        <div className="create-app-grid">
          {parts.map((part) => (
            <section key={part.id} className="create-app-card" data-testid="create-app-card">
              {heading(part)}
              <PartBody part={part} />
            </section>
          ))}
        </div>
      </article>
    );
  }

  return (
    <article className="create-preview is-doc" data-testid="create-preview" data-kind="doc">
      <header className="create-preview-head">
        <p className="create-kicker">Brief</p>
        <h3>{title}</h3>
      </header>
      {parts.map((part) => (
        <section key={part.id} className="create-doc-section" data-testid="create-doc-section">
          {heading(part)}
          <PartBody part={part} />
        </section>
      ))}
    </article>
  );
}
