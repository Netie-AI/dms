import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  DependencyNotice,
  Page,
  PageHeader,
  Pill,
  Section,
  StatTile,
} from "@/components/PageShell";
import { SpaceOntologyCard } from "@/components/SpaceOntologyCard";
import { useIsLg } from "@/lib/viewport";
import { useApp } from "@/context/AppContext";
import {
  MOCK_STOCK_ASK,
  MOCK_WAREHOUSE_OPS_ID,
  shareSpacePayload,
} from "@/lib/answerDelivery";
import { createSpace, fetchSpaceSources } from "@/lib/api";
import { copyText } from "@/lib/copilotPrompts";
import { ceoSafeHref } from "@/lib/productMode";
import type { LibrarySource, SpaceSummary } from "@/lib/types";


/** What the page knows about one Space's sources. A failure here never hides the Space. */
export type SourceState =
  | { status: "loading" }
  | { status: "ok"; sources: LibrarySource[] }
  | { status: "error" };

/** One lookup per Space. A rejection becomes that Space's own error, not the page's. */
export async function loadSpaceSources(
  ids: string[],
  fetcher: typeof fetchSpaceSources = fetchSpaceSources,
  signal?: AbortSignal,
): Promise<Record<string, SourceState>> {
  const settled = await Promise.allSettled(ids.map((id) => fetcher(id, signal)));
  const out: Record<string, SourceState> = {};
  settled.forEach((r, i) => {
    out[ids[i]] =
      r.status === "fulfilled"
        ? { status: "ok", sources: r.value.sources }
        : { status: "error" };
  });
  return out;
}

export type CreateOutcome = { name: string; persisted: boolean };

/** Create, then make the new Space visible and active at once. Throws on failure. */
export async function createAndAdoptSpace(
  name: string,
  deps: {
    addSpace: (space: SpaceSummary, persisted?: boolean, hint?: string) => void;
    setActiveSpaceId: (id: string | null) => void;
    create?: typeof createSpace;
  },
): Promise<CreateOutcome> {
  const body = await (deps.create ?? createSpace)(name);
  deps.addSpace(body.space, body.persisted, body.hint);
  deps.setActiveSpaceId(body.space.id);
  return { name: body.space.name, persisted: body.persisted };
}

export function CreateNotice({
  outcome,
  onStudio,
}: {
  outcome: CreateOutcome;
  onStudio: () => void;
}) {
  return (
    <div data-testid="space-created" className="mt-2 text-sm text-[var(--color-ink-muted)]">
      <p>Space created. Next: add your files in Studio</p>
      {!outcome.persisted && <p>This Space will be lost when the app restarts.</p>}
      <button
        type="button"
        onClick={onStudio}
        className="mt-2 border border-[var(--color-accent)] px-2.5 py-1 text-xs hover:bg-[var(--color-accent-soft)]/30"
      >
        Go to Studio
      </button>
    </div>
  );
}

