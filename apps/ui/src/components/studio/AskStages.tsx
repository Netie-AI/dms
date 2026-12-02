import { useEffect, useState } from "react";

/** One ladder event. `stage` is a public token. `status` is started, done, failed, cancelled, or rungN. */
export type AskStageEvent = {
  stage: string;
  t_ms: number;
  status: string;
  table?: string;
  detail?: string;
};

const LABELS: Record<string, string> = {
  retrieve: "Retrieve",
  plan: "Plan",
  generate: "Generate",
  validate: "Validate",
  retry: "Retry",
  vote: "Vote",
  reconfirm: "Reconfirm",
  understand: "Understanding your question",
  find: "Finding tables",
  fetch: "Fetching",
  write: "Writing SQL",
  run: "Running",
  check: "Checking result",
  answer: "Answer",
  escalate: "Retrying with stronger model",
  schema: "Reading the schema",
  opening: "Opening",
  edit: "Editing",
  restore: "Restoring",
  save: "Saving",
  draft: "Waiting for confirmation",
  app: "Writing the app",
  open: "Opening",
  cursor: "The Cursor agent is working",
};

/** Shown the moment an ask or Create run starts, before any SSE event. */
export const SEED_STAGE: AskStageEvent = {
  stage: "understand",
  t_ms: 0,
  status: "started",
};

const SEED_LIST: AskStageEvent[] = [SEED_STAGE];
const EMPTY_STAGES: AskStageEvent[] = [];

function tableName(value: string | undefined): string | null {
  if (!value || value.length > 64) return null;
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(value)) return null;
  return value;
}

const LEGACY_DETAIL = new Set(["writing SQL", "running on database", "checking result"]);
const PICKED_DETAIL =
  /^finding tables \(picked: [A-Za-z_][A-Za-z0-9_]{0,63}(?:, [A-Za-z_][A-Za-z0-9_]{0,63}){0,7}\)$/;
