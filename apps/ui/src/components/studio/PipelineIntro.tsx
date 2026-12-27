import { useEffect, useState } from "react";
import {
  PIPELINE_STAGES,
  prefersReducedMotion,
  reducedMotionQuery,
  wrapPipelineStage,
  type PipelineStageId,
} from "@/lib/studioGuide";
import "./pipelineIntro.css";

const TICK_MS = 2800;

type Props = {
  /** Tests and replay pass this. Unset means the host decided it is open. */
  open?: boolean;
  stage?: number;
  onDismiss?: () => void;
  onStartTour?: () => void;
};

export function PipelineIntro({ open = true, stage, onDismiss, onStartTour }: Props) {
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
      aria-label="What happens in Studio"
    >
      <div className="pipeline-intro__head">
        <div>
          <p className="pipeline-intro__kicker">What is happening</p>
          <h2 className="pipeline-intro__title">The live path through Studio</h2>
          <p className="pipeline-intro__lede">
            Connect a source, ask, then make a report. SQL runs read-only. A figure that is not in
            the rows is not served.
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

function AskScene() {
  return (
    <>
      <pre className="pipe-sql" data-testid="pipeline-intro-sql">
        SELECT category, SUM(value) FROM granted_tables GROUP BY category
      </pre>
      <span className="pipe-badge" data-testid="pipeline-intro-verified">
        <span className="pipe-dot" /> Verified
      </span>
      <table className="pipe-rows">
        <thead>
          <tr>
            <th>category</th>
            <th>value</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Packing</td>
            <td>42</td>
          </tr>
          <tr>
            <td>Cold</td>
            <td>18</td>
          </tr>
        </tbody>
      </table>
    </>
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
          <strong>Board pack</strong>
          <span>From verified rows</span>
        </div>
      </div>
    </>
  );
}
