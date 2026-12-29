import { useCallback, useEffect, useRef, useState } from "react";
import { PromoteReceiptPanel } from "@/components/PromoteReceiptPanel";
import { useFeature } from "@/lib/features";
import {
  applyBlocked,
  applyFixes,
  CleanRefused,
  conservationLine,
  defaultPicks,
  fetchTableView,
  figureLine,
  findingPlan,
  findingTitle,
  orderWords,
  progressLine,
  readLook,
  reasonWords,
  refusalProblem,
  rowsWord,
  shownValue,
  startLook,
  stepWords,
  undoFixes,
  type ApplyResult,
  type CleanProblem,
  type Figure,
  type Finding,
  type ScanJob,
  type TableProgress,
  type TableView,
  type UndoResult,
} from "@/lib/spaceClean";

const HEAD =
  "text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]";
const PLAIN =
  "border border-[var(--color-line)] px-3 py-1.5 text-xs text-[var(--color-ink)] hover:border-[var(--color-accent)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] disabled:opacity-50 max-lg:min-h-11";
const MAIN =
  "border border-[var(--color-accent)] bg-[var(--color-accent)] px-3 py-1.5 text-xs font-medium text-[var(--color-on-accent)] hover:opacity-90 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] disabled:opacity-50 max-lg:min-h-11";

/** How often the page asks how far the look has got. The numbers are the server's. */
const ASK_AGAIN_MS = 800;

function asProblem(e: unknown): CleanProblem {
  return e instanceof CleanRefused ? e.problem : refusalProblem(0, null);
}

export function ProblemLine({ problem }: { problem: CleanProblem }) {
  return (
    <div
      role="alert"
      data-testid="clean-problem"
      data-code={problem.code}
      className="mt-3 border border-[var(--color-danger)]/40 px-3 py-2 text-sm"
    >
      <p className="font-medium text-[var(--color-danger)]">{problem.said}</p>
      <p className="mt-1 text-[var(--color-ink)]">{problem.fix}</p>
    </div>
  );
}

/** One table while it is read: the step, rows read so far, and a bar that only moves
 * when the server says more rows were read. No motion with reduced motion. */
export function TableProgressRow({ t }: { t: TableProgress }) {
  const total = t.rows_total ?? 0;
  const share = t.state === "done" ? 100 : total > 0 ? Math.round((100 * t.rows_read) / total) : 0;
  return (
    <li data-testid="clean-progress-row" data-state={t.state} className="py-2">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 text-sm">
        <span className="min-w-0 break-words font-medium text-[var(--color-ink)]">{t.table}</span>
        <span className="text-xs tabular-nums text-[var(--color-ink-muted)]">
          {stepWords(t)} · {progressLine(t)}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={`${t.table}: ${progressLine(t)}`}
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={t.rows_read}
        className="mt-1 h-1 w-full bg-[var(--color-line)]"
      >
        <div
          className={`h-1 ${t.state === "failed" ? "bg-[var(--color-danger)]" : "bg-[var(--color-accent)]"} transition-[width] duration-700 ease-out motion-reduce:transition-none motion-reduce:duration-0`}
          style={{ width: `${share}%` }}
        />
      </div>
      {t.state === "failed" && t.problem ? (
        <p className="mt-1 text-xs text-[var(--color-ink)]">{t.problem.fix}</p>
      ) : null}
    </li>
  );
}

export function LookProgress({ job }: { job: ScanJob }) {
  const done = job.tables.filter((t) => t.state === "done").length;
  return (
    <div data-testid="clean-progress" aria-live="polite">
      <p className="text-sm text-[var(--color-ink)]">
        {job.state === "done"
          ? `Checked ${done} of ${job.tables.length} ${job.tables.length === 1 ? "table" : "tables"}.`
          : `Reading ${job.tables.length === 1 ? "1 table" : `${job.tables.length} tables`}, one at a time.`}
      </p>
      <ul className="mt-1 divide-y divide-[var(--color-line)]">
        {job.tables.map((t) => (
          <TableProgressRow key={t.table} t={t} />
        ))}
      </ul>
    </div>
  );
}

