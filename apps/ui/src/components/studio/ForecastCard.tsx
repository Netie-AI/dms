import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { Readout, type Point } from "@/components/SimpleChart";
import { formatCellValue } from "@/lib/formatCellValue";
import { useMedia } from "@/lib/viewport";
import type { AnswerEnvelope } from "@/lib/types";
import { MlSteps, monthLabel, monthSpan, type MlStep } from "./MlSteps";

/**
 * Forecast in the chat (DMS_ML_STUDIO=1 and DMS_STUDIO_WORKFLOWS=1 on the API).
 *
 * The block shows only when the model declared, in its own run_sql call, that the
 * question wants a forecast: the envelope then carries ``forecast_request``. The
 * answer above stays the history with its own badge. This block is marked Forecast.
 * It starts one run on the server and shows the run record as the server writes it:
 * the SQL the model wrote, Netie's fitting script that ran, its output, the steps,
 * and a chart drawn in the page. No figure here is computed in the browser.
 */

export const FORECAST_RUNS_PATH = "/api/v1/studio/ml/forecasts";
export const ML_RUN_PATH = "/api/v1/studio/ml/runs";
const POLL_MS = 700;
/** The server closes a run after 120 s; this stops a client that never hears back. */
const MAX_POLLS = 260;

export type ForecastRequest = {
  month_column: string;
  value_column: string;
  months_ahead: number;
  sql: string;
  /** The month in two columns: this one holds the year. */
  year_column?: string;
};

export type PartMonth = {
  month: string;
  edge: "start" | "end" | string;
  day: string;
  missing_days: number;
  used: boolean;
};

export type ForecastRow = {
  month: string;
  part: "history" | "held_out" | "forecast" | string;
  actual: number | null;
  forecast: number | null;
  low: number | null;
  high: number | null;
};

export type ModelRow = {
  model: string;
  name: string;
  role: "baseline" | "candidate" | string;
  status: string;
  held_out_miss: number | null;
  held_out_months: string;
  picked: boolean;
  skipped_because?: string | null;
};

export type ForecastRun = {
  run_id: string;
  status: "queued" | "running" | "succeeded" | "refused" | "failed" | string;
  sql?: string;
  sql_author?: string;
  script?: { file: string; author: string; sha256: string; source: string };
  call?: string;
  steps?: MlStep[];
  output?: {
    status?: string;
    reason?: string | null;
    rows_read?: number;
    months?: { first: string; last: string; count: number } | null;
    part_months?: PartMonth[];
    days_known?: boolean;
    baseline?: string;
    winner?: string | null;
    why?: string | null;
    range_rule?: string;
  } | null;
  sentence?: string | null;
  /** Under the sentence: the likely range of each forecast month, from the run's rows. */
  range_sentence?: string | null;
  /** "How sure is this?": how far off it was on the test months, and the best simple guess. */
  sure?: string[] | null;
  rows?: ForecastRow[];
  model_rows?: ModelRow[];
  notes?: string[];
  /** Beside the score: the winner was picked on the months it is scored on. */
  score_note?: string | null;
  /** The table's own first and last date, read by the server. */
  dates?: { column?: string; first_day?: string | null; last_day?: string | null } | null;
};

export function forecastRequest(envelope: AnswerEnvelope): ForecastRequest | null {
  const raw = (envelope as unknown as { forecast_request?: unknown }).forecast_request;
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const names = ["month_column", "value_column", "sql"] as const;
  if (names.some((key) => typeof r[key] !== "string" || !r[key])) return null;
  if (typeof r.months_ahead !== "number") return null;
  return r as unknown as ForecastRequest;
}

export function storageKey(answerId: string): string {
  return `dms.forecast.${answerId}`;
}

function remembered(answerId: string): string | null {
  try {
    return window.sessionStorage.getItem(storageKey(answerId));
  } catch {
    return null;
  }
}

function remember(answerId: string, runId: string): void {
  try {
    window.sessionStorage.setItem(storageKey(answerId), runId);
  } catch {
    /* a private window keeps no record: the run still shows */
  }
}

