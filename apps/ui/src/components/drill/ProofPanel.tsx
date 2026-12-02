import { useState } from "react";
import { displaySql } from "@/components/proof/displaySafe";
import { ProofDataTab } from "./ProofDataTab";
import { readFigureDrill, type FigureDrillEntry } from "@/lib/drillApi";

/** Query tab payload: #858 displaySql. Never raw sql_used. */
export function queryTabSql(sqlUsed: unknown): string {
  return typeof sqlUsed === "string" ? displaySql(sqlUsed) : "";
}

/** Inspector payload: figure_ref only. Never a drillthrough or permalink token. */
export function proofInspectorJson(
  drills: readonly FigureDrillEntry[],
  rowCount: number,
  sourceCount: number,
): Record<string, unknown> {
  return {
    figure_drill: drills.map((drill) => {
      const row: { figure_ref: string; row_count?: number } = { figure_ref: drill.figure_ref };
      if (drill.row_count !== undefined) row.row_count = drill.row_count;
      return row;
    }),
    row_count: rowCount,
    source_count: sourceCount,
  };
}

type Envelope = {
  values?: { id: string; value: number; label: string }[];
  sql_used?: string | null;
  rows?: Record<string, unknown>[] | null;
  contributing_sources?: { ref_id: string }[];
  figure_drill?: unknown;
};

type Tab = "data" | "query" | "stats" | "json";

const TABS: { id: Tab; label: string }[] = [
  { id: "data", label: "Data" },
  { id: "query", label: "Query" },
  { id: "stats", label: "Stats" },
  { id: "json", label: "JSON" },
];

type Props = {
  envelope: Envelope;
  onFigure: (entry: FigureDrillEntry) => void;
  /** Tests open Query so planted secrets would appear if unredacted. Default Data. */
  initialTab?: Tab;
};

/**
 * Grafana inspector tabs (pattern only, AGPL UI not copied).
 * Data is the working tab: figures that have figure_drill open rows.
 */
export function ProofPanel({ envelope, onFigure, initialTab = "data" }: Props) {
  const [tab, setTab] = useState<Tab>(initialTab);
  const values = Array.isArray(envelope.values) ? envelope.values : [];
  const drills = readFigureDrill(envelope);
  const sql = queryTabSql(envelope.sql_used);
  const rowCount = Array.isArray(envelope.rows) ? envelope.rows.length : 0;
  const sourceCount = Array.isArray(envelope.contributing_sources)
    ? envelope.contributing_sources.length
    : 0;
  const jsonBody = proofInspectorJson(drills, rowCount, sourceCount);

  return (
    <section
      data-testid="proof-panel"
      className="mt-4 border border-[var(--color-line)] bg-[var(--color-panel)]"
    >
      <div className="flex flex-wrap gap-1 border-b border-[var(--color-line)] px-2 pt-2">
        {TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            data-testid={`proof-tab-${item.id}`}
            aria-pressed={tab === item.id}
            onClick={() => setTab(item.id)}
            className={
              tab === item.id
                ? "min-h-11 border border-[var(--color-accent)] bg-[var(--color-accent-soft)] px-3 text-xs font-semibold text-[var(--color-ink)]"
                : "min-h-11 border border-transparent px-3 text-xs text-[var(--color-ink-muted)]"
            }
          >
            {item.label}
          </button>
        ))}
      </div>
      <div className="px-3 py-3">
        {tab === "data" ? (
          <ProofDataTab values={values} drills={drills} onFigure={onFigure} />
        ) : null}
        {tab === "query" ? (
          sql ? (
            <pre
              data-testid="proof-query"
              className="overflow-x-auto font-mono text-xs text-[var(--color-ink)]"
            >
              {sql}
            </pre>
          ) : (
            <p data-testid="proof-query-empty" className="text-sm text-[var(--color-ink-muted)]">
              no SQL
            </p>
          )
        ) : null}
        {tab === "stats" ? (
          <ul data-testid="proof-stats" className="space-y-1 text-sm text-[var(--color-ink)]">
            <li>Result rows on screen: {rowCount}</li>
            <li>Sources used: {sourceCount}</li>
            <li>Figures with rows: {drills.length}</li>
          </ul>
        ) : null}
        {tab === "json" ? (
          <pre
            data-testid="proof-json"
            className="overflow-x-auto font-mono text-xs text-[var(--color-ink-muted)]"
          >
            {JSON.stringify(jsonBody, null, 2)}
          </pre>
        ) : null}
      </div>
    </section>
  );
}