function Example({ f }: { f: Finding }) {
  if (f.detail?.example_withheld) {
    return (
      <p className="mt-1 text-xs text-[var(--color-ink-muted)]">
        No example is shown: this column holds personal data.
      </p>
    );
  }
  if (!f.before) return null;
  return (
    <p className="mt-1 break-words text-xs text-[var(--color-ink)]" data-testid="clean-example">
      <span className="text-[var(--color-ink-muted)]">Example: </span>
      <span>{shownValue(f.before)}</span>
      {f.after != null ? (
        <>
          <span aria-hidden="true"> → </span>
          <span className="sr-only"> becomes </span>
          <span>{shownValue(f.after)}</span>
        </>
      ) : null}
    </p>
  );
}

export function FindingItem({
  f,
  picked,
  choice,
  onPick,
  onChoose,
}: {
  f: Finding;
  picked: boolean;
  choice: string | undefined;
  onPick: (id: string, on: boolean) => void;
  onChoose: (id: string, order: string) => void;
}) {
  const box = f.action === "fix" || f.action === "set_aside";
  const inputId = `clean-${f.id}`;
  return (
    <li data-testid="clean-finding" data-kind={f.kind} className="py-3">
      <div className="flex items-start gap-3">
        {box ? (
          <input
            id={inputId}
            type="checkbox"
            className="mt-1 max-lg:h-5 max-lg:w-5"
            checked={picked}
            onChange={(e) => onPick(f.id, e.target.checked)}
          />
        ) : (
          <span className="mt-1 w-[13px] shrink-0" aria-hidden="true" />
        )}
        <div className="min-w-0 flex-1">
          <label htmlFor={box ? inputId : undefined} className="block text-sm font-medium text-[var(--color-ink)]">
            {findingTitle(f)}
            {f.new_since_apply ? (
              <span className="ml-2 border border-[var(--color-warn)] px-1 text-[11px] font-normal text-[var(--color-warn)]">
                New since you applied
              </span>
            ) : null}
          </label>
          <p className="mt-0.5 text-xs text-[var(--color-ink-muted)]">{findingPlan(f)}</p>
          <Example f={f} />
          {f.action === "ask" ? (
            <fieldset className="mt-2">
              <legend className="text-xs text-[var(--color-ink)]">
                How should {f.before ? shownValue(f.before) : "these dates"} be read?
              </legend>
              <div className="mt-1 flex flex-wrap gap-x-4 gap-y-2">
                {Object.entries(f.choices).map(([order, reading]) => (
                  <label key={order} className="flex items-center gap-2 text-xs text-[var(--color-ink)] max-lg:min-h-11">
                    <input
                      type="radio"
                      name={inputId}
                      value={order}
                      checked={choice === order}
                      onChange={() => onChoose(f.id, order)}
                    />
                    {orderWords(order)}
                    {reading ? <span className="text-[var(--color-ink-muted)]">({reading})</span> : null}
                  </label>
                ))}
              </div>
            </fieldset>
          ) : null}
        </div>
      </div>
    </li>
  );
}

export function FigureLine({ label, figure }: { label: string; figure: Figure }) {
  return (
    <p data-testid="clean-figure" className="text-sm text-[var(--color-ink)]">
      <span className="text-[var(--color-ink-muted)]">{label}: </span>
      {figureLine(figure)}
    </p>
  );
}