/** One plain sentence for a failed request: what happened, what to do. */
export function startError(status: number, detail: string): string {
  if (status === 429) return "Two forecasts are already running. Wait a moment, then ask again.";
  if (status === 404 && detail === "space_not_found") {
    return "This Space was not found, so no forecast was run. Open the Space again, then ask again.";
  }
  if (status === 404) return "Forecasts are switched off here. Ask an administrator to turn them on.";
  if (status === 403) return `This forecast was not allowed (${detail || "refused"}). Ask an administrator.`;
  if (status === 422) return "The answer did not hold a usable history for a forecast. Ask again.";
  return `The forecast could not start (HTTP ${status}). Ask again.`;
}

async function detailOf(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    return typeof body.detail === "string" ? body.detail : "";
  } catch {
    return "";
  }
}

/** Starts of one answer's run still in flight, so a second mount does not start another. */
const STARTING = new Map<string, Promise<string>>();

async function startRun(
  answerId: string,
  spaceId: string,
  question: string,
  req: ForecastRequest,
): Promise<string> {
  const known = remembered(answerId);
  if (known) return known;
  const pending = STARTING.get(answerId);
  if (pending) return pending;
  const started = (async () => {
    const res = await fetch(FORECAST_RUNS_PATH, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        question: question || "Forecast",
        space_id: spaceId,
        sql: req.sql,
        month_column: req.month_column,
        value_column: req.value_column,
        months_ahead: req.months_ahead,
        ...(req.year_column ? { year_column: req.year_column } : {}),
      }),
    });
    if (!res.ok) throw new Error(startError(res.status, await detailOf(res)));
    const body = (await res.json()) as { run_id: string };
    remember(answerId, body.run_id);
    return body.run_id;
  })();
  STARTING.set(answerId, started);
  try {
    return await started;
  } finally {
    STARTING.delete(answerId);
  }
}

async function readRun(runId: string, spaceId: string): Promise<ForecastRun> {
  const res = await fetch(
    `${ML_RUN_PATH}/${encodeURIComponent(runId)}?space_id=${encodeURIComponent(spaceId)}`,
  );
  if (res.status === 404) throw new Error("This forecast run is no longer kept. Ask again to run it.");
  if (!res.ok) throw new Error(`The forecast could not be read (HTTP ${res.status}). Reload to try again.`);
  return (await res.json()) as ForecastRun;
}

export function isOpen(run: ForecastRun | null): boolean {
  return !run || run.status === "queued" || run.status === "running";
}

export function ForecastCard({
  envelope,
  spaceId,
  question,
}: {
  envelope: AnswerEnvelope;
  spaceId: string | null | undefined;
  question?: string;
}) {
  const req = forecastRequest(envelope);
  const space = spaceId || envelope.space_id || "";
  if (!req || !space || envelope.abstained) return null;
  return <ForecastRunner envelope={envelope} spaceId={space} question={question || ""} req={req} />;
}

function ForecastRunner({
  envelope,
  spaceId,
  question,
  req,
}: {
  envelope: AnswerEnvelope;
  spaceId: string;
  question: string;
  req: ForecastRequest;
}) {
  const [run, setRun] = useState<ForecastRun | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    void (async () => {
      try {
        const runId = await startRun(envelope.answer_id, spaceId, question, req);
        for (let i = 0; live && i < MAX_POLLS; i += 1) {
          const doc = await readRun(runId, spaceId);
          if (!live) return;
          setRun(doc);
          if (!isOpen(doc)) return;
          await new Promise<void>((resolve) => {
            timer = setTimeout(resolve, POLL_MS);
          });
        }
        if (live) setError("The forecast did not report back. Reload the page to read it again.");
      } catch (err) {
        if (live) {
          setError(err instanceof Error ? err.message : "The forecast could not start. Ask again.");
        }
      }
    })();
    return () => {
      live = false;
      if (timer) clearTimeout(timer);
    };
  }, [envelope.answer_id, spaceId, question, req]);

  return <ForecastCardView run={run} error={error} />;
}

