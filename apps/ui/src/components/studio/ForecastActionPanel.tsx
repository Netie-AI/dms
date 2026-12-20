import { useEffect, useState } from "react";
import type { CreateDocsSeed } from "./CreateDocsPanel";
import "./ForecastActionPanel.css";

export const WORKFLOWS_STATUS = "/api/v1/studio/workflows/status";
export const RECOMMEND_PATH = "/api/v1/studio/workflows/recommend";
export const DECK_RUNS_PATH = "/api/v1/studio/create/docs/runs";
export const ML_RUNS_PATH = "/api/v1/studio/ml/runs";

export type WorkflowsStatus = {
  enabled?: boolean;
  ml_studio?: boolean;
  create_docs?: boolean;
  llm_direct?: boolean;
};

export type ActionCard = {
  id: string;
  title: string;
  priority: "high" | "medium" | "low" | string;
  summary: string;
  rationale_numbers: string[];
  estimated_impact: string;
  assumptions: string[];
  suggested_next_step: string;
  action_hint?: Record<string, unknown>;
};

export type RecommendOut = {
  status: "ok" | "insufficient_evidence" | string;
  reason?: string;
  cards: ActionCard[];
  evidence?: { rows?: Record<string, unknown>[]; columns?: string[]; sql?: string };
};

export type DeckStage = { id: string; label: string; status: string };
export type DeckArtifact = { kind: string; label: string; href: string };
export type DeckOut = {
  run_id: string;
  stages: DeckStage[];
  artifacts: DeckArtifact[];
  generated?: boolean;
  stopped?: string | null;
};

export type ForecastState = {
  question: string;
  text: string;
  sql: string;
  columns: string[];
  rows: Record<string, unknown>[];
  as_of: string;
  summary?: string;
};

const DECK_STAGES: DeckStage[] = [
  { id: "outline", label: "Outline", status: "pending" },
  { id: "verify", label: "Data Verify", status: "pending" },
  { id: "render", label: "Slide Render", status: "pending" },
];

async function readError(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    /* keep status */
  }
  return `HTTP ${res.status}`;
}

export async function fetchWorkflowsEnabled(): Promise<WorkflowsStatus> {
  try {
    const res = await fetch(WORKFLOWS_STATUS);
    if (!res.ok) return { enabled: false };
    const body = (await res.json()) as WorkflowsStatus;
    return body && typeof body === "object" ? body : { enabled: false };
  } catch {
    return { enabled: false };
  }
}

export async function postRecommend(body: Record<string, unknown>): Promise<RecommendOut> {
  const res = await fetch(RECOMMEND_PATH, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as RecommendOut;
}

export async function postBoardDeck(body: Record<string, unknown>): Promise<DeckOut> {
  const res = await fetch(DECK_RUNS_PATH, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as DeckOut;
}

export async function startMlRun(spaceId: string, question: string): Promise<{ run_id: string }> {
  const res = await fetch(ML_RUNS_PATH, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ space_id: spaceId, question }),
  });
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as { run_id: string };
}

export async function pollMlRun(spaceId: string, runId: string): Promise<Record<string, unknown>> {
  const res = await fetch(`${ML_RUNS_PATH}/${encodeURIComponent(runId)}?space_id=${encodeURIComponent(spaceId)}`);
  if (!res.ok) throw new Error(await readError(res));
  return (await res.json()) as Record<string, unknown>;
}

export function hasExecutedRows(forecast: ForecastState | null): boolean {
  return Boolean(forecast && forecast.rows.length);
}

function latestSeed(seeds: CreateDocsSeed[]): CreateDocsSeed | null {
  for (let i = seeds.length - 1; i >= 0; i -= 1) {
    const seed = seeds[i];
    if (seed.sql) return seed;
  }
  return null;
}

function forecastFromSeed(seed: CreateDocsSeed): ForecastState {
  const columns = seed.rows[0] ? Object.keys(seed.rows[0]) : [];
  return {
    question: seed.question,
    text: seed.text,
    sql: seed.sql,
    columns,
    rows: seed.rows,
    as_of: seed.as_of,
    summary: seed.text,
  };
}

function nestedRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function forecastFromMl(doc: Record<string, unknown>, question: string): ForecastState {
  const card = nestedRecord(doc.card);
  const rows = Array.isArray(doc.rows)
    ? (doc.rows as Record<string, unknown>[])
    : Array.isArray(card.rows)
      ? (card.rows as Record<string, unknown>[])
      : [];
  const columns = Array.isArray(doc.columns)
    ? (doc.columns as unknown[]).map((item) => String(item))
    : Array.isArray(card.columns)
      ? (card.columns as unknown[]).map((item) => String(item))
      : rows[0]
        ? Object.keys(rows[0])
        : [];
  const insight =
    (typeof doc.insight === "string" && doc.insight) ||
    (typeof card.insights === "string" && card.insights) ||
    "";
  const sql = (typeof doc.sql === "string" && doc.sql) || (typeof card.sql === "string" && card.sql) || "";
  return {
    question,
    text: insight,
    sql,
    columns,
    rows,
    as_of: typeof doc.as_of === "string" ? doc.as_of : "",
    summary: insight || JSON.stringify({ task: card.task || doc.task, winner: card.winner || doc.winner }),
  };
}

export function ForecastActionPanel({
  spaceId,
  seeds,
}: {
  spaceId?: string | null;
  seeds: CreateDocsSeed[];
}) {
  const [flags, setFlags] = useState<WorkflowsStatus | null>(null);

  useEffect(() => {
    let live = true;
    void fetchWorkflowsEnabled().then((body) => {
      if (live) setFlags(body);
    });
    return () => {
      live = false;
    };
  }, []);

  if (flags?.enabled !== true) return null;
  return <ForecastActionStudio spaceId={spaceId} seeds={seeds} flags={flags} />;
}

