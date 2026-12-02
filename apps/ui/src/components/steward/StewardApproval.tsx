import { useEffect, useMemo, useState } from "react";
import {
  approveOntologyItem,
  approveOntologyVersion,
  confirmReadyJoins,
  draftItemLabel,
  evidenceFromPayload,
  fetchOntologyDiff,
  fetchReadyJoins,
  itemAuditLine,
  joinDecisionNeeded,
  joinOriginCopy,
  loadRefusal,
  revokeOntologyItem,
  stewardRefusal,
  type OntologyDiff,
  type OntologyDraftItem,
  type OntologyEvidence,
  type ReadyJoinCandidate,
  StewardApiError,
} from "@/lib/ontologyApi";

const KINDS = ["object", "measure", "link", "grain", "pii"] as const;

export const STEWARD_EMPTY =
  "No draft items to review. Ask the FDE to compile or propose the ontology for this Space first.";

export const STEWARD_NO_SPACE = "Pick a Space first. The draft for that Space will appear here.";

function kindItems(items: OntologyDraftItem[], kind: string): OntologyDraftItem[] {
  return items.filter((row) => row.kind === kind);
}

function evidenceLines(evidence: OntologyEvidence): string[] {
  const lines: string[] = [];
  if (evidence.child_distinct != null) lines.push(`child_distinct ${evidence.child_distinct}`);
  if (evidence.matched_parent_keys != null) {
    lines.push(`matched keys ${evidence.matched_parent_keys}`);
  }
  if (evidence.coverage != null) lines.push(`coverage ${evidence.coverage}`);
  if (evidence.max_fanout != null) lines.push(`max_fanout ${evidence.max_fanout}`);
  return lines;
}

function asError(err: unknown, fallback: string): string {
  if (err instanceof StewardApiError) return err.message;
  return fallback;
}