const EXPLAIN_DETAIL = /^[A-Za-z][A-Za-z0-9 ,.'():/_-]{0,179}$/;
const SQL_WORD = /\b(SELECT|DROP|INSERT|DELETE|UPDATE|ALTER|CREATE|WITH|TRUNCATE|GRANT|REVOKE)\b/i;

function legacyStepDetail(value: string | undefined): string | null {
  if (!value) return null;
  if (LEGACY_DETAIL.has(value) || PICKED_DETAIL.test(value)) return value;
  return null;
}

/** Live explain.stages text. SQL and anything that is not a short sentence are dropped. */
export function explainStageDetail(value: string | undefined): string | null {
  if (!value) return null;
  const text = value.trim();
  if (legacyStepDetail(text)) return null;
  if (!EXPLAIN_DETAIL.test(text) || SQL_WORD.test(text)) return null;
  return text;
}

function rungNumber(status: string): string | null {
  if (status.length !== 5 || !status.startsWith("rung")) return null;
  const digit = status[4];
  if (digit < "1" || digit > "9") return null;
  return digit;
}

function baseStageLabel(event: AskStageEvent): string {
  const rung = event.stage === "retry" ? rungNumber(event.status) : null;
  if (rung) return `Retry rung ${rung}`;
  if (event.stage === "fetch") {
    const table = tableName(event.table);
    return table ? `Fetching ${table}` : "Fetching";
  }
  return LABELS[event.stage] ?? event.stage;
}

export function stageLabel(event: AskStageEvent): string {
  const legacy = legacyStepDetail(event.detail);
  if (legacy) return legacy;
  const base = baseStageLabel(event);
  const extra = explainStageDetail(event.detail);
  return extra ? `${base}: ${extra}` : base;
}

type Props = {
  stages: AskStageEvent[];
  onCancel?: () => void;
  /** Empty stages still render the seed ladder while work is in flight. */
  inFlight?: boolean;
  heading?: string;
  testId?: string;
};

/**
 * Stage list for one in-flight ask or Create run. Elapsed seconds come from `t_ms`.
 * The open stage ticks once a second on the client clock.
 * Cancel calls the caller's abort, which is the existing ask disconnect.
 */
export function AskStages({
  stages,
  onCancel,
  inFlight = false,
  heading = "Ask progress",
  testId = "ask-stages",
}: Props) {
  const shown = stages.length > 0 ? stages : inFlight ? SEED_LIST : EMPTY_STAGES;
  const [tick, setTick] = useState(0);
  const last = shown.length > 0 ? shown[shown.length - 1] : null;
  const open = last != null && last.status === "started";
  useEffect(() => {
    if (!open) return;
    setTick(0);
    const id = window.setInterval(() => setTick((n) => n + 1), 1000);
    return () => window.clearInterval(id);
  }, [open, stages, inFlight]);
  if (shown.length === 0) return null;
  // One row per step. Started then done is the same step, not two lines.
  // A fetch keeps one row per table.
  const rows: AskStageEvent[] = [];
  for (const event of shown) {
    const at = rows.findIndex((row) => row.stage === event.stage && row.table === event.table);
    if (at >= 0) rows[at] = event;
    else rows.push(event);
  }

  return (
    <div data-testid={testId} className="mt-3 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          {heading}
        </p>
        {onCancel ? (
          <button
            type="button"
            data-testid="ask-stages-cancel"
            onClick={onCancel}
            className="min-h-[44px] min-w-[44px] border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-xs text-[var(--color-ink)] hover:border-[var(--color-accent)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)]"
          >
            Cancel
          </button>
        ) : null}
      </div>
      <ol className="mt-2 grid gap-1">
        {rows.map((event, index) => {
          const base = Math.max(0, Math.floor(event.t_ms / 1000));
          const live = index === rows.length - 1 && event.status === "started";
          const seconds = live ? base + tick : base;
          return (
            <li
              key={`${event.stage}-${event.table ?? ""}`}
              data-testid="ask-stage"
              data-stage={event.stage}
              data-status={event.status}
              className="grid gap-1 text-sm text-[var(--color-ink)] transition-opacity duration-300 motion-reduce:transition-none"
            >
              <div className="flex items-baseline justify-between gap-3">
                <span className="flex items-center gap-2">
                  {live ? (
                    <span
                      data-testid="ask-breath"
                      className="ask-breath inline-block h-2 w-2 shrink-0 rounded-full bg-[var(--color-accent)]"
                    />
                  ) : (
                    <span className="inline-block h-2 w-2 shrink-0 rounded-full bg-[var(--color-line)]" />
                  )}
                  <span aria-live={live ? "polite" : undefined} aria-atomic="true">
                    {stageLabel(event)}
                  </span>
                </span>
                <span className="text-xs text-[var(--color-ink-muted)]">{seconds}s</span>
              </div>
              {live ? (
                <span
                  data-testid="ask-stage-progress"
                  className="choice-progress mt-0.5 block"
                  aria-hidden="true"
                />
              ) : null}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/** Flag off sends this and no stages. It is not an error. The ladder stays seeded. */
export function isDisabledStreamEvent(body: unknown): boolean {
  return !!body && typeof body === "object" && (body as { enabled?: unknown }).enabled === false;
}

/** Subscribe to stage events for one ask id. A 404 or flag-off frame keeps the seed. */
export function useAskStages(askId: string | null): AskStageEvent[] {
  const [stages, setStages] = useState<AskStageEvent[]>([]);
  useEffect(() => {
    if (!askId) {
      setStages([]);
      return;
    }
    setStages([]);
    let closed = false;
    const source = new EventSource(`/api/v1/studio/ask/${encodeURIComponent(askId)}/events`);
    source.onmessage = (msg) => {
      if (closed) return;
      let body: AskStageEvent;
      try {
        body = JSON.parse(msg.data) as AskStageEvent;
      } catch {
        return;
      }
      if (isDisabledStreamEvent(body)) {
        source.close();
        return;
      }
      if (typeof body.stage !== "string" || typeof body.t_ms !== "number") return;
      const table = typeof body.table === "string" ? body.table : undefined;
      const detail = typeof body.detail === "string" ? body.detail : undefined;
      const event = {
        stage: body.stage,
        t_ms: body.t_ms,
        status: String(body.status ?? ""),
        table,
        detail,
      };
      setStages((prev) => [...prev, event]);
    };
    source.onerror = () => {
      source.close();
    };
    return () => {
      closed = true;
      source.close();
    };
  }, [askId]);
  return stages;
}

type CreateTick = {
  step?: string;
  label?: string;
  status?: string;
  t_ms?: number;
};

type CreateProgressBody = {
  step?: string | null;
  label?: string | null;
  status?: string | null;
  ticks?: CreateTick[];
};

function tickToEvent(tick: CreateTick): AskStageEvent | null {
  if (typeof tick.step !== "string" || !tick.step) return null;
  return {
    stage: tick.step,
    t_ms: typeof tick.t_ms === "number" ? tick.t_ms : 0,
    status: typeof tick.status === "string" && tick.status ? tick.status : "started",
    detail: typeof tick.label === "string" ? tick.label : undefined,
  };
}

/**
 * Poll dms#833 GET /v1/studio/create/sessions/{id}/progress.
 * 404 or empty ticks keep the seeded ladder. Ask serving is not this path.
 */
export function useCreateLive(
  sessionId: string | null,
  active: boolean,
  dmsKey = "",
  ovKey = "",
): AskStageEvent[] {
  const [live, setLive] = useState<AskStageEvent[]>([]);
  useEffect(() => {
    if (!sessionId || !active) {
      setLive([]);
      return;
    }
    let stopped = false;
    const headers: Record<string, string> = {};
    if (dmsKey.trim()) headers.Authorization = `Bearer ${dmsKey.trim()}`;
    if (ovKey.trim()) headers["X-OpenVault-Key"] = ovKey.trim();
    const pull = () => {
      void fetch(`/api/v1/studio/create/sessions/${encodeURIComponent(sessionId)}/progress`, {
        headers,
      })
        .then((res) => (res.ok ? (res.json() as Promise<CreateProgressBody>) : null))
        .then((body) => {
          if (stopped || !body) return;
          const ticks = Array.isArray(body.ticks) ? body.ticks : [];
          const fromTicks = ticks
            .map(tickToEvent)
            .filter((event): event is AskStageEvent => event !== null);
          if (fromTicks.length > 0) {
            setLive(fromTicks);
            return;
          }
          if (typeof body.step === "string" && body.step && body.step !== "idle") {
            setLive([
              {
                stage: body.step,
                t_ms: 0,
                status: typeof body.status === "string" && body.status ? body.status : "started",
                detail: typeof body.label === "string" ? body.label : undefined,
              },
            ]);
          }
        })
        .catch(() => undefined);
    };
    pull();
    const id = window.setInterval(pull, 1000);
    return () => {
      stopped = true;
      window.clearInterval(id);
    };
  }, [sessionId, active, dmsKey, ovKey]);
  return live;
}