function ForecastActionStudio({
  spaceId,
  seeds,
  flags,
}: {
  spaceId?: string | null;
  seeds: CreateDocsSeed[];
  flags: WorkflowsStatus;
}) {
  const [question, setQuestion] = useState("What should I watch next in this Space?");
  const [forecast, setForecast] = useState<ForecastState | null>(null);
  const [recommend, setRecommend] = useState<RecommendOut | null>(null);
  const [deck, setDeck] = useState<DeckOut | null>(null);
  const [busy, setBusy] = useState<"idle" | "forecast" | "recommend" | "deck">("idle");
  const [error, setError] = useState<string | null>(null);
  const [forecastStages, setForecastStages] = useState<DeckStage[]>([]);

  const verified = hasExecutedRows(forecast);

  async function loadRecommend(next: ForecastState) {
    setBusy("recommend");
    setError(null);
    try {
      const body = await postRecommend({
        space_id: spaceId || "space",
        question: next.question || question,
        forecast_summary: next.summary || next.text,
        verified_sql: next.sql,
        columns: next.columns,
        rows: next.rows,
        as_of: next.as_of,
      });
      setRecommend(body);
      const executed = body.evidence?.rows;
      if (Array.isArray(executed) && executed.length) {
        setForecast({
          ...next,
          rows: executed,
          columns: body.evidence?.columns?.length ? body.evidence.columns : next.columns,
          sql: body.evidence?.sql || next.sql,
        });
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "recommend_failed");
    } finally {
      setBusy("idle");
    }
  }

  async function useLatestAnswer() {
    const seed = latestSeed(seeds);
    if (!seed) {
      setError("Ask a question in Studio first so there is a verified answer to seed from.");
      return;
    }
    const next = forecastFromSeed(seed);
    setForecast(next);
    setDeck(null);
    await loadRecommend(next);
  }

  async function runForecast() {
    if (!spaceId) {
      setError("Pick a Space first.");
      return;
    }
    if (!flags.ml_studio) {
      setError("Live forecast is off. Seed from the latest verified answer instead.");
      return;
    }
    setBusy("forecast");
    setError(null);
    setForecastStages([
      { id: "plan", label: "Plan", status: "running" },
      { id: "fit", label: "Fit", status: "pending" },
      { id: "insight", label: "Insight", status: "pending" },
    ]);
    try {
      const started = await startMlRun(spaceId, question);
      setForecastStages([
        { id: "plan", label: "Plan", status: "done" },
        { id: "fit", label: "Fit", status: "running" },
        { id: "insight", label: "Insight", status: "pending" },
      ]);
      for (let i = 0; i < 40; i += 1) {
        const doc = await pollMlRun(spaceId, started.run_id);
        const status = String(doc.status || "");
        if (status === "queued" || status === "running") {
          await new Promise((resolve) => setTimeout(resolve, 800));
          continue;
        }
        setForecastStages([
          { id: "plan", label: "Plan", status: "done" },
          { id: "fit", label: "Fit", status: "done" },
          { id: "insight", label: "Insight", status: status === "failed" ? "failed" : "done" },
        ]);
        const next = forecastFromMl(doc, question);
        setForecast(next);
        setDeck(null);
        await loadRecommend(next);
        return;
      }
      setError("forecast_timeout");
    } catch (err) {
      setError(err instanceof Error ? err.message : "forecast_failed");
      setForecastStages((prev) => prev.map((stage) => (stage.status === "running" ? { ...stage, status: "failed" } : stage)));
    } finally {
      setBusy("idle");
    }
  }

  async function buildDeck() {
    if (!forecast) {
      setError("Run a forecast or seed from a verified answer first.");
      return;
    }
    setBusy("deck");
    setError(null);
    setDeck({ run_id: "", stages: DECK_STAGES.map((s, i) => ({ ...s, status: i === 0 ? "running" : "pending" })), artifacts: [] });
    try {
      const body = await postBoardDeck({
        space_id: spaceId || "",
        answers: [
          {
            question: forecast.question,
            text: forecast.text,
            sql: forecast.sql,
            sources: [],
            as_of: forecast.as_of,
            space_id: spaceId || null,
            rows: forecast.rows,
          },
        ],
        action_cards: recommend?.cards || [],
        style: { kind: "slides", template: "plain" },
        generate: true,
      });
      setDeck(body);
    } catch (err) {
      setError(err instanceof Error ? err.message : "deck_failed");
      setDeck((prev) =>
        prev
          ? {
              ...prev,
              stages: prev.stages.map((stage) =>
                stage.status === "running" || stage.status === "pending" ? { ...stage, status: "failed" } : stage,
              ),
            }
          : prev,
      );
    } finally {
      setBusy("idle");
    }
  }

  return (
    <ForecastActionPanelView
      question={question}
      onQuestion={setQuestion}
      flags={flags}
      forecast={forecast}
      recommend={recommend}
      deck={deck}
      busy={busy}
      error={error}
      verified={verified}
      forecastStages={forecastStages}
      onRunForecast={() => void runForecast()}
      onUseLatest={() => void useLatestAnswer()}
      onBuildDeck={() => void buildDeck()}
    />
  );
}

