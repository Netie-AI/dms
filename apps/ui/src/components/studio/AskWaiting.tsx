import { Component, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { isDisabledStreamEvent, stageLabel, type AskStageEvent } from "./AskStages";
import { WaitingFigure, type FigureMood } from "./WaitingFigure";
import "./waiting.css";

/**
 * FILM-20. The chat waiting view (`wait_view`, DMS_WAIT_VIEW=1, default off).
 *
 * Every line here is a stage the server sent on /v1/studio/ask/{id}/events, in plain words, with
 * the table it names when the event carries one and the server's own time. Nothing is guessed:
 * no percent, no thought text, no time left. The only client clock is the elapsed time of the
 * open step and of the whole ask, both measured, and the 20 s "no new step" note.
 */

/** An event as received, with the client time it arrived. */
export type TimedEvent = AskStageEvent & { at: number };

export type StreamLink = "connecting" | "live" | "lost" | "off";

export const STALL_AFTER_MS = 20_000;
const RETRY_MIN_MS = 500;
const RETRY_MAX_MS = 8_000;

const PLAIN: Record<string, string> = {
  understand: "Reading your question",
  find: "Finding the tables",
  fetch: "Reading a table",
  write: "Writing the query",
  run: "Running the query",
  check: "Checking the result against the rows",
  answer: "Writing the answer",
  retrieve: "Looking up this Space's definitions and examples",
  plan: "Reading the table layout",
  generate: "Writing the query",
  validate: "Checking the query",
  vote: "Comparing two readings of the question",
  reconfirm: "Preparing a question back to you",
  escalate: "Trying again with a stronger setup",
  retry: "Trying another way",
};

const IDENT = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/;
const PICKED = /^finding tables \(picked: ([A-Za-z_][A-Za-z0-9_]{0,63}(?:, [A-Za-z_][A-Za-z0-9_]{0,63}){0,7})\)$/;

function rung(status: string): string | null {
  if (status.length !== 5 || !status.startsWith("rung")) return null;
  const digit = status[4];
  return digit >= "1" && digit <= "9" ? digit : null;
}

/** One row per step. Started then done is one row. A fetch keeps one row per table, a retry one per rung. */
export type StepRow = {
  key: string;
  stage: string;
  status: string;
  table?: string;
  tables: string[];
  startMs?: number;
  endMs?: number;
  /** Client time the start arrived, for the open step's own clock. */
  startAt?: number;
  rung?: string;
};

/** Parse one SSE frame body. Null for anything that is not a stage event. */
export function parseFrame(data: string): AskStageEvent | "off" | null {
  let body: unknown;
  try {
    body = JSON.parse(data);
  } catch {
    return null;
  }
  if (isDisabledStreamEvent(body)) return "off";
  if (!body || typeof body !== "object") return null;
  const b = body as Record<string, unknown>;
  if (typeof b.stage !== "string" || typeof b.t_ms !== "number" || typeof b.status !== "string") return null;
  return {
    stage: b.stage,
    t_ms: b.t_ms,
    status: b.status,
    table: typeof b.table === "string" ? b.table : undefined,
    detail: typeof b.detail === "string" ? b.detail : undefined,
  };
}

/**
 * The server replays every event from the first on each connection, in the same order.
 * `seq` is the frame's place on this connection; frames already held are skipped, so a
 * reconnect never doubles a step and never loses one.
 */
export function acceptFrame(held: number, seq: number): boolean {
  return seq >= held;
}

export function buildRows(events: TimedEvent[]): StepRow[] {
  const rows: StepRow[] = [];
  for (const event of events) {
    const r = event.stage === "retry" ? rung(event.status) : null;
    const table = event.table && IDENT.test(event.table) ? event.table : undefined;
    const key = r ? `retry|${r}` : `${event.stage}|${table ?? ""}`;
    let row = rows.find((item) => item.key === key);
    if (!row) {
      row = { key, stage: event.stage, status: event.status, table, tables: table ? [table] : [] };
      rows.push(row);
    }
    if (r) row.rung = r;
    row.status = r ? "done" : event.status;
    if (event.status === "started") {
      row.startMs = event.t_ms;
      row.startAt = event.at;
      row.endMs = undefined;
    } else {
      row.endMs = event.t_ms;
    }
    const picked = event.detail ? PICKED.exec(event.detail) : null;
    if (picked) row.tables = picked[1].split(", ");
  }
  return rows;
}

/** The plain words for one row. Table names are the ones the event carried. */
export function rowLabel(row: StepRow): string {
  if (row.rung) return `${PLAIN.retry} (attempt ${row.rung})`;
  if (row.stage === "fetch" && row.table) return `Reading table ${row.table}`;
  if (row.stage === "find" && row.tables.length > 0) {
    return `${row.status === "started" ? "Finding the tables" : "Found tables"}: ${row.tables.join(", ")}`;
  }
  return PLAIN[row.stage] ?? stageLabel({ stage: row.stage, t_ms: 0, status: row.status, table: row.table });
}

export function statusWord(status: string): string | null {
  if (status === "failed") return "failed";
  if (status === "cancelled") return "stopped";
  return null;
}

export function seconds(ms: number): string {
  const s = Math.max(0, ms) / 1000;
  return s < 10 ? `${s.toFixed(1)} s` : `${Math.round(s)} s`;
}

/** The time shown beside a row. Live rows count from their own start on the client clock. */
export function rowTime(row: StepRow, now: number, live: boolean): string {
  if (live && row.startAt != null) return seconds(now - row.startAt);
  if (row.startMs != null && row.endMs != null) return seconds(row.endMs - row.startMs);
  const at = row.endMs ?? row.startMs ?? 0;
  return `at ${seconds(at)}`;
}

/** The figure's mood, from the last real event only. */
export function moodFor(events: AskStageEvent[]): FigureMood {
  const last = events.length ? events[events.length - 1] : null;
  if (!last) return "lookup";
  if (last.status === "failed" || last.status === "cancelled") return "sorry";
  switch (last.stage) {
    case "answer":
      return last.status === "done" ? "pleased" : "write";
    case "understand":
      return "lookup";
    case "find":
    case "fetch":
    case "retrieve":
    case "plan":
      return "read";
    case "write":
    case "generate":
      return "write";
    default:
      return "check";
  }
}

/** One plain sentence for the state of the link, or null when the steps speak for themselves. */
export function linkNote(link: StreamLink, held: number): string | null {
  if (link === "off") return "This server does not send live steps. Your answer will appear here when it is ready.";
  if (link === "lost") return "The live steps were cut off. Reconnecting by itself; your answer is not affected.";
  if (held === 0) return "Asked. Waiting for the first step from the server.";
  return null;
}

export function stallNote(quietMs: number): string | null {
  if (quietMs < STALL_AFTER_MS) return null;
  return `Still working: no new step for ${Math.floor(quietMs / 1000)} s. You can keep waiting or press Stop.`;
}

type StreamState = { events: TimedEvent[]; link: StreamLink; lastAt: number; startAt: number };
type HeldState = StreamState & { id: string | null };

const EMPTY_STREAM: StreamState = { events: [], link: "connecting", lastAt: 0, startAt: 0 };

/**
 * Stage events for one ask, with reconnect. A dropped stream reopens by itself with backoff
 * while `active`; when the ask ends (`active` false) the stream closes and nothing is pending.
 */
export function useWaitStream(askId: string | null, active: boolean): StreamState {
  const [state, setState] = useState<HeldState>(() => ({ ...EMPTY_STREAM, id: null }));
  useEffect(() => {
    if (!askId) return;
    const now = performance.now();
    setState((s) => (s.id === askId ? s : { events: [], link: "connecting", lastAt: now, startAt: now, id: askId }));
  }, [askId]);
  useEffect(() => {
    if (!askId || !active || typeof EventSource === "undefined") return;
    let stopped = false;
    let source: EventSource | null = null;
    let timer = 0;
    let delay = RETRY_MIN_MS;
    // Raw frames held so far, valid or not, so replay positions line up.
    let held = 0;
    const open = () => {
      if (stopped) return;
      let seq = 0;
      let opened = false;
      const es = new EventSource(`/api/v1/studio/ask/${encodeURIComponent(askId)}/events`);
      source = es;
      es.onopen = () => {
        opened = true;
        setState((s) => (s.link === "lost" || s.link === "connecting" ? { ...s, link: "live" } : s));
      };
      es.onmessage = (msg) => {
        if (stopped) return;
        const at = seq;
        seq += 1;
        if (!acceptFrame(held, at)) return;
        held += 1;
        const frame = parseFrame(String(msg.data));
        if (frame === "off") {
          stopped = true;
          es.close();
          setState((s) => ({ ...s, link: "off" }));
          return;
        }
        if (!frame) return;
        delay = RETRY_MIN_MS;
        const now = performance.now();
        setState((s) => ({ ...s, link: "live", lastAt: now, events: [...s.events, { ...frame, at: now }] }));
      };
      es.onerror = () => {
        es.close();
        if (stopped) return;
        // A normal end of stream also lands here; the reopen replays and ends again, so only an
        // attempt that never opened is reported as lost.
        if (!opened) setState((s) => (s.link === "off" ? s : { ...s, link: "lost" }));
        timer = window.setTimeout(open, delay);
        delay = Math.min(RETRY_MAX_MS, delay * 2);
      };
    };
    open();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      source?.close();
    };
  }, [askId, active]);
  // Until the reset for a new ask lands, show nothing of the previous one.
  return askId && state.id === askId ? state : EMPTY_STREAM;
}