function num(v: number | null | undefined): string {
  return typeof v === "number" && Number.isFinite(v) ? formatCellValue(v, 2) : "";
}

const SECTION =
  "mt-4 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-3 max-sm:px-2";
const KICKER = "text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]";
const BUTTON =
  "min-h-11 border border-[var(--color-line)] bg-[var(--color-paper)] px-3 text-sm font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] lg:min-h-9";

export function ForecastCardView({
  run,
  error,
  startOpen = false,
}: {
  run: ForecastRun | null;
  error: string | null;
  /** Show "How it was made", the code and the table at first. Tests and print views use it. */
  startOpen?: boolean;
}) {
  const [showCode, setShowCode] = useState(startOpen);
  const [showTable, setShowTable] = useState(startOpen);
  const [copied, setCopied] = useState<string | null>(null);
  const codeId = useId();
  const tableId = useId();
  const open = isOpen(run);
  // "How it was made" is open while the run goes on, so each step ticks off as the
  // server writes it, and folds once when the result is there. The person may open it.
  const [made, setMade] = useState(startOpen || open);
  const wasOpen = useRef(open);
  useEffect(() => {
    if (open) setMade(true);
    else if (wasOpen.current && !startOpen) setMade(false);
    wasOpen.current = open;
  }, [open, startOpen]);
  const rows = run?.rows ?? [];
  const drawn = run?.output?.status === "forecast";
  const models = run?.model_rows ?? [];
  const done = Boolean(run && !open);
  const sure = (run?.sure ?? []).filter(Boolean);

  async function copy(text: string, what: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(`${what} copied.`);
    } catch {
      setCopied("Copy is blocked here. Select the text and copy it by hand.");
    }
  }

  return (
    <section data-testid="forecast-card" aria-label="Forecast" className={SECTION}>
      <div className="flex flex-wrap items-center gap-2">
        <span
          data-testid="forecast-label"
          className="border border-[var(--color-accent)] px-2 py-0.5 text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-accent)]"
        >
          Forecast
        </span>
        <span className="text-xs text-[var(--color-ink-muted)]">
          Fitted by Netie&apos;s forecasting code from the history the AI model&apos;s SQL read.
          The answer above is that history.
        </span>
      </div>

      {error ? (
        <p data-testid="forecast-error" role="alert" className="mt-3 text-sm text-[var(--color-danger)]">
          {error}
        </p>
      ) : null}

      {done && run ? (
        <div data-testid="forecast-result" className="mt-3">
          <p data-testid="forecast-sentence" className="text-sm font-medium text-[var(--color-ink)]">
            {run.sentence}
          </p>
          {run.range_sentence ? (
            <p data-testid="forecast-range" className="mt-1 text-sm text-[var(--color-ink)]">
              {run.range_sentence}
            </p>
          ) : null}
          {(run.notes ?? []).map((note) => (
            <p key={note} data-testid="forecast-note" className="mt-1 text-xs text-[var(--color-ink-muted)]">
              {note}
            </p>
          ))}
        </div>
      ) : null}

      {done && rows.length > 0 ? <ForecastChart rows={rows} drawn={drawn} /> : null}

      {done && (sure.length > 0 || run?.score_note) ? (
        <div data-testid="forecast-sure" className="mt-3">
          <h3 className="text-sm font-semibold text-[var(--color-ink)]">How sure is this?</h3>
          {sure.map((line) => (
            <p key={line} className="mt-1 text-sm text-[var(--color-ink)]">
              {line}
            </p>
          ))}
          {run?.score_note ? (
            <p data-testid="forecast-score-note" className="mt-1 text-xs text-[var(--color-ink-muted)]">
              {run.score_note}
            </p>
          ) : null}
        </div>
      ) : null}

      {run || open ? (
        <details
          data-testid="forecast-made"
          className="mt-3 border-t border-[var(--color-line)] pt-2"
          open={made}
          onToggle={(e) => setMade((e.currentTarget as HTMLDetailsElement).open)}
        >
          <summary className="flex min-h-11 cursor-pointer list-none items-center gap-1.5 text-sm font-medium text-[var(--color-ink)] lg:min-h-9 [&::-webkit-details-marker]:hidden">
            <svg
              data-testid="forecast-made-arrow"
              data-open={made ? "true" : "false"}
              aria-hidden="true"
              focusable="false"
              width="12"
              height="12"
              viewBox="0 0 12 12"
              className={`shrink-0 transition-transform motion-reduce:transition-none ${made ? "rotate-90" : ""}`}
            >
              <path d="M4 2l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            How it was made
          </summary>
          <MlSteps steps={run?.steps ?? []} open={open && !error} />

          {done && models.length > 0 ? <ModelTable models={models} /> : null}

          {done && rows.length > 0 ? (
            <div className="mt-2">
              <button
                type="button"
                className={BUTTON}
                aria-expanded={showTable}
                aria-controls={tableId}
                onClick={() => setShowTable((v) => !v)}
              >
                {showTable ? "Hide the table" : "Show as a table"}
              </button>
              {showTable ? (
                <div id={tableId} className="mt-2 max-h-80 overflow-auto">
                  <table data-testid="forecast-table" className="w-full text-sm tabular-nums">
                    <caption className="sr-only">Months, actual values, forecast and range</caption>
                    <thead>
                      <tr className="text-left text-xs text-[var(--color-ink-muted)]">
                        <th scope="col" className="py-1 pr-2">Month</th>
                        <th scope="col" className="py-1 pr-2">Part</th>
                        <th scope="col" className="py-1 pr-2 text-right">Actual</th>
                        <th scope="col" className="py-1 pr-2 text-right">Forecast</th>
                        <th scope="col" className="py-1 pr-2 text-right">Low</th>
                        <th scope="col" className="py-1 text-right">High</th>
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((row) => (
                        <tr key={`${row.month}-${row.part}`} data-part={row.part} className="border-t border-[var(--color-line)]">
                          <th scope="row" className="py-1 pr-2 text-left font-normal">{monthLabel(row.month)}</th>
                          <td className="py-1 pr-2">{PART[row.part] ?? row.part}</td>
                          <td className="py-1 pr-2 text-right">{num(row.actual)}</td>
                          <td className="py-1 pr-2 text-right">{num(row.forecast)}</td>
                          <td className="py-1 pr-2 text-right">{num(row.low)}</td>
                          <td className="py-1 text-right">{num(row.high)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </div>
          ) : null}

          {done && run?.sql ? (
            <div className="mt-3">
              <p className={KICKER}>SQL written by the AI model to read the history (kept in the run record)</p>
              <pre data-testid="forecast-sql" className="mt-1 overflow-x-auto whitespace-pre-wrap break-words bg-[var(--color-paper)] p-2 text-xs">
                {run.sql}
              </pre>
            </div>
          ) : null}

          {done && run?.script ? (
            <div className="mt-3">
              <button
                type="button"
                data-testid="forecast-show-code"
                className={BUTTON}
                aria-expanded={showCode}
                aria-controls={codeId}
                onClick={() => setShowCode((v) => !v)}
              >
                {showCode ? "Hide the code" : "Show the code"}
              </button>
              {showCode ? (
                <div id={codeId} data-testid="forecast-code" className="mt-2 grid gap-3 lg:grid-cols-2">
                  <div className="min-w-0">
                    <p className={KICKER}>{SCRIPT_LABEL} · {run.script.file}</p>
                    <p className="mt-1 break-all text-xs text-[var(--color-ink-muted)]">
                      sha256 {run.script.sha256}
                    </p>
                    <p className={`${KICKER} mt-2`}>The call this run made</p>
                    <pre data-testid="forecast-call" className="mt-1 overflow-x-auto whitespace-pre-wrap break-words bg-[var(--color-paper)] p-2 text-xs">
                      {run.call}
                    </pre>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button type="button" className={BUTTON} onClick={() => void copy(run.script!.source, "The code was")}>
                        Copy the code
                      </button>
                      <button type="button" className={BUTTON} onClick={() => void copy(run.sql ?? "", "The SQL was")}>
                        Copy the SQL
                      </button>
                    </div>
                    {copied ? (
                      <p className="mt-1 text-xs text-[var(--color-ink-muted)]" aria-live="polite">{copied}</p>
                    ) : null}
                    <pre
                      data-testid="forecast-source"
                      tabIndex={0}
                      aria-label="Netie's fitting code"
                      className="mt-2 max-h-96 overflow-auto bg-[var(--color-paper)] p-2 text-xs leading-5 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
                    >
                      {run.script.source}
                    </pre>
                  </div>
                  <RunOutput run={run} />
                </div>
              ) : null}
            </div>
          ) : null}
        </details>
      ) : null}
    </section>
  );
}

/** Who wrote the code is not claimed; what is true is where it comes from and that it is fixed. */
export const SCRIPT_LABEL =
  "Netie's fitting code, shipped with the app. The AI does not write or change it while you ask.";

const PART: Record<string, string> = {
  history: "History",
  held_out: "Used to test it",
  forecast: "Forecast",
};

function ModelTable({ models }: { models: ModelRow[] }) {
  return (
    <div className="mt-3 overflow-x-auto">
      <table data-testid="forecast-models" className="w-full text-sm tabular-nums">
        <caption className={`${KICKER} text-left`}>How far off each model was, on average, on the months used to test it</caption>
        <thead>
          <tr className="text-left text-xs text-[var(--color-ink-muted)]">
            <th scope="col" className="py-1 pr-2">Model</th>
            <th scope="col" className="py-1 pr-2 text-right">How far off, on average</th>
            <th scope="col" className="py-1">Months used to test it</th>
          </tr>
        </thead>
        <tbody>
          {models.map((m) => (
            <tr key={m.name} data-model={m.name} data-picked={m.picked ? "yes" : "no"} className="border-t border-[var(--color-line)]">
              <th scope="row" className="py-1 pr-2 text-left font-normal">
                {m.model}
                {m.picked ? <span className="ml-1 font-semibold text-[var(--color-accent)]">picked</span> : null}
              </th>
              <td className="py-1 pr-2 text-right">
                {m.status === "skipped" ? `skipped: ${m.skipped_because ?? ""}` : num(m.held_out_miss)}
              </td>
              <td className="py-1">{m.held_out_months}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RunOutput({ run }: { run: ForecastRun }) {
  const out = run.output ?? {};
  const months = out.months;
  const lines: [string, string][] = [
    ["Rows read", String(out.rows_read ?? "")],
    ["Months", months ? `${monthSpan(months.first, months.last)} (${months.count} full months)` : "not reached"],
    ["Table's own dates", tableDates(run)],
    ["Part months", partMonths(out.part_months)],
    [
      "Simple guesses",
      (run.model_rows ?? []).filter((m) => m.role === "baseline").map((m) => m.model).join(" and ") ||
        String(out.baseline ?? ""),
    ],
    ["Picked", (run.model_rows ?? []).find((m) => m.picked)?.model ?? "none: no forecast drawn"],
    ["Why", out.why ?? String(out.reason ?? "").replace(/_/g, " ")],
    ["Range", out.range_rule ?? ""],
  ];
  return (
    <div className="min-w-0" data-testid="forecast-output">
      <p className={KICKER}>Output of this run</p>
      <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        {lines.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-[var(--color-ink-muted)]">{k}</dt>
            <dd className="min-w-0 break-words">{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function tableDates(run: ForecastRun): string {
  const d = run.dates;
  if (!d) return "not reached";
  if (!d.first_day || !d.last_day) return `${d.column ?? "the month column"} holds months, not days`;
  return `${d.first_day} to ${d.last_day}, read by the server from ${d.column ?? "the table"}`;
}

export function partMonths(parts: PartMonth[] | undefined): string {
  if (!parts || parts.length === 0) return "none";
  return parts
    .map((p) => {
      const days = p.missing_days === 1 ? "1 day" : `${p.missing_days} days`;
      const edge = p.edge === "start" ? `starts ${p.day}` : `ends ${p.day}`;
      return `${monthLabel(p.month)} (data ${edge}, ${days} short): ${p.used ? "may be a part month, used" : "left out"}`;
    })
    .join("; ");
}

/** What the readout says for one month: every figure of that row, as stored. */
export function pointText(row: ForecastRow): Point {
  const bits: string[] = [];
  if (row.actual != null) bits.push(`actual ${num(row.actual)}`);
  if (row.forecast != null) bits.push(`${row.part === "held_out" ? "tested forecast" : "forecast"} ${num(row.forecast)}`);
  if (row.low != null && row.high != null) bits.push(`range ${num(row.low)} to ${num(row.high)}`);
  const name = `${monthLabel(row.month)} · ${PART[row.part] ?? row.part}`;
  const shown = bits.join(", ") || "no value";
  return { name, raw: row.month, value: row.actual ?? row.forecast ?? 0, shown, aria: `${name}: ${shown}`, neg: false };
}

const W = 640;
const H = 220;
const PAD_R = 8;

/**
 * How much the chart's text, padding and label spacing grow at a drawn width, so text
 * drawn at 12 chart units never shows smaller than 12 CSS pixels (a 390 px phone).
 */
export function chartScale(widthPx: number | null | undefined): number {
  if (!widthPx || !Number.isFinite(widthPx) || widthPx <= 0) return 1;
  return Math.max(1, W / widthPx);
}

/** Round steps for the value scale: 1, 2 or 5 times a power of ten. */
export function valueTicks(lo: number, hi: number, count = 4): number[] {
  if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) return [];
  const raw = (hi - lo) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
  const out: number[] = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) {
    out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  }
  return out;
}

const SCALE = new Intl.NumberFormat("en-MY", { notation: "compact", maximumFractionDigits: 1 });

export function scaleLabel(v: number): string {
  return SCALE.format(v);
}

/**
 * Which months get a label: the last one always, then every ``every``-th going back,
 * so no two labels are closer than ``every`` months and none sits on another.
 */
export function labelledMonths(count: number, every: number): number[] {
  const out: number[] = [];
  for (let i = count - 1; i >= 0; i -= every) out.unshift(i);
  return out;
}

/**
 * How each mark of the chart is drawn. The chart and its legend both read these, so a
 * legend mark is a short piece of the very line it names: same colour, width and dashes.
 */
export const MARKS = {
  history: { stroke: "var(--color-ink)", width: 2, dash: undefined },
  tested: { stroke: "var(--color-accent)", width: 2, dash: "2 3" },
  forecast: { stroke: "var(--color-accent)", width: 2.5, dash: "7 4" },
  heldOut: { fill: "var(--color-paper-2)" },
  range: { fill: "var(--color-accent-soft)" },
} as const;

type LineMark = (typeof MARKS)["history" | "tested" | "forecast"];

/** A legend mark: a small SVG piece of the chart's own line, or of its shaded area. */
function LegendMark({ name, line, fill }: { name: string; line?: LineMark; fill?: string }) {
  return (
    <svg
      data-mark={`legend-${name}`}
      aria-hidden="true"
      focusable="false"
      width="24"
      height="10"
      viewBox="0 0 24 10"
      className="mr-1 inline-block shrink-0 align-middle"
    >
      {fill ? <rect x="0" y="0" width="24" height="10" fill={fill} stroke="var(--color-line)" strokeWidth="1" /> : null}
      {line ? (
        <line x1="1" x2="23" y1="5" y2="5" stroke={line.stroke} strokeWidth={line.width} strokeDasharray={line.dash} />
      ) : null}
    </svg>
  );
}

/** The hint under the chart. A touch screen taps; a mouse points; a keyboard uses the arrows. */
export function chartHint(touch: boolean): string {
  return touch
    ? "Tap the chart to read a month."
    : "Point at the chart or use the arrow keys to read each month.";
}

/**
 * History, the months used to test the models, and when a model beat the best
 * simple guess, the forecast and its range. SVG in the page. Hover, a tap or the arrow keys
 * pick a month; the readout under the chart states that month's figures.
 */
export function ForecastChart({
  rows,
  drawn,
  widthPx,
  touch,
}: {
  rows: ForecastRow[];
  drawn: boolean;
  /** The drawn width in CSS pixels before the page measures it. Tests and print views. */
  widthPx?: number;
  /** A touch screen. Read from the screen's pointer when not given; tests give it. */
  touch?: boolean;
}) {
  const coarse = useMedia("(pointer: coarse)", false);
  const onTouch = touch ?? coarse;
  const shown = drawn ? rows : rows.filter((r) => r.part !== "forecast");
  const [picked, setPicked] = useState<number | null>(null);
  const [width, setWidth] = useState<number | null>(widthPx ?? null);
  const svg = useRef<SVGSVGElement | null>(null);
  useEffect(() => {
    const el = svg.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const seen = new ResizeObserver((entries) => setWidth(entries[0]?.contentRect.width ?? null));
    seen.observe(el);
    return () => seen.disconnect();
  }, []);
  if (shown.length < 2) return null;
  // Chart units grow on a narrow screen, so text stays at least 12 px when drawn.
  const k = chartScale(width);
  const fs = 12 * k;
  const PAD_L = 58 * k;
  const PAD_T = 18 * k;
  const PAD_B = 26 * k;
  const LABEL_W = 64 * k;
  const values = shown.flatMap((r) =>
    [r.actual, drawn ? r.forecast : null, drawn ? r.low : null, drawn ? r.high : null].filter(
      (v): v is number => typeof v === "number" && Number.isFinite(v),
    ),
  );
  let lo = Math.min(...values);
  let hi = Math.max(...values);
  if (hi === lo) {
    hi += 1;
    lo -= 1;
  }
  const step = (W - PAD_L - PAD_R) / (shown.length - 1);
  const x = (i: number) => PAD_L + i * step;
  const y = (v: number) => PAD_T + ((hi - v) / (hi - lo)) * (H - PAD_T - PAD_B);
  const line = (pick: (r: ForecastRow) => number | null, only?: (r: ForecastRow) => boolean) =>
    shown
      .map((r, i) => ({ r, i, v: pick(r) }))
      .filter((p) => p.v != null && (!only || only(p.r)))
      .map((p) => `${x(p.i).toFixed(1)},${y(p.v as number).toFixed(1)}`)
      .join(" ");
  const heldIdx = shown.map((r, i) => (r.part === "held_out" ? i : -1)).filter((i) => i >= 0);
  const ahead = shown.map((r, i) => (r.part === "forecast" ? i : -1)).filter((i) => i >= 0);
  const band = ahead.length
    ? [
        ...ahead.map((i) => `${x(i).toFixed(1)},${y(shown[i].high as number).toFixed(1)}`),
        ...[...ahead].reverse().map((i) => `${x(i).toFixed(1)},${y(shown[i].low as number).toFixed(1)}`),
      ].join(" ")
    : "";
  const lastActual = shown.reduce((acc, r, i) => (r.actual != null ? i : acc), -1);
  const forecastLine = ahead.length && lastActual >= 0
    ? [lastActual, ...ahead]
        .map((i) => `${x(i).toFixed(1)},${y((i === lastActual ? shown[i].actual : shown[i].forecast) as number).toFixed(1)}`)
        .join(" ")
    : "";
  const tickEvery = Math.max(1, Math.ceil(LABEL_W / step), Math.ceil(shown.length / (6 / k)));
  const labelled = new Set(labelledMonths(shown.length, tickEvery));
  const scale = valueTicks(lo, hi);
  const current = picked != null ? pointText(shown[picked]) : null;

  function onKey(e: KeyboardEvent<SVGSVGElement>) {
    const last = shown.length - 1;
    const at = picked ?? last;
    const next =
      e.key === "ArrowLeft" ? Math.max(0, at - 1)
      : e.key === "ArrowRight" ? Math.min(last, at + 1)
      : e.key === "Home" ? 0
      : e.key === "End" ? last
      : e.key === "Escape" ? null
      : undefined;
    if (next === undefined) return;
    e.preventDefault();
    setPicked(next);
  }

  function onMove(e: MouseEvent<SVGSVGElement>) {
    const box = svg.current?.getBoundingClientRect();
    if (!box || box.width === 0) return;
    const at = ((e.clientX - box.left) / box.width) * W;
    setPicked(Math.max(0, Math.min(shown.length - 1, Math.round((at - PAD_L) / step))));
  }

  return (
    <div data-testid="forecast-chart" className="mt-3">
      <svg
        ref={svg}
        viewBox={`0 0 ${W} ${H}`}
        className="block w-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--color-accent)]"
        role="group"
        tabIndex={0}
        aria-label={`Monthly history${heldIdx.length ? ", months used to test it" : ""}${drawn ? ", forecast and range" : ""}. Use the left and right arrow keys to read each month.`}
        onKeyDown={onKey}
        onMouseMove={onMove}
        onClick={onMove}
        onMouseLeave={() => setPicked(null)}
      >
        {heldIdx.length ? (
          <g data-mark="held-out">
            <rect
              x={x(heldIdx[0]) - step / 2}
              y={PAD_T - 14 * k}
              width={step * heldIdx.length}
              height={H - PAD_T - PAD_B + 14 * k}
              fill="var(--color-paper-2)"
            />
          </g>
        ) : null}
        <g data-mark="value-scale">
          {scale.map((v) => (
            <g key={v}>
              <line x1={PAD_L} x2={W - PAD_R} y1={y(v)} y2={y(v)} stroke="var(--color-line)" strokeWidth="1" />
              <text x={PAD_L - 6 * k} y={y(v) + 4 * k} fontSize={fs} textAnchor="end" fill="var(--color-ink-muted)">
                {scaleLabel(v)}
              </text>
            </g>
          ))}
        </g>
        {drawn && band ? <polygon data-mark="range" points={band} fill={MARKS.range.fill} /> : null}
        <polyline
          data-mark="history"
          points={line((r) => r.actual)}
          fill="none"
          stroke={MARKS.history.stroke}
          strokeWidth={MARKS.history.width}
        />
        {drawn ? (
          <polyline
            data-mark="tested"
            points={line((r) => r.forecast, (r) => r.part === "held_out")}
            fill="none"
            stroke={MARKS.tested.stroke}
            strokeWidth={MARKS.tested.width}
            strokeDasharray={MARKS.tested.dash}
          />
        ) : null}
        {drawn && forecastLine ? (
          <polyline
            data-mark="forecast"
            points={forecastLine}
            fill="none"
            stroke={MARKS.forecast.stroke}
            strokeWidth={MARKS.forecast.width}
            strokeDasharray={MARKS.forecast.dash}
          />
        ) : null}
        {shown.map((r, i) =>
          labelled.has(i) ? (
            <text key={r.month} data-mark="month-label" x={x(i)} y={H - 8 * k} fontSize={fs} textAnchor={i === shown.length - 1 ? "end" : "middle"} fill="var(--color-ink-muted)">
              {monthLabel(r.month)}
            </text>
          ) : null,
        )}
        {picked != null ? (
          <line x1={x(picked)} x2={x(picked)} y1={PAD_T} y2={H - PAD_B} stroke="var(--color-ink-muted)" strokeWidth="1" />
        ) : null}
      </svg>
      <p className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-[var(--color-ink-muted)]" data-testid="forecast-legend">
        <span className="inline-flex items-center">
          <LegendMark name="history" line={MARKS.history} />
          History
        </span>
        {heldIdx.length ? (
          <span className="inline-flex items-center">
            <LegendMark name="held-out" fill={MARKS.heldOut.fill} />
            Months used to test it
          </span>
        ) : null}
        {drawn ? (
          <span className="inline-flex items-center">
            <LegendMark name="tested" line={MARKS.tested} />
            Tested forecast
          </span>
        ) : null}
        {drawn ? (
          <span className="inline-flex items-center">
            <LegendMark name="forecast" line={MARKS.forecast} fill={MARKS.range.fill} />
            Forecast, shaded range
          </span>
        ) : (
          <span>No forecast line: see the sentence above</span>
        )}
      </p>
      <Readout point={current} hint={chartHint(onTouch)} />
    </div>
  );
}