export function ForecastActionPanelView({
  question,
  onQuestion,
  flags,
  forecast,
  recommend,
  deck,
  busy,
  error,
  verified,
  forecastStages,
  onRunForecast,
  onUseLatest,
  onBuildDeck,
  enabled = true,
}: {
  question: string;
  onQuestion: (value: string) => void;
  flags: WorkflowsStatus;
  forecast: ForecastState | null;
  recommend: RecommendOut | null;
  deck: DeckOut | null;
  busy: "idle" | "forecast" | "recommend" | "deck";
  error: string | null;
  verified: boolean;
  forecastStages: DeckStage[];
  onRunForecast: () => void;
  onUseLatest: () => void;
  onBuildDeck: () => void;
  enabled?: boolean;
}) {
  if (!enabled) return null;
  const cards = recommend?.cards || [];
  const deckStages = deck?.stages?.length ? deck.stages : busy === "deck" ? DECK_STAGES : [];

  return (
    <section className="fap" data-testid="forecast-action-panel">
      <div className="fap-header-row">
        <div>
          <div className="fap-kicker">
            <span className="fap-kicker-label">Forecast and decide</span>
            {verified ? (
              <span className="fap-proof" data-testid="fap-verified">
                <span className="fap-proof-dot" />
                Verified evidence
              </span>
            ) : (
              <span className="fap-kicker-label">No verified run yet</span>
            )}
          </div>
          <h2 className="fap-title">What should I do?</h2>
          <p className="fap-lede">
            Run a live forecast on this Space, or seed from the latest verified Studio answer.
            Recommendations stay grounded in those rows. One click builds a board deck.
          </p>
        </div>
        <button
          type="button"
          className="fap-btn fap-btn-primary"
          data-testid="fap-build-deck"
          disabled={busy !== "idle" || !verified}
          onClick={onBuildDeck}
        >
          {busy === "deck" ? "Building deck…" : "Build board deck"}
        </button>
      </div>

      <div className="fap-toolbar">
        <input
          className="fap-question"
          data-testid="fap-question"
          value={question}
          onChange={(event) => onQuestion(event.target.value)}
          placeholder="What should the forecast watch?"
        />
        <button
          type="button"
          className="fap-btn"
          data-testid="fap-run-forecast"
          disabled={busy !== "idle" || !flags.ml_studio}
          onClick={onRunForecast}
        >
          {busy === "forecast" ? "Forecasting…" : "Run forecast"}
        </button>
        <button type="button" className="fap-btn" data-testid="fap-use-latest" disabled={busy !== "idle"} onClick={onUseLatest}>
          Use latest verified answer
        </button>
      </div>

      {forecastStages.length ? <StageRow stages={forecastStages} testId="fap-forecast-stages" /> : null}

      {forecast?.summary ? (
        <p className="fap-lede" data-testid="fap-forecast-summary">
          {forecast.summary}
        </p>
      ) : null}

      {busy === "recommend" ? <p className="fap-empty">Writing action cards from the verified rows…</p> : null}

      {recommend?.status === "insufficient_evidence" ? (
        <p className="fap-empty" data-testid="fap-abstain">
          Not enough verified evidence for a recommendation. Run a forecast or seed from a
          verified answer that returned rows.
        </p>
      ) : null}

      {cards.length ? (
        <ul className="fap-cards" data-testid="fap-cards">
          {cards.map((card) => (
            <li key={card.id} className="fap-card" data-testid="fap-action-card" data-priority={card.priority}>
              <div className="fap-card-top">
                <h3>{card.title}</h3>
                <span className={`fap-pill fap-pill-${card.priority}`}>{card.priority}</span>
              </div>
              <p className="fap-summary">{card.summary}</p>
              {card.rationale_numbers.length ? (
                <ul className="fap-metrics">
                  {card.rationale_numbers.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              ) : null}
              {card.estimated_impact ? <p className="fap-impact">Impact: {card.estimated_impact}</p> : null}
              {card.assumptions.length ? (
                <ul className="fap-assumptions">
                  {card.assumptions.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
              ) : null}
              <p className="fap-next">Next: {card.suggested_next_step.replace(/_/g, " ")}</p>
            </li>
          ))}
        </ul>
      ) : null}

      {deckStages.length ? <StageRow stages={deckStages} testId="fap-deck-stages" /> : null}

      {deck?.artifacts?.length ? (
        <div className="fap-artifacts" data-testid="fap-artifacts">
          {deck.artifacts.map((item) => (
            <a key={item.kind} className="fap-artifact" href={item.href} target="_blank" rel="noreferrer">
              {item.label}
            </a>
          ))}
        </div>
      ) : null}

      {error ? (
        <p className="fap-error" data-testid="fap-error">
          {error}
        </p>
      ) : null}
    </section>
  );
}

function StageRow({ stages, testId }: { stages: DeckStage[]; testId: string }) {
  return (
    <ol className="fap-stages" data-testid={testId}>
      {stages.map((stage) => (
        <li key={stage.id} className="fap-stage" data-status={stage.status} data-stage={stage.id}>
          {stage.label}
        </li>
      ))}
    </ol>
  );
}