// Recap store: the steps of each answer, kept for this page so the folded line can be opened later.
type Recap = { events: TimedEvent[] };
const recaps = new Map<string, Recap>();
const recapListeners = new Set<() => void>();
let recapVersion = 0;

export function saveRecap(answerId: string, events: TimedEvent[]): void {
  if (!answerId || events.length === 0) return;
  recaps.set(answerId, { events: events.slice() });
  recapVersion += 1;
  for (const listener of recapListeners) listener();
}

export function readRecap(answerId: string): Recap | undefined {
  return recaps.get(answerId);
}

function useRecap(answerId: string): Recap | undefined {
  useSyncExternalStore(
    (listener) => {
      recapListeners.add(listener);
      return () => recapListeners.delete(listener);
    },
    () => recapVersion,
    () => recapVersion,
  );
  return recaps.get(answerId);
}

const FIGURE_KEY = "dms.waitFigure";

export function readFigureHidden(): boolean {
  try {
    return typeof localStorage !== "undefined" && localStorage.getItem(FIGURE_KEY) === "hidden";
  } catch {
    return false;
  }
}

function writeFigureHidden(hidden: boolean): void {
  try {
    localStorage.setItem(FIGURE_KEY, hidden ? "hidden" : "shown");
  } catch {
    // Private mode: the choice holds for this page only.
  }
}

