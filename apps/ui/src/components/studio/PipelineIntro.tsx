import { useEffect, useState } from "react";
import {
  PIPELINE_STAGES,
  prefersReducedMotion,
  reducedMotionQuery,
  wrapPipelineStage,
  type PipelineStageId,
} from "@/lib/studioGuide";
import { scopeChipLabel } from "@/lib/scopeChipLabel";
import "./pipelineIntro.css";

const TICK_MS = 2800;

type Props = {
  /** Tests and replay pass this. Unset means the host decided it is open. */
  open?: boolean;
  stage?: number;
  onDismiss?: () => void;
  onStartTour?: () => void;
  /** Live Space name from Studio. Never a demo label. */
  spaceName?: string | null;
  /** Live source count from Studio. Null means not loaded yet, not zero. */
  sourceCount?: number | null;
};

export function PipelineIntro({
  open = true,
  stage,
  onDismiss,
  onStartTour,
  spaceName = null,
  sourceCount = null,
}: Props) {
  const [tick, setTick] = useState(0);
  const reduced = prefersReducedMotion(reducedMotionQuery());
  const active = stage ?? wrapPipelineStage(tick);
  const current = PIPELINE_STAGES[active] ?? PIPELINE_STAGES[0];

  useEffect(() => {
    if (!open || reduced || stage != null) return;
    const id = window.setInterval(() => setTick((n) => n + 1), TICK_MS);
    return () => window.clearInterval(id);
  }, [open, reduced, stage]);

  if (!open) return null;

  return (
    <section
      data-testid="pipeline-intro"
      className="pipeline-intro"
      data-stage={current.id}
      aria-label="Interactive walkthrough preview"
    >
      <div className="pipeline-intro__head">
        <div>
          <p className="pipeline-intro__kicker">Interactive walkthrough preview</p>
          <h2 className="pipeline-intro__title">How Studio works</h2>
          <p className="pipeline-intro__lede">
            Connect a source, inspect the granted schema, ask with SQL that DMS checks, then export
            a deck or app. This card is a preview of those stages, not a live query.
          </p>
          <p className="pipeline-intro__space" data-testid="pipeline-intro-space">
            {scopeChipLabel(spaceName, sourceCount)}
          </p>
        </div>
        <button
          type="button"
          data-testid="pipeline-intro-dismiss"
          className="pipeline-intro__dismiss"
          aria-label="Dismiss intro"
          onClick={onDismiss}
        >
          Dismiss
        </button>
      </div>

      <ol className="pipeline-intro__rail">
        {PIPELINE_STAGES.map((item, index) => (
          <li key={item.id}>
            <button
              type="button"
              className="pipeline-intro__step"
              data-testid={`pipeline-intro-step-${item.id}`}
              aria-current={index === active ? "step" : undefined}
              onClick={() => setTick(index)}
            >
              <span className="pipeline-intro__n">{item.n}</span>
              <span className="pipeline-intro__step-title">{item.title}</span>
              <span className="pipeline-intro__step-kicker">{item.kicker}</span>
            </button>
          </li>
        ))}
      </ol>

      <div className="pipeline-intro__scene" aria-live="polite">
        <StagePanel id="connect" on={current.id === "connect"} />
        <StagePanel id="schema" on={current.id === "schema"} />
        <StagePanel id="ask" on={current.id === "ask"} />
        <StagePanel id="create" on={current.id === "create"} />
      </div>

      <div className="pipeline-intro__actions">
        <button
          type="button"
          data-testid="pipeline-intro-tour"
          className="pipeline-intro__tour"
          onClick={onStartTour}
        >
          Take the tour
        </button>
        <button
          type="button"
          data-testid="pipeline-intro-skip"
          className="pipeline-intro__skip"
          onClick={onDismiss}
        >
          Skip for now
        </button>
      </div>
    </section>
  );
}

function StagePanel({ id, on }: { id: PipelineStageId; on: boolean }) {
  const stage = PIPELINE_STAGES.find((item) => item.id === id);
  if (!stage) return null;
  return (
    <div
      className={`pipeline-intro__panel${on ? " is-on" : ""}`}
      data-testid={`pipeline-intro-panel-${id}`}
      hidden={!on}
    >
      <div className="pipeline-intro__caption">
        <strong>
          {stage.n}. {stage.title}
        </strong>
        <p>{stage.body}</p>
      </div>
      <div className="pipeline-intro__live">
        {id === "connect" ? <ConnectScene /> : null}
        {id === "schema" ? <SchemaScene /> : null}
        {id === "ask" ? <AskScene /> : null}
        {id === "create" ? <CreateScene /> : null}
      </div>
    </div>
  );
}

function ConnectScene() {
  return (
    <>
      <span className="pipe-node pipe-node--db">Database</span>
      <span className="pipe-cable pipe-cable--a" />
      <span className="pipe-node pipe-node--xlsx">Excel</span>
      <span className="pipe-cable pipe-cable--b" />
      <span className="pipe-pulse" />
      <span className="pipe-node pipe-node--space">Space</span>
    </>
  );
}

function SchemaScene() {
  return (
    <ul className="pipe-schema" data-testid="pipeline-intro-schema">
      <li>Tables</li>
      <li>Columns</li>
      <li>Links</li>
    </ul>
  );
}

function AskScene() {
  return (
    <ol className="pipe-flow" data-testid="pipeline-intro-ask">
      <li>Question</li>
      <li>SQL</li>
      <li>Figure check</li>
    </ol>
  );
}

function CreateScene() {
  return (
    <>
      <div className="pipe-chart" data-testid="pipeline-intro-chart" aria-hidden="true">
        <span className="pipe-bar" />
        <span className="pipe-bar" />
        <span className="pipe-bar" />
        <span className="pipe-bar" />
      </div>
      <div className="pipe-slides" data-testid="pipeline-intro-slides" aria-hidden="true">
        <div className="pipe-slide" />
        <div className="pipe-slide" />
        <div className="pipe-slide">
          <strong>Deck</strong>
          <span>or app</span>
        </div>
      </div>
    </>
  );
}
