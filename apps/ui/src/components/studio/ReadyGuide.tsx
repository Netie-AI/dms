import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { confirmReadyJoins, joinOriginCopy, type ReadyJoinCandidate } from "@/lib/ontologyApi";
import { useFeature } from "@/lib/features";

export type ReadyStep = {
  n: number;
  id: string;
  title: string;
  proves: string;
  done: boolean;
};

export type ReadyGuideBody = {
  steps: ReadyStep[];
  progress: { done: number; total: number };
  demo: boolean;
  demo_enabled: boolean;
  questions: string[];
  questions_status: string;
  join_candidates?: ReadyJoinCandidate[];
};

/** Numbered Studio guide. Renders nothing until the flag-on route answers. */
export function ReadyGuide({ initial }: { initial?: ReadyGuideBody | null }) {
  const [guide, setGuide] = useState<ReadyGuideBody | null>(initial ?? null);
  const [demoMsg, setDemoMsg] = useState<string | null>(null);
  const [joinMsg, setJoinMsg] = useState<string | null>(null);
  const guideOn = useFeature("ready_guide");

  useEffect(() => {
    if (initial || !guideOn) return;
    let cancelled = false;
    void fetch("/api/v1/ready/guide")
      .then(async (res) => (res.ok ? ((await res.json()) as ReadyGuideBody) : null))
      .then((body) => {
        if (!cancelled && body && Array.isArray(body.steps)) setGuide(body);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [initial, guideOn]);

  const startDemo = async () => {
    setDemoMsg(null);
    const res = await fetch("/api/v1/ready/demo", { method: "POST" });
    if (!res.ok) {
      setDemoMsg("Demo did not start.");
      return;
    }
    const body = (await res.json()) as { guide?: ReadyGuideBody };
    if (body.guide && Array.isArray(body.guide.steps)) setGuide(body.guide);
    setDemoMsg("Demo data is ready. Confirm the tables, then the joins.");
  };

  const confirmJoin = async (id: string) => {
    setJoinMsg(null);
    try {
      await confirmReadyJoins([id]);
      setGuide((prev) => {
        if (!prev?.join_candidates) return prev;
        return {
          ...prev,
          join_candidates: prev.join_candidates.map((row) =>
            row.id === id ? { ...row, needs_confirm: false, status: "confirmed" } : row,
          ),
        };
      });
      setJoinMsg("Join confirmed.");
    } catch (err: unknown) {
      setJoinMsg(
        err instanceof Error
          ? err.message
          : "Join confirm did not complete. Refresh, then confirm the links that are still waiting.",
      );
    }
  };

  if (!guide) return null;
  const { done, total } = guide.progress;
  const pendingJoins = (guide.join_candidates ?? []).filter((row) => row.needs_confirm);
  return (
    <section
      data-testid="ready-guide"
      className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-4 py-4"
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
        Getting started
      </p>
      <p className="mt-2 text-sm text-[var(--color-ink)]" data-testid="ready-progress">
        Step {done} of {total} done
      </p>
      <ol className="mt-3 space-y-3">
        {guide.steps.map((step) => (
          <li key={step.id} data-testid={`ready-step-${step.id}`}>
            <p className="text-sm text-[var(--color-ink)]">
              {step.n}. {step.title}
              {step.done ? " -- done" : ""}
            </p>
            <p className="text-xs text-[var(--color-ink-muted)]">Proves: {step.proves}</p>
            {step.id === "joins" && pendingJoins.length ? (
              <ul className="mt-2 space-y-2" data-testid="ready-join-candidates">
                {pendingJoins.map((row) => (
                  <li key={row.id}>
                    <p className="font-mono text-xs">
                      {row.from_table}.{row.from_column} {"->"} {row.to_table}.{row.to_column}
                    </p>
                    <p className="text-xs text-[var(--color-ink-muted)]">{joinOriginCopy(row.origin)}</p>
                    <button
                      type="button"
                      data-testid={`ready-confirm-join-${row.id}`}
                      className="mt-1 min-h-11 border border-[var(--color-line)] px-2 text-xs"
                      onClick={() => void confirmJoin(row.id)}
                    >
                      Confirm join
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </li>
        ))}
      </ol>
      <p className="mt-3 text-sm">
        <Link
          to="/ontology#steward-approval"
          data-testid="ready-steward-link"
          className="text-[var(--color-accent)] hover:underline"
        >
          Review the draft ontology
        </Link>
      </p>
      {joinMsg ? <p className="mt-2 text-xs text-[var(--color-ink-muted)]">{joinMsg}</p> : null}
      {guide.questions.length === 5 ? (
        <div data-testid="ready-questions" className="mt-4">
          <p className="text-sm text-[var(--color-ink)]">Try these 5 questions</p>
          <ul className="mt-2 space-y-1 text-sm">
            {guide.questions.map((question) => (
              <li key={question}>{question}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {guide.demo_enabled && !guide.demo ? (
        <button
          type="button"
          data-testid="ready-demo"
          className="mt-4 border border-[var(--color-line)] px-3 py-1 text-xs"
          onClick={() => void startDemo()}
        >
          Start guided demo
        </button>
      ) : null}
      {demoMsg ? <p className="mt-2 text-xs text-[var(--color-ink-muted)]">{demoMsg}</p> : null}
    </section>
  );
}