/** The list always renders from `spaces`; per-Space sources load or fail on their own row. */
export function SpaceRows({
  spaces,
  activeSpaceId,
  sourceState,
  isLg,
  shareFlash,
  onRetry,
  onSelect,
  onOpenChat,
  onShare,
  onMockStock,
}: {
  spaces: SpaceSummary[];
  activeSpaceId: string | null;
  sourceState: Record<string, SourceState>;
  isLg: boolean;
  shareFlash: string | null;
  onRetry: (spaceId: string) => void;
  onSelect: (spaceId: string) => void;
  onOpenChat: (spaceId: string) => void;
  onShare: (space: SpaceSummary) => void;
  onMockStock: (spaceId: string) => void;
}) {
  if (spaces.length === 0) {
    return (
      <p className="border border-[var(--color-line)] bg-[var(--color-surface)]/50 px-3 py-6 text-sm text-[var(--color-ink-muted)]">
        No spaces yet. Create one above, then attach sources in Studio.
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-2">
      {spaces.map((space) => {
        const st = sourceState[space.id] ?? { status: "loading" as const };
        const attached = st.status === "ok" ? st.sources : [];
        const active = space.id === activeSpaceId;
        return (
          <li
            key={space.id}
            data-testid={`space-row-${space.id}`}
            className={`border bg-[var(--color-surface)]/60 px-3.5 py-3 ${
              active
                ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/30"
                : "border-[var(--color-line)]"
            }`}
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="font-medium">
                  {space.name}
                  {active && (
                    <span className="ml-2 text-xs font-normal text-[var(--color-accent)]">
                      active scope
                    </span>
                  )}
                </p>
                <p className="mt-0.5 font-mono text-[11px] text-[var(--color-ink-muted)]">
                  {space.id}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Pill>
                  {st.status === "ok"
                    ? // The list holds connected sources; uploaded files count on the Space.
                      `${Math.max(attached.length, space.source_count)} sources`
                    : st.status === "loading"
                      ? "—"
                      : `${space.source_count} sources`}
                </Pill>
                <Pill>{space.member_count} members</Pill>
                <button
                  type="button"
                  onClick={() => onSelect(space.id)}
                  disabled={active}
                  className="border border-[var(--color-line)] px-2.5 py-1 text-xs hover:border-[var(--color-accent)] disabled:opacity-40"
                >
                  {active ? "In scope" : "Ask in this Space"}
                </button>
                <button
                  type="button"
                  onClick={() => onShare(space)}
                  className="border border-[var(--color-line)] px-2.5 py-1 text-xs hover:border-[var(--color-accent)]"
                >
                  {shareFlash === space.id
                    ? "Copied"
                    : shareFlash === `fail:${space.id}`
                      ? "Copy failed"
                      : "Share Space"}
                </button>
                {space.id === MOCK_WAREHOUSE_OPS_ID && (
                  <button
                    type="button"
                    onClick={() => onMockStock(space.id)}
                    className="border border-[var(--color-line)] px-2.5 py-1 text-xs hover:border-[var(--color-accent)]"
                    title={MOCK_STOCK_ASK}
                  >
                    Mock stock ask
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => onOpenChat(space.id)}
                  className="border border-[var(--color-accent)] bg-[var(--color-accent)] px-2.5 py-1 text-xs text-[var(--color-on-accent)]"
                >
                  Open chat
                </button>
              </div>
            </div>
            {st.status === "error" && (
              <p className="mt-2 flex flex-wrap items-center gap-2 text-xs text-[var(--color-danger)]">
                <span>Sources unavailable</span>
                <button
                  type="button"
                  onClick={() => onRetry(space.id)}
                  className="border border-[var(--color-line)] px-2 py-0.5 text-[var(--color-ink)] hover:border-[var(--color-accent)]"
                >
                  Try again
                </button>
              </p>
            )}
            {attached.length > 0 && (
              <ul className="mt-2.5 divide-y divide-[var(--color-line)]/60 border-t border-[var(--color-line)]/60 pt-1.5">
                {attached.map((src) => (
                  <li key={src.id} className="flex flex-wrap justify-between gap-2 py-1 text-xs">
                    <span className="font-mono">{src.ref}</span>
                    <span className="text-[var(--color-ink-muted)]">
                      {src.kind} · {src.scope}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {active && !isLg && <SpaceOntologyCard spaceId={space.id} />}
          </li>
        );
      })}
    </ul>
  );
}

/**
 * Surface 4 of the ten. A Space is the answer to "what can this question see" —
 * until now it existed only as a dropdown in the top bar, which is where scope
 * goes to be forgotten. Selecting here sets the same active scope the composer
 * chip reports, so there is one notion of scope in the product, not two.
 */
export function SpacesPage() {
  const isLg = useIsLg();
  const {
    spaces,
    activeSpaceId,
    setActiveSpaceId,
    addSpace,
    refreshSpaces,
    spacesFromApi,
    databaseConfigured,
    spacesPersisted,
    spacesStorageHint,
    productMode,
    ask,
  } = useApp();
  const navigate = useNavigate();
  const [sourceState, setSourceState] = useState<Record<string, SourceState>>({});
  const requested = useRef<Set<string>>(new Set());
  const alive = useRef(true);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<CreateOutcome | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [shareFlash, setShareFlash] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  // Names are known at once; sources fill in per Space as each lookup settles.
  useEffect(() => {
    const fresh = spaces.map((s) => s.id).filter((id) => !requested.current.has(id));
    if (!fresh.length) return;
    fresh.forEach((id) => requested.current.add(id));
    void loadSpaceSources(fresh).then((next) => {
      if (alive.current) setSourceState((prev) => ({ ...prev, ...next }));
    });
  }, [spaces]);

  const retrySources = useCallback((id: string) => {
    setSourceState((prev) => ({ ...prev, [id]: { status: "loading" } }));
    void loadSpaceSources([id]).then((next) => {
      if (alive.current) setSourceState((prev) => ({ ...prev, ...next }));
    });
  }, []);

  const scopedSourceTotal = Object.values(sourceState).reduce(
    (n, st) => n + (st.status === "ok" ? st.sources.length : 0),
    0,
  );
  const anySourcesLoading = spaces.some(
    (sp) => (sourceState[sp.id]?.status ?? "loading") === "loading",
  );

  const companyScoped: LibrarySource[] = [];

  async function refreshList() {
    if (refreshing) return;
    setRefreshing(true);
    try {
      await refreshSpaces();
    } catch {
      // The existing list stays. A failed refresh must not blank the page.
    } finally {
      if (alive.current) setRefreshing(false);
    }
  }

  async function submit() {
    const trimmed = name.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setFailure(null);
    setCreated(null);
    try {
      const outcome = await createAndAdoptSpace(trimmed, { addSpace, setActiveSpaceId });
      setName("");
      setCreated(outcome);
    } catch (err) {
      setFailure(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Page>
      <PageHeader
        phase="Question scope"
        title="Spaces"
        blurb={
          productMode === "cream"
            ? "A Space is the data a question is allowed to see."
            : "A Space is a named set of sources, and a question asked here only sees those sources."
        }
        actions={
          <button
            type="button"
            onClick={() => navigate(ceoSafeHref(productMode, "/studio"))}
            className="h-9 border border-[var(--color-line)] px-3 text-sm hover:border-[var(--color-accent)]"
          >
            {productMode === "cream" ? "Open Library" : "Attach a source"}
          </button>
        }
      />

      {!spacesFromApi && (
        <DependencyNotice
          title="Showing example spaces"
          hint="The server did not return a space list, so these are the built-in examples."
        />
      )}
      {spacesPersisted === false && (
        <DependencyNotice
          tone="danger"
          title="Spaces are not saved. They disappear when the server restarts."
          hint={
            spacesStorageHint ??
            "Nothing you create here is kept after the server restarts."
          }
          data-testid="spaces-memory-banner"
        />
      )}
      {databaseConfigured === false && spacesPersisted !== false && (
        <DependencyNotice
          title="No saved database"
          hint="Spaces created here disappear when the server restarts. Turn on a saved database when you need spaces, members, and access to last."
        />
      )}

      <div className="mt-6 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <StatTile label="Spaces" value={spaces.length} />
        <StatTile
          label="Scoped sources"
          value={
            anySourcesLoading ? "—" : scopedSourceTotal
          }
        />
        {!spacesFromApi && (
          <StatTile label="Company-wide sources" value={companyScoped.length} />
        )}
        <StatTile
          label="Active scope"
          value={spaces.find((s) => s.id === activeSpaceId)?.name ?? "Company"}
        />
      </div>

      <Section title="Create a Space">
        <div className="flex max-w-xl flex-wrap gap-2">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void submit();
            }}
            placeholder={isLg ? "e.g. Q4 close, Supplier audit, Procurement" : "e.g. Q4 close, Supplier audit"}
            className="h-10 min-w-[16rem] flex-1 border border-[var(--color-line)] bg-[var(--color-surface)] px-3 text-sm"
          />
          <button
            type="button"
            disabled={!name.trim() || busy}
            onClick={() => void submit()}
            className="h-10 bg-[var(--color-accent)] px-4 text-sm font-medium text-[var(--color-on-accent)] disabled:opacity-50"
          >
            {busy ? "Creating…" : "Create Space"}
          </button>
        </div>
        {created && (
          <CreateNotice
            outcome={created}
            onStudio={() => navigate(ceoSafeHref(productMode, "/studio"))}
          />
        )}
        {failure && <p className="mt-2 text-sm text-[var(--color-danger)]">{failure}</p>}
      </Section>

      <Section
        title="Spaces"
        count={spaces.length}
        actions={
          <button
            type="button"
            data-testid="spaces-refresh"
            onClick={() => void refreshList()}
            disabled={refreshing}
            className="border border-[var(--color-line)] px-2.5 py-1 text-xs hover:border-[var(--color-accent)] disabled:opacity-50"
          >
            {refreshing ? "Refreshing…" : "Refresh list"}
          </button>
        }
      >
        <SpaceRows
          spaces={spaces}
          activeSpaceId={activeSpaceId}
          sourceState={sourceState}
          isLg={isLg}
          shareFlash={shareFlash}
          onRetry={retrySources}
          onSelect={setActiveSpaceId}
          onOpenChat={(id) => {
            setActiveSpaceId(id);
            navigate("/");
          }}
          onShare={(space) => {
            void copyText(shareSpacePayload(space)).then((ok) => {
              setShareFlash(ok ? space.id : `fail:${space.id}`);
              window.setTimeout(() => setShareFlash(null), 1600);
            });
          }}
          onMockStock={(id) => {
            setActiveSpaceId(id);
            navigate("/");
            void ask(MOCK_STOCK_ASK);
          }}
        />
      </Section>

      {!spacesFromApi && !activeSpaceId && (
      <Section
        title="Company scope"
        count={companyScoped.length}
        description="Visible to anyone when no space is selected."
      >
        <ul className="divide-y divide-[var(--color-line)] border border-[var(--color-line)] bg-[var(--color-surface)]/60 text-sm">
          {companyScoped.map((src) => (
            <li key={src.id} className="flex flex-wrap justify-between gap-2 px-3 py-2">
              <span className="font-mono text-xs">{src.ref}</span>
              <span className="text-xs text-[var(--color-ink-muted)]">{src.kind}</span>
            </li>
          ))}
          {!companyScoped.length && (
            <li className="px-3 py-4 text-sm text-[var(--color-ink-muted)]">
              No company-wide sources.
            </li>
          )}
        </ul>
      </Section>
      )}
    </Page>
  );
}