/** If the figure throws, the steps still show. */
class FigureGuard extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

function RowItem({ row, now, live }: { row: StepRow; now: number; live: boolean }) {
  const word = statusWord(row.status);
  return (
    <li
      data-testid="wait-step"
      data-stage={row.stage}
      data-status={row.status}
      className={`flex items-baseline justify-between gap-3 text-sm text-[var(--color-ink)] ${live ? "aw-row-live" : ""}`}
    >
      <span className="flex min-w-0 items-baseline gap-2">
        <span
          aria-hidden="true"
          className={`aw-dot inline-block h-2 w-2 shrink-0 rounded-full ${
            live ? "bg-[var(--color-accent)]" : word ? "bg-[var(--color-danger)]" : "bg-[var(--color-line)]"
          }`}
        />
        <span className="min-w-0 break-words" data-testid="wait-step-label">
          {rowLabel(row)}
          {word ? <span className="font-semibold text-[var(--color-danger)]"> — {word}</span> : null}
        </span>
      </span>
      <span className="shrink-0 text-xs tabular-nums text-[var(--color-ink-muted)]" data-testid="wait-step-time">
        {rowTime(row, now, live)}
      </span>
    </li>
  );
}

/** Finished steps folded into one line that opens. */
function DoneFold({ rows, testId, summary }: { rows: StepRow[]; testId: string; summary: string }) {
  if (rows.length === 0) return null;
  return (
    <details data-testid={testId} className="text-sm text-[var(--color-ink-muted)]">
      <summary className="cursor-pointer select-none py-0.5 hover:text-[var(--color-ink)]">{summary}</summary>
      <ol className="mt-1 grid gap-1 pl-4">
        {rows.map((row) => (
          <RowItem key={row.key} row={row} now={0} live={false} />
        ))}
      </ol>
    </details>
  );
}

type Props = {
  asking: boolean;
  askId: string | null;
  onStop: () => void;
  /** Newest answer id in the thread. When it changes as the ask ends, the steps are kept on it. */
  answerId: string | null;
  /** Tests: a fixed list and clock instead of the live stream. */
  preset?: { events: TimedEvent[]; link: StreamLink; now: number; startAt: number; lastAt: number };
  /** Tests: force the figure to its still picture. */
  stillFigure?: boolean;
};

