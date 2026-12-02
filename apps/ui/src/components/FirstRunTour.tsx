import { useCallback, useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useApp } from "@/context/AppContext";
import { useFeatures } from "@/lib/features";
import {
  fillTourComposer,
  readTourRecord,
  requestTourReplay,
  TOUR_REPLAY_EVENT,
  tourQuestions,
  tourSteps,
  writeTourRecord,
  type TourRecord,
  type TourStep,
} from "@/lib/firstRunTour";

export function ReplayTourButton({ className }: { className?: string }) {
  return (
    <button
      type="button"
      data-testid="replay-tour"
      onClick={() => requestTourReplay()}
      className={`${
        className ??
        "text-[11px] text-[var(--color-ink-muted)] hover:text-[var(--color-ink)] hover:underline"
      } max-lg:inline-flex max-lg:min-h-11 max-lg:items-center`}
    >
      Replay tour
    </button>
  );
}

export function FirstRunTourView({
  steps,
  stepIndex,
  example,
  onSkip,
  onNext,
  onBack,
  onFill,
}: {
  steps: TourStep[];
  stepIndex: number;
  example: string | null;
  onSkip: () => void;
  onNext: () => void;
  onBack: () => void;
  onFill: (question: string) => void;
}) {
  const step = steps[stepIndex];
  if (!step) return null;
  const last = stepIndex >= steps.length - 1;
  return (
    <aside
      data-testid="first-run-tour"
      data-tour-step={step.id}
      aria-label="Getting started tour"
      className="pointer-events-auto fixed top-16 right-4 z-30 w-[min(20rem,calc(100vw-2rem))] border border-[var(--color-line)] bg-[var(--color-panel)] px-4 py-3 shadow-sm max-lg:top-14"
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
        Getting started
      </p>
      <p className="mt-1 text-xs text-[var(--color-ink-muted)]" data-testid="tour-progress">
        Step {stepIndex + 1} of {steps.length}
      </p>
      <h2 className="mt-2 text-sm font-semibold text-[var(--color-ink)]">{step.title}</h2>
      <p className="mt-1 text-sm text-[var(--color-ink-muted)]">{step.body}</p>
      {step.id === "ask" && example ? (
        <button
          type="button"
          data-testid="tour-fill-example"
          onClick={() => onFill(example)}
          className="mt-3 w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-3 py-2 text-left text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)] max-lg:min-h-11 max-lg:flex max-lg:items-center"
        >
          Put in the box: {example}
        </button>
      ) : null}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="tour-skip"
          onClick={onSkip}
          className="inline-flex items-center text-xs text-[var(--color-ink-muted)] hover:underline max-lg:min-h-11"
        >
          Skip
        </button>
        <span className="ml-auto flex gap-2">
          {stepIndex > 0 ? (
            <button
              type="button"
              data-testid="tour-back"
              onClick={onBack}
              className="inline-flex items-center border border-[var(--color-line)] px-2.5 py-1 text-xs text-[var(--color-ink)] max-lg:min-h-11"
            >
              Back
            </button>
          ) : null}
          <button
            type="button"
            data-testid="tour-next"
            onClick={onNext}
            className="inline-flex items-center border border-[var(--color-accent)] bg-[var(--color-accent)] px-2.5 py-1 text-xs font-medium text-[var(--color-on-accent)] max-lg:min-h-11"
          >
            {last ? "Done" : "Next"}
          </button>
        </span>
      </div>
    </aside>
  );
}

export function FirstRunTour() {
  const { productMode, suggestions } = useApp();
  const features = useFeatures();
  const readyGuide = features?.ready_guide === true;
  const navigate = useNavigate();
  const location = useLocation();
  const [record, setRecord] = useState<TourRecord>(readTourRecord);
  const questions = tourQuestions(suggestions);
  const steps = useMemo(
    () => tourSteps({ mode: productMode, readyGuide, includeCreate: true }),
    [productMode, readyGuide],
  );

  const persist = useCallback((next: TourRecord) => {
    writeTourRecord(next);
    setRecord(next);
  }, []);

  const go = useCallback(
    (index: number) => {
      const clamped = Math.max(0, Math.min(index, steps.length - 1));
      persist({ status: "open", step: clamped });
      const href = steps[clamped]?.href;
      if (href && location.pathname !== href) navigate(href);
    },
    [steps, persist, location.pathname, navigate],
  );

  useEffect(() => {
    const onReplay = () => go(0);
    window.addEventListener(TOUR_REPLAY_EVENT, onReplay);
    return () => window.removeEventListener(TOUR_REPLAY_EVENT, onReplay);
  }, [go]);

  const stepIndex = record.status === "open" ? Math.min(record.step, Math.max(0, steps.length - 1)) : 0;

  if (features === null || record.status === "done" || steps.length === 0) return null;

  const skip = () => persist({ status: "done" });
  const next = () => {
    if (stepIndex >= steps.length - 1) persist({ status: "done" });
    else go(stepIndex + 1);
  };
  const back = () => go(Math.max(0, stepIndex - 1));

  return (
    <FirstRunTourView
      steps={steps}
      stepIndex={stepIndex}
      example={questions[0] ?? null}
      onSkip={skip}
      onNext={next}
      onBack={back}
      onFill={fillTourComposer}
    />
  );
}
