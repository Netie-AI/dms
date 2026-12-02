import { useId } from "react";
import type { ExplainAttempt, ExplainBlock } from "@/lib/explain";

const CHIP =
  "inline-flex min-h-[44px] items-center border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-sm text-[var(--color-ink)]";

const SQL_TOGGLE =
  "flex min-h-[44px] w-full cursor-pointer list-none items-center justify-between gap-2 px-3 text-left text-sm font-medium text-[var(--color-ink)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]";

function attemptTitle(attempt: ExplainAttempt): string {
  const parts = [`Attempt ${attempt.n}`];
  if (attempt.gate) parts.push(attempt.gate.replaceAll("_", " "));
  if (attempt.result) parts.push(attempt.result);
  return parts.join(" · ");
}

function AttemptRow({ attempt }: { attempt: ExplainAttempt }) {
  const sql = typeof attempt.sql === "string" ? attempt.sql : "";
  const rowsLabel =
    attempt.rows === null || attempt.rows === undefined ? "No rows" : `${attempt.rows} rows`;
  return (
    <li data-testid={`explain-attempt-${attempt.n}`} className="border border-[var(--color-line)]">
      <p className="px-3 pt-3 text-sm font-medium text-[var(--color-ink)]">{attemptTitle(attempt)}</p>
      {attempt.reason_text ? (
        <p data-testid={`explain-attempt-${attempt.n}-check`} className="px-3 pt-1 text-sm text-[var(--color-ink)]">
          {attempt.reason_text}
        </p>
      ) : null}
      <p className="px-3 pt-1 text-xs text-[var(--color-ink-muted)]">{rowsLabel}</p>
      {sql ? (
        <details data-testid={`explain-attempt-${attempt.n}-sql`} className="mt-2 border-t border-[var(--color-line)]">
          <summary className={SQL_TOGGLE}>SQL</summary>
          <pre className="overflow-x-auto bg-[var(--color-paper)] p-3 font-mono text-xs text-[var(--color-ink)]">
            {sql}
          </pre>
        </details>
      ) : null}
    </li>
  );
}

/** After the turn: what DMS understood, tried, and hid. Nothing if explain is absent. */
export function HowIGotHere({ explain }: { explain: ExplainBlock }) {
  const titleId = useId();
  return (
    <section
      data-testid="how-i-got-here"
      role="region"
      aria-labelledby={titleId}
      className="mt-3 max-w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-3"
    >
      <h2
        id={titleId}
        className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]"
      >
        How I got here
      </h2>
      <p data-testid="explain-understood" className="mt-2 break-words text-sm text-[var(--color-ink)]">
        {explain.understood}
      </p>
      {explain.ontology.length > 0 ? (
        <ul
          data-testid="explain-ontology"
          className="mt-3 flex flex-wrap gap-2"
          aria-label="Ontology"
        >
          {explain.ontology.map((hit) => (
            <li key={`${hit.kind}-${hit.id}`}>
              <span data-testid={`explain-chip-${hit.id}`} className={CHIP}>
                {hit.label}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {explain.tables.length > 0 ? (
        <p data-testid="explain-tables" className="mt-3 break-words text-sm text-[var(--color-ink)]">
          Tables: {explain.tables.join(", ")}
        </p>
      ) : null}
      {explain.row_count !== null ? (
        <p data-testid="explain-row-count" className="mt-1 text-sm text-[var(--color-ink)]">
          {explain.row_count} rows
        </p>
      ) : null}
      {explain.attempts.length > 0 ? (
        <ol data-testid="explain-attempts" className="mt-3 grid gap-2">
          {explain.attempts.map((attempt) => (
            <AttemptRow key={attempt.n} attempt={attempt} />
          ))}
        </ol>
      ) : null}
      {explain.stopped_because?.text ? (
        <p data-testid="explain-stopped" className="mt-3 text-sm text-[var(--color-ink)]">
          Why I stopped: {explain.stopped_because.text}
        </p>
      ) : null}
      {explain.missing.length > 0 ? (
        <ul data-testid="explain-missing" className="mt-3 list-disc pl-5 text-sm text-[var(--color-ink)]">
          {explain.missing.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : null}
      {explain.redacted.length > 0 ? (
        <ul
          data-testid="explain-redacted"
          className="mt-3 list-disc pl-5 text-sm text-[var(--color-ink-muted)]"
        >
          {explain.redacted.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}