/** Live waiting view for one ask. Renders nothing once the ask has ended. */
export function AskWaiting({ asking, askId, onStop, answerId, preset, stillFigure }: Props) {
  const live = useWaitStream(preset ? null : askId, asking && !preset);
  const stream = preset ?? live;
  const [clock, setClock] = useState(() => (preset ? preset.now : performance.now()));
  const [figureHidden, setFigureHidden] = useState(readFigureHidden);
  const eventsRef = useRef<TimedEvent[]>(stream.events);
  eventsRef.current = stream.events;
  const startAnswer = useRef<string | null>(answerId);
  const wasAsking = useRef(asking);

  useEffect(() => {
    if (asking && !wasAsking.current) startAnswer.current = answerId;
    if (!asking && wasAsking.current && answerId && answerId !== startAnswer.current) {
      saveRecap(answerId, eventsRef.current);
    }
    wasAsking.current = asking;
  }, [asking, answerId]);

  useEffect(() => {
    if (!asking || preset) return;
    // A clock for the elapsed seconds and the 20 s note. It does not move any step.
    const id = window.setInterval(() => setClock(performance.now()), 1000);
    return () => window.clearInterval(id);
  }, [asking, preset]);

  if (!asking) return null;
  const now = preset ? preset.now : Math.max(clock, stream.startAt);
  const rows = buildRows(stream.events);
  const lastOpen = rows.length > 0 && rows[rows.length - 1].status === "started" ? rows[rows.length - 1] : null;
  const shown = rows.filter((row) => row !== lastOpen && statusWord(row.status) === null);
  const problems = rows.filter((row) => statusWord(row.status) !== null);
  const note = linkNote(stream.link, stream.events.length);
  const stall = stream.startAt ? stallNote(now - Math.max(stream.lastAt, stream.startAt)) : null;
  const mood = moodFor(stream.events);
  const current = lastOpen ?? (rows.length ? rows[rows.length - 1] : null);
  const total = stream.startAt ? seconds(now - stream.startAt) : null;

  const toggleFigure = () => {
    setFigureHidden((was) => {
      writeFigureHidden(!was);
      return !was;
    });
  };

  return (
    <section
      data-testid="ask-waiting-view"
      aria-label="Answer in progress"
      className="aw-root mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-4 py-3"
    >
      <div className={`aw-grid ${figureHidden ? "aw-grid--bare" : ""}`}>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-semibold text-[var(--color-ink)]">
              Working on your answer
              {total ? (
                <span className="font-normal text-[var(--color-ink-muted)]" data-testid="wait-total">
                  {" "}
                  · {total}
                </span>
              ) : null}
            </p>
            <span className="flex items-center gap-2">
              <button
                type="button"
                data-testid="wait-figure-toggle"
                aria-pressed={!figureHidden}
                onClick={toggleFigure}
                className="px-1 py-1 text-xs text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
              >
                {figureHidden ? "Show figure" : "Hide figure"}
              </button>
              <button
                type="button"
                data-testid="wait-stop"
                onClick={onStop}
                className={`border px-2 py-1 text-sm text-[var(--color-ink)] ${
                  stall ? "border-[var(--color-accent)]" : "border-[var(--color-line)]"
                } bg-[var(--color-panel)] hover:border-[var(--color-accent)]`}
              >
                Stop
              </button>
            </span>
          </div>
          <div className="mt-2 grid gap-1">
            <DoneFold
              rows={shown}
              testId="wait-done"
              summary={`${shown.length} ${shown.length === 1 ? "step" : "steps"} done`}
            />
            {problems.length > 0 ? (
              <ol className="grid gap-1">
                {problems.map((row) => (
                  <RowItem key={row.key} row={row} now={now} live={false} />
                ))}
              </ol>
            ) : null}
            {lastOpen ? (
              <ol className="grid gap-1" data-testid="wait-current">
                <RowItem row={lastOpen} now={now} live />
              </ol>
            ) : null}
          </div>
          <p className="sr-only" aria-live="polite" data-testid="wait-announce">
            {current ? rowLabel(current) : ""}
          </p>
          {note ? (
            <p data-testid="wait-link" className="mt-2 text-sm text-[var(--color-ink-muted)]">
              {note}
            </p>
          ) : null}
          {stall ? (
            <p data-testid="wait-stall" className="mt-2 text-sm text-[var(--color-ink)]">
              {stall}
            </p>
          ) : null}
        </div>
        {figureHidden ? null : (
          <div className="aw-side">
            <FigureGuard>
              <WaitingFigure mood={mood} still={stillFigure} />
            </FigureGuard>
          </div>
        )}
      </div>
    </section>
  );
}

/** The folded steps on a finished answer. Nothing when this page did not watch that answer. */
export function AskWaitingRecap({ answerId }: { answerId: string }) {
  const recap = useRecap(answerId);
  if (!recap) return null;
  const rows = buildRows(recap.events);
  if (rows.length === 0) return null;
  const last = recap.events[recap.events.length - 1];
  const steps = `${rows.length} ${rows.length === 1 ? "step" : "steps"}`;
  return (
    <div className="mt-1 px-1">
      <DoneFold rows={rows} testId="wait-recap" summary={`How this answer was made: ${steps}, ${seconds(last.t_ms)}`} />
    </div>
  );
}
