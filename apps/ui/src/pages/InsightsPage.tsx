import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Navigate } from "react-router-dom";
import { InsightProofCard } from "@/components/InsightProofCard";
import { PageHeader } from "@/components/PageShell";
import { useApp } from "@/context/AppContext";
import {
  createApprovalFlow,
  confirmPin,
  fetchInsightProofStatus,
  listPins,
  type FetchLike,
  previewPin,
  replayPin,
  runInsightProof,
  type ApprovalState,
  type InsightItem,
  type PinSummary,
} from "@/lib/insightProof";

/**
 * INS-PROOF-03 - /insights. The nav link is hidden unless GET /v1/features
 * says insight_proof is on, and this page is not mounted until then, so a
 * flag-off visit never calls /v1/insight-proof/status.
 *
 * Once mounted, it asks GET /v1/insight-proof/status first. Any status other
 * than a 2xx that says enabled, and a fetch that rejects (API down), redirect
 * home, and nothing of the feature renders before the answer.
 */

/** One pin's replay, as the page shows it. Nothing here is a figure of its own. */
export type ReplayState =
  | { running: true }
  | { running: false; error: string; code?: string }
  | { running: false; outcome: string };

const REFUSAL_SENTENCE = "This replay could not be completed. Nothing was changed, so try again later.";

function driftLabels(proof: InsightItem["proof"]): string[] {
  const d = proof.drift;
  if (!d) return [];
  const all = [...d.labels_changed, ...d.labels_added, ...d.labels_removed];
  return Array.from(new Set(all.map((l) => l ?? "(no value)")));
}

/** Turns a replay response into what the pin row says, using only fields it returned. */
export function replayOutcome(
  got: Awaited<ReturnType<typeof replayPin>>,
): { state: ReplayState; item: InsightItem | null } {
  if (!got.ok) {
    return { state: { running: false, error: REFUSAL_SENTENCE, code: got.refusal.code }, item: null };
  }
  const body = got.body;
  const verdict = body.verdict ?? body.proof?.verdict;
  if (verdict === "refused" || !body.envelope || body.envelope.abstained) {
    const code = (body.proof as { code?: string | null } | undefined)?.code ?? undefined;
    const text = body.envelope?.text?.trim();
    return {
      state: { running: false, error: text || REFUSAL_SENTENCE, code: code ?? undefined },
      item: null,
    };
  }
  if (verdict === "unchanged") return { state: { running: false, outcome: "Unchanged" }, item: body };
  if (verdict === "definition_changed") {
    return {
      state: { running: false, outcome: "Changed: the definition of this figure changed." },
      item: body,
    };
  }
  if (verdict === "changed") {
    const labels = driftLabels(body.proof);
    return {
      state: {
        running: false,
        outcome: labels.length ? `Changed: ${labels.join(", ")}` : "Changed since it was approved.",
      },
      item: body,
    };
  }
  return { state: { running: false, error: REFUSAL_SENTENCE }, item: null };
}

export type InsightsView =
  | { kind: "loading" }
  | { kind: "missing" }
  | { kind: "error"; message: string }
  | {
      kind: "ready";
      items: InsightItem[];
      pins: PinSummary[];
      /** True when the pin list could not be loaded; it is then not an empty list. */
      pinsError?: boolean;
      replayStates?: Record<string, ReplayState>;
      replays: Record<string, InsightItem>;
      approvals: Record<string, ApprovalState>;
    };

/** Only a 2xx means the routes are mounted; anything else, the page does not exist. */
export function statusToView(status: number): "missing" | "ready" {
  return status >= 200 && status < 300 ? "ready" : "missing";
}

/** The status call, never rejecting: unreachable or not enabled is "missing". */
export async function resolveStatus(fetchImpl?: FetchLike): Promise<"missing" | "ready"> {
  try {
    const got = await fetchInsightProofStatus(fetchImpl);
    return statusToView(got.status) === "ready" && got.enabled ? "ready" : "missing";
  } catch {
    return "missing";
  }
}

