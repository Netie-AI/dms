import { useId, useMemo, useState, type KeyboardEvent } from "react";
import { copyText } from "@/lib/copilotPrompts";
import { NOT_STAMPED, readStamp, stampSlotsFor } from "@/components/studio/stamps";
import { ProofChart } from "./chartAdapter";
import { displaySql } from "./displaySafe";
import { ProofTable } from "./ProofTable";
import { listRows, resolvePanelChart, type ChartEnvelope } from "./resolveChart";
import { sourceGroups } from "./sources";
import {
  defaultProofTab,
  PROOF_TAB_LABEL,
  PROOF_TABS,
  tabFromKey,
  type ProofTab,
} from "./tabs";

type Envelope = ChartEnvelope & {
  text?: string | null;
  sql_used?: string | null;
  rows?: Record<string, unknown>[] | null;
  as_of?: string | null;
  route?: string | null;
  served_provider?: string | null;
  served_model?: string | null;
  served_attribution?: string | null;
  ask_mode?: string | null;
  answer_id?: string | null;
  contributing_sources?: unknown;
};

type Props = {
  envelope: Envelope;
  /** When false, the panel still resolves the spec for equality but does not draw a second chart. */
  showChart?: boolean;
};

function sqlOf(envelope: Envelope): string {
  if (typeof envelope.sql_used !== "string") return "";
  return displaySql(envelope.sql_used);
}