export function StewardApprovalView({
  spaceId,
  items,
  joins,
  versionId,
  loading,
  error,
  busyId,
  notice,
  onApprove,
  onRevoke,
  onApproveVersion,
  onConfirmJoin,
}: {
  spaceId: string | null;
  items: OntologyDraftItem[];
  joins: ReadyJoinCandidate[];
  versionId: string | null;
  loading: boolean;
  error: string | null;
  busyId: string | null;
  notice: string | null;
  onApprove: (id: string) => void;
  onRevoke: (id: string) => void;
  onApproveVersion: () => void;
  onConfirmJoin: (id: string) => void;
}) {
  const grouped = useMemo(
    () => KINDS.map((kind) => ({ kind, rows: kindItems(items, kind) })).filter((g) => g.rows.length),
    [items],
  );
  const pendingJoins = joins.filter((row) => row.needs_confirm);
  const empty = !loading && !error && items.length === 0 && pendingJoins.length === 0;

  return (
    <section
      id="steward-approval"
      data-testid="steward-approval"
      className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-4 py-4"
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
        Steward approval
      </p>
      <p className="mt-2 text-sm text-[var(--color-ink)]">
        Review the draft for this Space. Nothing is approved until you say so.
      </p>
      {!spaceId ? (
        <p data-testid="steward-empty" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          {STEWARD_NO_SPACE}
        </p>
      ) : null}
      {loading ? (
        <p data-testid="steward-loading" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          Loading the draft…
        </p>
      ) : null}
      {error ? (
        <p data-testid="steward-error" className="mt-3 text-sm text-[var(--color-danger)]">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p data-testid="steward-notice" className="mt-3 text-sm text-[var(--color-ink)]">
          {notice}
        </p>
      ) : null}
      {empty && spaceId ? (
        <p data-testid="steward-empty" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          {STEWARD_EMPTY}
        </p>
      ) : null}
      {grouped.map((group) => (
        <div key={group.kind} className="mt-4" data-testid={`steward-kind-${group.kind}`}>
          <p className="text-xs font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
            {group.kind}s
          </p>
          <ul className="mt-2 flex flex-col gap-2">
            {group.rows.map((item) => (
              <DraftCard
                key={item.id}
                item={item}
                busy={busyId === item.id}
                onApprove={() => onApprove(item.id)}
                onRevoke={() => onRevoke(item.id)}
              />
            ))}
          </ul>
        </div>
      ))}
      {pendingJoins.length ? (
        <div className="mt-4" data-testid="steward-ready-joins">
          <p className="text-xs font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
            Joins waiting for a decision
          </p>
          <ul className="mt-2 flex flex-col gap-2">
            {pendingJoins.map((row) => (
              <li
                key={row.id}
                data-testid={`steward-join-${row.id}`}
                className="border border-[var(--color-line)] px-3 py-2"
              >
                <p className="font-mono text-sm">
                  {row.from_table}.{row.from_column} {"->"} {row.to_table}.{row.to_column}
                </p>
                <p className="mt-1 text-xs text-[var(--color-ink-muted)]">{joinOriginCopy(row.origin)}</p>
                <p className="mt-1 text-sm text-[var(--color-ink)]">
                  Confirm this join only if the steward agrees it is the intended grain. Nothing is
                  auto-approved.
                </p>
                <button
                  type="button"
                  data-testid={`steward-confirm-join-${row.id}`}
                  disabled={busyId === row.id}
                  onClick={() => onConfirmJoin(row.id)}
                  className="mt-2 min-h-11 border border-[var(--color-line)] px-3 text-sm hover:border-[var(--color-accent)]"
                >
                  Confirm join
                </button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {versionId && items.some((row) => row.status === "proposed") ? (
        <button
          type="button"
          data-testid="steward-approve-version"
          disabled={busyId === "version"}
          onClick={onApproveVersion}
          className="mt-4 min-h-11 border border-[var(--color-accent)] px-3 text-sm text-[var(--color-accent)] hover:bg-[var(--color-accent)] hover:text-white"
        >
          Approve this version
        </button>
      ) : null}
    </section>
  );
}

function DraftCard({
  item,
  busy,
  onApprove,
  onRevoke,
}: {
  item: OntologyDraftItem;
  busy: boolean;
  onApprove: () => void;
  onRevoke: () => void;
}) {
  const evidence = evidenceFromPayload(item.payload);
  const lines = evidenceLines(evidence);
  const decision = joinDecisionNeeded(item);
  const audit = itemAuditLine(item);
  const proposed = item.status === "proposed";
  return (
    <li
      data-testid={`steward-item-${item.id}`}
      className="border border-[var(--color-line)] px-3 py-2"
    >
      <p className="font-medium text-[var(--color-ink)]">{draftItemLabel(item)}</p>
      <p className="mt-0.5 font-mono text-[11px] text-[var(--color-ink-muted)]">
        {item.kind} · {item.status}
      </p>
      {lines.length ? (
        <p data-testid={`steward-evidence-${item.id}`} className="mt-1 text-xs text-[var(--color-ink-muted)]">
          {lines.join(" · ")}
        </p>
      ) : null}
      {decision ? (
        <p data-testid={`steward-decision-${item.id}`} className="mt-1 text-sm text-[var(--color-ink)]">
          {decision}
        </p>
      ) : null}
      {audit ? (
        <p data-testid={`steward-audit-${item.id}`} className="mt-1 text-xs text-[var(--color-ink-muted)]">
          {audit}
        </p>
      ) : null}
      {proposed ? (
        <div className="mt-2 flex flex-wrap gap-2">
          <button
            type="button"
            data-testid={`steward-approve-${item.id}`}
            disabled={busy}
            onClick={onApprove}
            className="min-h-11 border border-[var(--color-accent)] px-3 text-sm text-[var(--color-accent)]"
          >
            Approve
          </button>
          <button
            type="button"
            data-testid={`steward-revoke-${item.id}`}
            disabled={busy}
            onClick={onRevoke}
            className="min-h-11 border border-[var(--color-line)] px-3 text-sm"
          >
            Revoke
          </button>
        </div>
      ) : null}
    </li>
  );
}

export function StewardApproval({
  spaceId,
  enabled,
  initialDiff,
  initialJoins,
}: {
  spaceId: string | null;
  enabled: boolean;
  initialDiff?: OntologyDiff | null;
  initialJoins?: ReadyJoinCandidate[] | null;
}) {
  const [diff, setDiff] = useState<OntologyDiff | null>(initialDiff ?? null);
  const [items, setItems] = useState<OntologyDraftItem[]>(() =>
    initialDiff
      ? [
          ...initialDiff.proposed_only,
          ...initialDiff.changed,
          ...initialDiff.same,
          ...initialDiff.approved_only,
        ]
      : [],
  );
  const [joins, setJoins] = useState<ReadyJoinCandidate[]>(initialJoins ?? []);
  const [loading, setLoading] = useState(!initialDiff && enabled);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled || initialDiff) return;
    if (!(spaceId ?? "").trim()) {
      setDiff(null);
      setItems([]);
      setLoading(false);
      setError(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    void Promise.all([fetchOntologyDiff(spaceId), fetchReadyJoins()])
      .then(([body, nextJoins]) => {
        if (cancelled) return;
        setDiff(body);
        setItems([...body.proposed_only, ...body.changed, ...body.same, ...body.approved_only]);
        if (!initialJoins) setJoins(nextJoins);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(asError(err, loadRefusal()));
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [enabled, spaceId, initialDiff, initialJoins]);

  if (!enabled) return null;

  const replaceItem = (next: OntologyDraftItem) => {
    setItems((prev) => {
      const rest = prev.filter((row) => row.id !== next.id);
      return [...rest, next];
    });
  };

  const run = async (id: string, work: () => Promise<void>) => {
    setBusyId(id);
    setNotice(null);
    setError(null);
    try {
      await work();
    } catch (err: unknown) {
      setError(asError(err, stewardRefusal(0, null)));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <StewardApprovalView
      spaceId={spaceId}
      items={items}
      joins={joins}
      versionId={diff?.version_id ?? null}
      loading={loading}
      error={error}
      busyId={busyId}
      notice={notice}
      onApprove={(id) => {
        void run(id, async () => {
          const next = await approveOntologyItem(id);
          replaceItem(next);
        });
      }}
      onRevoke={(id) => {
        void run(id, async () => {
          const next = await revokeOntologyItem(id);
          replaceItem(next);
        });
      }}
      onApproveVersion={() => {
        const versionId = diff?.version_id;
        if (!versionId) return;
        void run("version", async () => {
          const result = await approveOntologyVersion(versionId);
          setNotice(`Approved ${result.approved} item(s) in this version.`);
          const body = await fetchOntologyDiff(spaceId);
          setDiff(body);
          setItems([
            ...body.proposed_only,
            ...body.changed,
            ...body.same,
            ...body.approved_only,
          ]);
        });
      }}
      onConfirmJoin={(id) => {
        void run(id, async () => {
          const result = await confirmReadyJoins([id]);
          const confirmed = result.confirmed[0];
          setJoins((prev) =>
            prev.map((row) =>
              row.id === id
                ? { ...row, ...(confirmed ?? {}), needs_confirm: false, status: confirmed?.status ?? "confirmed" }
                : row,
            ),
          );
          setNotice("Join confirmed.");
        });
      }}
    />
  );
}