export function InsightsPageView({
  view,
  onApprove,
  onConfirm,
  onCancel,
  onReplay,
  onRetryPins,
}: {
  view: InsightsView;
  onApprove?: (insightId: string) => void;
  onConfirm?: (insightId: string) => void;
  onCancel?: (insightId: string) => void;
  onReplay?: (assetId: string) => void;
  onRetryPins?: () => void;
}) {
  if (view.kind === "missing") return <Navigate to="/" replace />;
  if (view.kind === "loading") return null;
  return (
    <div className="mx-auto max-w-4xl p-6">
      <PageHeader
        phase="Checked figures"
        title="Proven insights"
        blurb="Each figure comes from a query that was run twice and checked against its total."
      />
      {view.kind === "error" ? (
        <p className="mt-6 text-sm" data-testid="insights-error">
          {view.message}
        </p>
      ) : null}
      {view.kind === "ready" ? (
        <>
          <section className="mt-6 space-y-4" data-testid="insights-proven">
            {view.items.map((item) => {
              const id = item.proof.insight_id ?? item.envelope.text;
              return (
                <InsightProofCard
                  key={id}
                  item={item}
                  approval={view.approvals[id]}
                  onApprove={onApprove ? () => onApprove(id) : undefined}
                  onConfirm={onConfirm ? () => onConfirm(id) : undefined}
                  onCancel={onCancel ? () => onCancel(id) : undefined}
                />
              );
            })}
          </section>
          <section className="mt-8" data-testid="insights-pins">
            <h2 className="text-sm font-semibold">Approved pins</h2>
            {view.pinsError ? (
              <div className="mt-2 text-xs" data-testid="pins-error">
                <p>Could not load approved numbers.</p>
                <button
                  type="button"
                  data-testid="pins-retry"
                  className="mt-1 border border-[var(--color-line)] px-2 py-1"
                  onClick={onRetryPins}
                >
                  Try again
                </button>
              </div>
            ) : view.pins.length === 0 ? (
              <p className="mt-2 text-xs">
                No pins yet. Approve a proven insight on this page to pin it here.
              </p>
            ) : null}
            <ul className="mt-2 space-y-3">
              {view.pins.map((pin) => {
                const replay = view.replays[pin.asset_id];
                const rs = view.replayStates?.[pin.asset_id];
                const running = rs !== undefined && rs.running;
                return (
                  <li key={pin.asset_id} className="text-xs">
                    <p>
                      {pin.headline ?? `Headline withheld (${pin.headline_withheld ?? "unknown"})`}{" "}
                      (approved {pin.approved_at} by {pin.approved_by})
                    </p>
                    <button
                      type="button"
                      data-testid="pin-replay"
                      className="mt-1 border border-[var(--color-line)] px-2 py-1"
                      disabled={running}
                      onClick={onReplay ? () => onReplay(pin.asset_id) : undefined}
                    >
                      {running ? "Replaying…" : "Replay now"}
                    </button>
                    {rs && !rs.running && "error" in rs ? (
                      <p className="mt-1" data-testid="pin-replay-error">
                        {rs.error}
                        {rs.code ? (
                          <span className="ml-1 text-[10px] opacity-60" title={rs.code}>
                            ({rs.code})
                          </span>
                        ) : null}
                      </p>
                    ) : null}
                    {rs && !rs.running && "outcome" in rs ? (
                      <p className="mt-1" data-testid="pin-replay-outcome">
                        {rs.outcome}
                      </p>
                    ) : null}
                    {replay ? (
                      <div className="mt-2">
                        <InsightProofCard item={replay} />
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </section>
        </>
      ) : null}
    </div>
  );
}

export function InsightsPage() {
  const { activeSpaceId } = useApp();
  const [view, setView] = useState<InsightsView>({ kind: "loading" });
  const flows = useRef<Record<string, ReturnType<typeof createApprovalFlow>>>({});

  const load = useCallback(async () => {
    if ((await resolveStatus()) === "missing") return setView({ kind: "missing" });
    let run: Awaited<ReturnType<typeof runInsightProof>>;
    let pins: Awaited<ReturnType<typeof listPins>> | null;
    try {
      [run, pins] = await Promise.all([
        runInsightProof(activeSpaceId),
        listPins(activeSpaceId).catch(() => null),
      ]);
    } catch {
      return setView({ kind: "error", message: "The insight service could not be reached." });
    }
    if (!run.ok) return setView({ kind: "error", message: run.refusal.code });
    setView({
      kind: "ready",
      items: run.body.insights,
      pins: pins && pins.ok ? pins.body.pins : [],
      pinsError: !(pins && pins.ok),
      replayStates: {},
      replays: {},
      approvals: {},
    });
  }, [activeSpaceId]);

  useEffect(() => {
    flows.current = {};
    void load();
  }, [load]);

  const retryPins = useCallback(async () => {
    let got: Awaited<ReturnType<typeof listPins>> | null;
    try {
      got = await listPins(activeSpaceId);
    } catch {
      got = null;
    }
    setView((v) =>
      v.kind === "ready"
        ? got && got.ok
          ? { ...v, pins: got.body.pins, pinsError: false }
          : { ...v, pinsError: true }
        : v,
    );
  }, [activeSpaceId]);

  const replaying = useRef<Set<string>>(new Set());

  const setApproval = useCallback((id: string, s: ApprovalState) => {
    setView((v) => (v.kind === "ready" ? { ...v, approvals: { ...v.approvals, [id]: s } } : v));
    if (s.phase === "pinned") void load();
  }, [load]);

  const flowFor = useCallback(
    (id: string) => {
      flows.current[id] ??= createApprovalFlow(
        { preview: previewPin, confirm: confirmPin },
        activeSpaceId,
        id,
        (s) => setApproval(id, s),
      );
      return flows.current[id];
    },
    [activeSpaceId, setApproval],
  );

  const handlers = useMemo(
    () => ({
      onApprove: (id: string) => void flowFor(id).approve(),
      onConfirm: (id: string) => void flowFor(id).confirm(),
      onCancel: (id: string) => flowFor(id).cancel(),
      onReplay: async (assetId: string) => {
        if (replaying.current.has(assetId)) return;
        replaying.current.add(assetId);
        const patch = (state: ReplayState, item: InsightItem | null) =>
          setView((v) => {
            if (v.kind !== "ready") return v;
            const replays = { ...v.replays };
            if (item) replays[assetId] = item;
            else delete replays[assetId];
            return { ...v, replays, replayStates: { ...v.replayStates, [assetId]: state } };
          });
        patch({ running: true }, null);
        try {
          const { state, item } = replayOutcome(await replayPin(assetId));
          patch(state, item);
        } catch {
          patch({ running: false, error: REFUSAL_SENTENCE }, null);
        } finally {
          replaying.current.delete(assetId);
        }
      },
    }),
    [flowFor],
  );

  return <InsightsPageView view={view} {...handlers} onRetryPins={() => void retryPins()} />;
}