export function ProofPanel({ envelope, showChart = true }: Props) {
  const rows = listRows(envelope.rows);
  const sql = sqlOf(envelope);
  const spec = resolvePanelChart(envelope, rows);
  const [tab, setTab] = useState<ProofTab>(() => defaultProofTab(rows.length > 0, sql.length > 0));
  const [copied, setCopied] = useState(false);
  const baseId = useId();
  const groups = useMemo(() => {
    const members = new Set<string>();
    for (const row of rows) {
      for (const key of Object.keys(row)) members.add(key);
    }
    return sourceGroups(envelope, members);
  }, [envelope, rows]);
  const stamps = useMemo(
    () =>
      stampSlotsFor(envelope)
        .map((slot) => ({ slot, value: readStamp(envelope, slot) }))
        .filter((row) => row.value !== NOT_STAMPED),
    [envelope],
  );

  function onTabKey(event: KeyboardEvent<HTMLButtonElement>) {
    const next = tabFromKey(tab, event.key);
    if (next === tab) return;
    event.preventDefault();
    setTab(next);
    const node = event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(
      `[data-proof-tab="${next}"]`,
    );
    node?.focus();
  }

  return (
    <section
      data-testid="proof-panel"
      data-chart-kind={spec?.kind ?? ""}
      className="mt-4 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-3 py-3"
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
        Proof
      </p>
      {showChart && spec ? <ProofChart chart={spec} rows={rows} /> : null}
      <div role="tablist" aria-label="Proof" className="mt-3 flex flex-wrap gap-1">
        {PROOF_TABS.map((id) => {
          const selected = tab === id;
          return (
            <button
              key={id}
              type="button"
              role="tab"
              id={`${baseId}-tab-${id}`}
              data-proof-tab={id}
              data-testid={`proof-tab-${id}`}
              aria-selected={selected}
              aria-controls={`${baseId}-panel-${id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => setTab(id)}
              onKeyDown={onTabKey}
              className={
                selected
                  ? "border border-[var(--color-accent)] bg-[var(--color-panel)] px-2 py-1 text-xs text-[var(--color-ink)]"
                  : "border border-[var(--color-line)] bg-[var(--color-panel)] px-2 py-1 text-xs text-[var(--color-ink-muted)]"
              }
            >
              {PROOF_TAB_LABEL[id]}
            </button>
          );
        })}
      </div>

      <div
        role="tabpanel"
        id={`${baseId}-panel-data`}
        aria-labelledby={`${baseId}-tab-data`}
        hidden={tab !== "data"}
        data-testid="proof-panel-data"
      >
        <ProofTable rows={rows} answerId={envelope.answer_id ?? undefined} />
      </div>

      <div
        role="tabpanel"
        id={`${baseId}-panel-query`}
        aria-labelledby={`${baseId}-tab-query`}
        hidden={tab !== "query"}
        data-testid="proof-panel-query"
      >
        <div className="mt-2 flex items-center justify-between gap-2">
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
            Query
          </p>
          {sql ? (
            <button
              type="button"
              data-testid="proof-sql-copy"
              onClick={() => {
                void copyText(sql).then((ok) => {
                  if (!ok) return;
                  setCopied(true);
                  window.setTimeout(() => setCopied(false), 1200);
                });
              }}
              className="border border-[var(--color-line)] bg-[var(--color-panel)] px-2 py-1 text-xs text-[var(--color-ink)]"
            >
              {copied ? "Copied" : "Copy"}
            </button>
          ) : null}
        </div>
        {sql ? (
          <pre
            data-testid="proof-sql"
            className="mt-2 overflow-x-auto border border-[var(--color-line)] bg-[var(--color-paper)] p-3 font-mono text-xs text-[var(--color-ink)]"
          >
            {sql}
          </pre>
        ) : (
          <p data-testid="proof-sql-missing" className="mt-2 text-xs text-[var(--color-ink-muted)]">
            no SQL
          </p>
        )}
      </div>

      <div
        role="tabpanel"
        id={`${baseId}-panel-stats`}
        aria-labelledby={`${baseId}-tab-stats`}
        hidden={tab !== "stats"}
        data-testid="proof-panel-stats"
      >
        <dl className="mt-2 grid gap-1 text-xs">
          <Stat label="rows" value={String(rows.length)} />
          <Stat
            label="columns"
            value={rows[0] ? String(Object.keys(rows[0]).length) : "0"}
          />
          {typeof envelope.as_of === "string" && envelope.as_of ? (
            <Stat label="as_of" value={envelope.as_of} />
          ) : null}
          {typeof envelope.route === "string" && envelope.route ? (
            <Stat label="served path" value={envelope.route} />
          ) : null}
          {typeof envelope.ask_mode === "string" && envelope.ask_mode ? (
            <Stat label="ask_mode" value={envelope.ask_mode} />
          ) : null}
          {stamps.map(({ slot, value }) => (
            <Stat key={slot.id} label={slot.label} value={value} stamp={slot.id} />
          ))}
        </dl>
      </div>

      <div
        role="tabpanel"
        id={`${baseId}-panel-sources`}
        aria-labelledby={`${baseId}-tab-sources`}
        hidden={tab !== "sources"}
        data-testid="proof-panel-sources"
      >
        {groups.looked ? (
          <>
            <SourceList title="Used" testId="proof-sources-used" sources={groups.used} />
            <SourceList title="Only looked at" testId="proof-sources-looked" sources={groups.looked} />
          </>
        ) : (
          <SourceList title="Sources" testId="proof-sources" sources={groups.used} />
        )}
      </div>
    </section>
  );
}

function Stat({
  label,
  value,
  stamp,
}: {
  label: string;
  value: string;
  stamp?: string;
}) {
  return (
    <div className="grid grid-cols-[11rem_1fr] gap-2">
      <dt className="text-[var(--color-ink-muted)]">{label}</dt>
      <dd data-stamp={stamp} className="break-all font-mono text-[var(--color-ink)]">
        {value}
      </dd>
    </div>
  );
}

function SourceList({
  title,
  testId,
  sources,
}: {
  title: string;
  testId: string;
  sources: { ref_id: string; container: string; member?: string }[];
}) {
  return (
    <div className="mt-2" data-testid={testId}>
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
        {title}
      </p>
      {sources.length === 0 ? (
        <p className="mt-1 text-xs text-[var(--color-ink-muted)]">None on this envelope.</p>
      ) : (
        <ul className="mt-1 grid gap-1 text-sm text-[var(--color-ink)]">
          {sources.map((src) => (
            <li key={src.ref_id} data-source-ref={src.ref_id}>
              {src.container}
              {src.member ? `.${src.member}` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