export function ApplyOutcome({ result }: { result: ApplyResult }) {
  return (
    <div data-testid="clean-applied" className="mt-3 border border-[var(--color-line)] px-3 py-2 text-sm">
      <p className="font-medium text-[var(--color-ink)]" data-testid="clean-conservation">
        {conservationLine(result)}
      </p>
      {result.set_aside.length ? (
        <ul className="mt-1 list-disc pl-5 text-xs text-[var(--color-ink)]" data-testid="clean-set-aside">
          {result.set_aside.map((s) => (
            <li key={`${s.reason}:${s.column ?? ""}`}>
              {rowsWord(s.rows)} set aside: {reasonWords(s)}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-1 text-xs text-[var(--color-ink-muted)]">No row was set aside.</p>
      )}
      <p className="mt-2 text-xs text-[var(--color-ink-muted)]">
        Set-aside rows are kept, as they were, in {result.aside_table}. {result.table} itself was not changed.
      </p>
      <div className="mt-2 space-y-1">
        <FigureLine label="Before" figure={result.figure_before} />
        <FigureLine label="Now" figure={result.figure_after} />
      </div>
      <PromoteReceiptPanel state={result.receipt} />
    </div>
  );
}

export function TableFindings({
  view,
  busy,
  onApply,
  onUndo,
}: {
  view: TableView;
  busy: boolean;
  onApply: (fixes: string[], choices: Record<string, string>) => void;
  onUndo: () => void;
}) {
  const findings = view.scan?.findings ?? [];
  const [picked, setPicked] = useState<Set<string>>(() => defaultPicks(findings));
  const [choices, setChoices] = useState<Record<string, string>>({});
  const blocked = applyBlocked(findings, picked, choices);
  const applied = view.applied?.state === "applied";
  const pick = (id: string, on: boolean) => {
    const next = new Set(picked);
    if (on) next.add(id);
    else next.delete(id);
    setPicked(next);
  };
  const choose = (id: string, order: string) => {
    setChoices({ ...choices, [id]: order });
    setPicked(new Set(picked).add(id));
  };
  return (
    <div data-testid="clean-table" className="mt-3">
      <FigureLine label="This Space reads" figure={view.figure} />
      {view.scan == null ? (
        <p className="mt-2 text-sm text-[var(--color-ink-muted)]">
          DMS has not looked at this table since it last started. Press Look at the data.
        </p>
      ) : findings.length === 0 ? (
        <p className="mt-2 text-sm text-[var(--color-ink)]" data-testid="clean-nothing">
          Nothing to fix in {rowsWord(view.scan.rows)}.
        </p>
      ) : (
        <>
          <p className="mt-2 text-sm text-[var(--color-ink)]">
            Proposed for {view.scan.relation} ({rowsWord(view.scan.rows)}). Nothing changes until you press Apply.
          </p>
          <ul className="divide-y divide-[var(--color-line)]">
            {findings.map((f) => (
              <FindingItem
                key={f.id}
                f={f}
                picked={picked.has(f.id)}
                choice={choices[f.id]}
                onPick={pick}
                onChoose={choose}
              />
            ))}
          </ul>
        </>
      )}
      {view.scan?.not_checked.length ? (
        <p className="mt-2 text-xs text-[var(--color-ink-muted)]" data-testid="clean-not-checked">
          Not checked yet: one thing spelled several ways (for example KL and Kuala Lumpur). That needs the
          value mapping store of dms#1121.
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {findings.length ? (
          <button
            type="button"
            className={MAIN}
            disabled={busy || blocked != null}
            onClick={() => onApply([...picked], choices)}
          >
            {busy ? "Applying…" : `Apply ${picked.size} ${picked.size === 1 ? "fix" : "fixes"}`}
          </button>
        ) : null}
        {applied ? (
          <button type="button" className={PLAIN} disabled={busy} onClick={onUndo}>
            Undo the cleaning
          </button>
        ) : null}
        {blocked && findings.length ? (
          <span className="text-xs text-[var(--color-ink-muted)]">{blocked}</span>
        ) : null}
      </div>
    </div>
  );
}

/** The cleaning panel of one Space. Renders nothing while DMS_SPACE_CLEAN is off. */
export function SpaceCleanPanel({ spaceId }: { spaceId: string | null }) {
  const on = useFeature("space_clean");
  if (!on || !spaceId) return null;
  return <CleanPanel spaceId={spaceId} />;
}

function CleanPanel({ spaceId }: { spaceId: string }) {
  const [job, setJob] = useState<ScanJob | null>(null);
  const [problem, setProblem] = useState<CleanProblem | null>(null);
  const [table, setTable] = useState<string | null>(null);
  const [view, setView] = useState<TableView | null>(null);
  const [result, setResult] = useState<ApplyResult | null>(null);
  const [undone, setUndone] = useState<UndoResult | null>(null);
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const follow = useCallback(
    async (started: ScanJob) => {
      let now = started;
      setJob(now);
      while (alive.current && now.state !== "done") {
        await new Promise((r) => setTimeout(r, ASK_AGAIN_MS));
        if (!alive.current) return;
        now = await readLook(spaceId, now.job_id);
        setJob(now);
      }
      const first = now.tables.find((t) => t.state === "done" && (t.result?.findings.length ?? 0) > 0);
      if (first && alive.current) setTable(first.table);
    },
    [spaceId],
  );

  const look = async () => {
    setProblem(null);
    setResult(null);
    setUndone(null);
    setView(null);
    setTable(null);
    try {
      await follow(await startLook(spaceId));
    } catch (e) {
      setProblem(asProblem(e));
    }
  };

  useEffect(() => {
    if (!table) return;
    let gone = false;
    fetchTableView(spaceId, table)
      .then((v) => !gone && setView(v))
      .catch((e) => !gone && setProblem(asProblem(e)));
    return () => {
      gone = true;
    };
  }, [spaceId, table, result, undone]);

  const apply = async (fixes: string[], choices: Record<string, string>) => {
    if (!table) return;
    setBusy(true);
    setProblem(null);
    setUndone(null);
    try {
      setResult(await applyFixes(spaceId, table, fixes, choices));
    } catch (e) {
      setProblem(asProblem(e));
    } finally {
      setBusy(false);
    }
  };

  const undo = async () => {
    if (!table) return;
    setBusy(true);
    setProblem(null);
    try {
      setUndone(await undoFixes(spaceId, table));
      setResult(null);
    } catch (e) {
      setProblem(asProblem(e));
    } finally {
      setBusy(false);
    }
  };

  const running = job != null && job.state !== "done";
  const checked = job?.tables.filter((t) => t.state === "done") ?? [];
  return (
    <section data-testid="space-clean" className="mt-6 border border-[var(--color-line)] bg-[var(--color-panel)] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className={HEAD}>Clean the data</h2>
          <p className="mt-1 text-sm text-[var(--color-ink)]">
            DMS reads every table this Space can see and proposes fixes. Nothing changes until you press Apply,
            and Undo puts it back.
          </p>
        </div>
        <button type="button" className={MAIN} disabled={running || busy} onClick={look}>
          {running ? "Reading…" : job ? "Look again" : "Look at the data"}
        </button>
      </div>
      {problem ? <ProblemLine problem={problem} /> : null}
      {job ? (
        <div className="mt-3">
          <LookProgress job={job} />
        </div>
      ) : null}
      {checked.length > 0 && !running ? (
        <div className="mt-4">
          <label className="block text-xs text-[var(--color-ink-muted)]" htmlFor="clean-pick-table">
            Table
          </label>
          <select
            id="clean-pick-table"
            className="mt-1 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-sm text-[var(--color-ink)] max-lg:min-h-11"
            value={table ?? ""}
            onChange={(e) => {
              setResult(null);
              setUndone(null);
              setView(null);
              setTable(e.target.value || null);
            }}
          >
            <option value="">Choose a table</option>
            {checked.map((t) => (
              <option key={t.table} value={t.table}>
                {t.table} — {t.result?.findings.length ?? 0} to look at
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {view && view.table === table ? (
        <TableFindings key={`${view.table}:${view.scan?.scanned_at ?? ""}:${view.applied?.run_id ?? ""}`} view={view} busy={busy} onApply={apply} onUndo={undo} />
      ) : null}
      {result ? <ApplyOutcome result={result} /> : null}
      {undone ? (
        <div data-testid="clean-undone" className="mt-3 border border-[var(--color-line)] px-3 py-2 text-sm">
          <p className="font-medium text-[var(--color-ink)]">The cleaning was undone.</p>
          <FigureLine label="Before" figure={undone.figure_before} />
          <FigureLine label="Now" figure={undone.figure_after} />
        </div>
      ) : null}
    </section>
  );
}
