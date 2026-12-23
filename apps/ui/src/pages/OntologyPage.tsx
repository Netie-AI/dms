import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  DependencyNotice,
  Page,
  PageHeader,
  Pill,
  Section,
  StatTile,
} from "@/components/PageShell";
import { TagConfirm } from "@/components/TagConfirm";
import { OntologyReview } from "@/components/onto/OntologyReview";
import { useApp } from "@/context/AppContext";
import { fetchOntology } from "@/lib/api";
import { neighbourhood } from "@/lib/spaceOntology";
import {
  ONTOLOGY_PAGE,
  ontologyCountsMeasured,
  ontologyHeldView,
  ontologyHonestCard,
  ontologyWindow,
} from "@/lib/ontologyRead";
import { useIsLg } from "@/lib/viewport";
import { useAsync } from "@/lib/useAsync";
import { useFeature } from "@/lib/features";
import type {
  OntologyBundle,
  OntologyGraphEdge,
  OntologyGraphNode,
  OntologyMetric,
  OntologyObject,
} from "@/lib/types";

type Tab = "objects" | "map" | "metrics" | "actions" | "functions";

export const ONTOLOGY_FIRST_STEP =
  "Ingest a source in Studio, then a steward confirms the draft so objects and measures appear here.";

function StudioLink() {
  return (
    <Link to="/studio" className="text-[var(--color-accent)] hover:underline">
      Studio
    </Link>
  );
}

export function OntologyFirstStep() {
  return (
    <p data-testid="ontology-first-step" className="mt-3 text-sm text-[var(--color-ink-muted)]">
      Ingest a source in <StudioLink />, then a steward confirms the draft so objects and measures
      appear here.
    </p>
  );
}

const TABS: { id: Tab; label: string }[] = [
  { id: "objects", label: "Objects" },
  { id: "map", label: "Map" },
  { id: "metrics", label: "Metrics" },
  { id: "actions", label: "Actions" },
  { id: "functions", label: "Functions" },
];

/* ── Map ───────────────────────────────────────────────────────────────────
 * A ring layout, not a force simulation: the ontology is a dozen objects and a
 * deterministic picture is one a steward can point at twice and get the same
 * shape. Node size carries property count; the ring keeps every edge visible.
 */
function WindowNote({ label, onMore }: { label: string | null; onMore: () => void }) {
  if (!label) return null;
  return (
    <p data-testid="ontology-window" className="mt-2 text-sm text-[var(--color-ink-muted)]">
      {label}{" "}
      <button
        type="button"
        data-testid="ontology-load-more"
        onClick={onMore}
        className="border border-[var(--color-line)] px-2 py-0.5 text-xs hover:border-[var(--color-accent)]"
      >
        Load more
      </button>
    </p>
  );
}

function OntologyMap({
  nodes,
  edges,
  selected,
  onSelect,
}: {
  nodes: OntologyGraphNode[];
  edges: OntologyGraphEdge[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}) {
  const W = 860;
  const H = 460;
  const positions = useMemo(() => {
    const cx = W / 2;
    const cy = H / 2;
    const r = Math.min(W, H) * 0.36;
    const map = new Map<string, { x: number; y: number }>();
    nodes.forEach((n, i) => {
      const angle = (i / Math.max(1, nodes.length)) * Math.PI * 2 - Math.PI / 2;
      map.set(n.id, { x: cx + r * Math.cos(angle), y: cy + r * Math.sin(angle) });
    });
    return map;
  }, [nodes]);

  if (!nodes.length) return null;

  return (
    <div className="overflow-x-auto border border-[var(--color-line)] bg-[var(--color-surface)]/60">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full min-w-[42rem]"
        role="img"
        aria-label="Object types and the links between them"
      >
        {edges.map((e) => {
          const a = positions.get(e.source);
          const b = positions.get(e.target);
          if (!a || !b) return null;
          const active = selected === e.source || selected === e.target;
          const mx = (a.x + b.x) / 2;
          const my = (a.y + b.y) / 2;
          return (
            <g key={e.id}>
              <line
                x1={a.x}
                y1={a.y}
                x2={b.x}
                y2={b.y}
                stroke={active ? "var(--color-accent)" : "var(--color-line)"}
                strokeWidth={active ? 2 : 1}
              />
              {active && (
                <text
                  x={mx}
                  y={my - 4}
                  textAnchor="middle"
                  className="fill-[var(--color-ink-muted)] text-[10px]"
                >
                  {e.source_property} → {e.target_property} · {e.cardinality}
                </text>
              )}
            </g>
          );
        })}
        {nodes.map((n) => {
          const p = positions.get(n.id);
          if (!p) return null;
          const active = selected === n.id;
          const w = Math.min(180, 74 + n.label.length * 7);
          return (
            <g
              key={n.id}
              transform={`translate(${p.x - w / 2}, ${p.y - 21})`}
              onClick={() => onSelect(active ? null : n.id)}
              className="cursor-pointer"
            >
              <rect
                width={w}
                height={42}
                fill={active ? "var(--color-accent-soft)" : "var(--color-panel)"}
                stroke={active ? "var(--color-accent)" : "var(--color-line)"}
                strokeWidth={active ? 2 : 1}
              />
              <text
                x={w / 2}
                y={18}
                textAnchor="middle"
                className="fill-[var(--color-ink)] text-[12px] font-semibold"
              >
                {n.label}
              </text>
              <text
                x={w / 2}
                y={32}
                textAnchor="middle"
                className="fill-[var(--color-ink-muted)] text-[10px]"
              >
                {n.property_count} props · {n.metric_count} metrics
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

/* ── Neighbourhood (phone) ─────────────────────────────────────────────────
 * Below lg the ring is a scrolling canvas of unreadable, untappable boxes. This
 * is the same graph as a list: pick an object, see its direct links, tap one to
 * move there. No canvas, no zoom.
 */
const TAP = "min-h-11 w-full text-left";

function OntologyNeighbourhood({
  nodes,
  edges,
}: {
  nodes: OntologyGraphNode[];
  edges: OntologyGraphEdge[];
}) {
  const [centre, setCentre] = useState<string | null>(null);
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const current = centre ? byId.get(centre) : undefined;

  if (!current) {
    return (
      <ul className="border border-[var(--color-line)] bg-[var(--color-surface)]/60">
        {nodes.map((n) => (
          <li key={n.id} className="border-t border-[var(--color-line)] first:border-t-0">
            <button
              type="button"
              onClick={() => setCentre(n.id)}
              className={`${TAP} flex items-center justify-between gap-3 px-3.5 py-2`}
            >
              <span className="min-w-0 break-all font-medium">{n.label}</span>
              <span className="shrink-0 text-xs text-[var(--color-ink-muted)]">
                {neighbourhood(n.id, edges).length} links
              </span>
            </button>
          </li>
        ))}
      </ul>
    );
  }

  const near = neighbourhood(current.id, edges);
  return (
    <div className="border border-[var(--color-line)] bg-[var(--color-surface)]/60">
      <button
        type="button"
        onClick={() => setCentre(null)}
        className={`${TAP} border-b border-[var(--color-line)] px-3.5 py-2 text-sm text-[var(--color-accent)]`}
      >
        ← All object types
      </button>
      <div className="px-3.5 py-3">
        <h3 className="break-all font-[family-name:var(--font-display)] text-xl font-semibold">
          {current.label}
        </h3>
        <p className="mt-1 text-sm text-[var(--color-ink-muted)]">
          {current.property_count} props · pk {current.primary_key}
        </p>
      </div>
      <p className="px-3.5 pb-1 text-xs font-semibold uppercase tracking-wide text-[var(--color-ink-muted)]">
        Links ({near.length})
      </p>
      <ul>
        {near.map((n) => (
          <li key={n.edgeId} className="border-t border-[var(--color-line)]">
            <button
              type="button"
              onClick={() => setCentre(n.other)}
              className={`${TAP} px-3.5 py-2`}
            >
              <span className="block break-all font-medium">{byId.get(n.other)?.label ?? n.other}</span>
              <span className="block break-all font-mono text-xs text-[var(--color-ink-muted)]">
                {n.via} · {n.cardinality}
              </span>
            </button>
          </li>
        ))}
        {!near.length && (
          <li className="border-t border-[var(--color-line)] px-3.5 py-3 text-sm text-[var(--color-ink-muted)]">
            This object type has no links.
          </li>
        )}
      </ul>
    </div>
  );
}

/* ── Objects ─────────────────────────────────────────────────────────────── */

function ObjectCard({
  object,
  open,
  onToggle,
  onMetric,
  tagSpaceId = null,
}: {
  object: OntologyObject;
  open: boolean;
  onToggle: () => void;
  onMetric: (id: string) => void;
  /** 124c: set when a steward may mark a column as not personal (DMS_ONTO_REVIEW_UI). */
  tagSpaceId?: string | null;
}) {
  // One column per confirm: opening another closes the first.
  const [tagging, setTagging] = useState<string | null>(null);
  const relation = object.relation ?? null;
  const canTag = Boolean(tagSpaceId && relation);
  return (
    <li className="border border-[var(--color-line)] bg-[var(--color-surface)]/60">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full items-start justify-between gap-3 px-3.5 py-3 text-left max-lg:min-h-11 hover:bg-[var(--color-paper-2)]/40"
      >
        <div className="min-w-0">
          <p className="font-medium text-[var(--color-ink)]">
            {object.id}
            <span className="ml-2 font-mono text-[11px] text-[var(--color-ink-muted)]">
              pk {object.primary_key}
            </span>
          </p>
          <p className="mt-1 line-clamp-2 text-sm text-[var(--color-ink-muted)]">
            {object.description}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
          <Pill>{object.property_count} props</Pill>
          {object.sensitive_count > 0 && (
            <Pill tone="warn" title="Withheld from the agent — property-level flag">
              {object.sensitive_count} withheld
            </Pill>
          )}
          {object.metric_ids.length ? (
            <Pill tone="accent">{object.metric_ids.length} metrics</Pill>
          ) : (
            <Pill tone="danger" title="No governed metric reads this object type">
              no metric
            </Pill>
          )}
        </div>
      </button>
      {open && (
        <div className="border-t border-[var(--color-line)] px-3.5 py-3">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="text-[10px] uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
                <th className="pb-1.5 pr-3 font-semibold">Property</th>
                <th className="pb-1.5 pr-3 font-semibold">Type</th>
                <th className="pb-1.5 font-semibold">Agent access</th>
                {canTag && <th className="pb-1.5 pl-3 font-semibold">Listing</th>}
              </tr>
            </thead>
            <tbody>
              {object.properties.map((p) => (
                <tr key={p.name} className="border-t border-[var(--color-line)]/60">
                  <td className="py-1.5 pr-3 font-mono text-xs">
                    {p.name}
                    {p.name === object.primary_key && (
                      <span className="ml-1.5 text-[10px] text-[var(--color-accent)]">pk</span>
                    )}
                  </td>
                  <td className="py-1.5 pr-3 text-xs text-[var(--color-ink-muted)]">{p.type}</td>
                  <td className="py-1.5 text-xs">
                    {p.agent_visible ? (
                      <span className="text-[var(--color-ink-muted)]">visible</span>
                    ) : (
                      <span className="text-[var(--color-warn)]">withheld</span>
                    )}
                  </td>
                  {canTag && (
                    <td className="py-1.5 pl-3 text-xs">
                      {p.agent_visible && (
                        <button
                          type="button"
                          data-testid={`tag-open-${p.column ?? p.name}`}
                          onClick={() => setTagging(p.column ?? p.name)}
                          className="text-[var(--color-accent)] underline-offset-2 hover:underline max-lg:min-h-11"
                        >
                          Not personal?
                        </button>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {canTag && tagging && tagSpaceId && relation && (
            <TagConfirm
              key={tagging}
              spaceId={tagSpaceId}
              table={relation}
              column={tagging}
              onClose={() => setTagging(null)}
            />
          )}
          {object.metric_ids.length > 0 && (
            <div className="mt-3">
              <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
                Governed ways to ask
              </p>
              <ul className="mt-1.5 flex flex-wrap gap-1.5">
                {object.metric_ids.map((m) => (
                  <li key={m}>
                    <button
                      type="button"
                      onClick={() => onMetric(m)}
                      className="border border-[var(--color-line)] px-2 py-0.5 font-mono text-[11px] max-lg:min-h-11 hover:border-[var(--color-accent)] hover:text-[var(--color-accent)]"
                    >
                      {m}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

/* ── Metrics ─────────────────────────────────────────────────────────────── */

function MetricRow({ metric }: { metric: OntologyMetric }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="border border-[var(--color-line)] bg-[var(--color-surface)]/60">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full items-center justify-between gap-3 px-3.5 py-2.5 text-left max-lg:min-h-11 hover:bg-[var(--color-paper-2)]/40"
      >
        <span className="font-mono text-sm">{metric.id}</span>
        <span className="flex flex-wrap items-center gap-1.5">
          <Pill>{metric.kind}</Pill>
          {metric.object_types.map((o) => (
            <Pill key={o} tone="accent">
              {o}
            </Pill>
          ))}
          {metric.params.length > 0 && <Pill>{metric.params.length} params</Pill>}
        </span>
      </button>
      {open && (
        <div className="border-t border-[var(--color-line)] px-3.5 py-3">
          <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
            Recognised phrasings
          </p>
          <p className="mt-1 text-xs text-[var(--color-ink-muted)]">
            {metric.synonyms.length ? metric.synonyms.join(" · ") : "— none registered —"}
          </p>
          <p className="mt-3 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
            Compiled SQL
          </p>
          <pre className="mt-1 overflow-x-auto border border-[var(--color-line)] bg-[var(--color-paper)] p-2.5 text-[11px] leading-relaxed">
            {metric.sql}
          </pre>
        </div>
      )}
    </li>
  );
}

/* ── Page ────────────────────────────────────────────────────────────────── */

export function OntologyPage() {
  const { activeSpaceId } = useApp();
  const tagging = useFeature("onto_review_ui");
  const { data, error, loading, reload } = useAsync<OntologyBundle>(
    (signal) => fetchOntology(activeSpaceId, signal),
    [activeSpaceId],
  );
  const held = useRef<OntologyBundle | null>(null);
  const heldSpace = useRef(activeSpaceId);
  if (heldSpace.current !== activeSpaceId) {
    heldSpace.current = activeSpaceId;
    held.current = null;
  }
  const view = ontologyHeldView(data, held.current, loading);
  if (data?.summary.ok) held.current = data;
  const [tab, setTab] = useState<Tab>("objects");
  const [query, setQuery] = useState("");
  const [shown, setShown] = useState(ONTOLOGY_PAGE);
  useEffect(() => {
    setShown(ONTOLOGY_PAGE);
  }, [activeSpaceId, tab, query]);
  const showMore = () => setShown((n) => n + ONTOLOGY_PAGE);
  const [openObject, setOpenObject] = useState<string | null>(null);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const isLg = useIsLg();

  const counts = ontologyCountsMeasured(view?.summary) ? view?.summary.counts : undefined;
  const honest = ontologyHonestCard(data?.summary);
  const unread = data?.summary.reason === "store_unreadable" || Boolean(error);
  const listsOk = view?.summary.ok === true;

  const q = query.trim().toLowerCase();
  const objects = (view?.objects ?? []).filter(
    (o) =>
      !q ||
      o.id.includes(q) ||
      o.description.toLowerCase().includes(q) ||
      o.properties.some((p) => p.name.includes(q)),
  );
  const metrics = (view?.metrics ?? []).filter(
    (m) =>
      !q ||
      m.id.includes(q) ||
      m.object_types.some((o) => o.includes(q)) ||
      m.synonyms.some((s) => s.toLowerCase().includes(q)),
  );
  const actions = view?.actions ?? [];
  const tools = actions.filter((a) => a.kind === "tool");
  const events = actions.filter((a) => a.kind !== "tool");

  return (
    <Page>
      {/* Shared components set 10-11px labels; below lg lift them to the 12px floor. */}
      <div className="max-lg:[&_[class*='text-[10px]']]:!text-xs max-lg:[&_[class*='text-[11px]']]:!text-xs">
      <PageHeader
        phase="Shared vocabulary"
        title="Ontology"
        blurb="The names, links, and measures every answer is allowed to use. An empty or unreadable store stays empty."
        actions={
          <button
            type="button"
            onClick={reload}
            className="h-9 border border-[var(--color-line)] px-3 text-sm hover:border-[var(--color-accent)] max-lg:h-11"
          >
            Refresh
          </button>
        }
      />

      <OntologyReview spaceId={activeSpaceId} onChanged={reload} />

      {loading && !view ? (
        <p
          data-testid="ontology-loading"
          className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/50 px-3 py-6 text-sm text-[var(--color-ink-muted)]"
        >
          Loading…
        </p>
      ) : error && !view ? (
        <div className="mt-6 border border-[var(--color-danger)]/40 bg-[var(--color-surface)] px-3 py-4">
          <p className="text-sm text-[var(--color-danger)]">{error}</p>
          <button
            type="button"
            data-testid="ontology-retry"
            onClick={reload}
            className="mt-2 border border-[var(--color-line)] px-2.5 py-1 text-xs hover:border-[var(--color-accent)]"
          >
            Try again
          </button>
        </div>
      ) : (
      <>
      {loading && view ? (
        <p data-testid="ontology-loading" className="mt-6 text-sm text-[var(--color-ink-muted)]">
          Loading…
        </p>
      ) : null}
      {counts ? (
      <div
        data-testid="ontology-counts"
        className="mt-6 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6"
      >
        <StatTile label="Object types" value={counts.object_types} />
        <StatTile label="Links" value={counts.link_types} />
        <StatTile
          label="Governed actions"
          value={counts.action_tools}
          hint="invocable writes"
        />
        <StatTile label="Ledger events" value={counts.action_events} />
        <StatTile label="Functions" value={counts.functions} />
        <StatTile
          label="Withheld props"
          value={counts.sensitive_properties}
          tone={counts.sensitive_properties ? "warn" : "neutral"}
          hint="never sent to a model"
        />
      </div>
      ) : null}

      {honest && (
        <DependencyNotice
          data-testid="ontology-honest-card"
          data-reason={honest.reason}
          tone="danger"
          title={honest.title}
          hint={honest.hint}
        />
      )}
      {honest?.reason === "empty_store" ? <OntologyFirstStep /> : null}
      {honest?.reason === "space_required" ? (
        <p data-testid="ontology-first-step" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          Open{" "}
          <Link to="/spaces" className="text-[var(--color-accent)] hover:underline">
            Spaces
          </Link>{" "}
          to pick one. Ontology is not read from a default Space.
        </p>
      ) : null}
      {unread && (
        <button
          type="button"
          data-testid="ontology-retry"
          onClick={reload}
          className="mt-3 border border-[var(--color-line)] px-2.5 py-1 text-xs hover:border-[var(--color-accent)]"
        >
          Try again
        </button>
      )}

      {listsOk && (
      <>
      {view?.summary.objects_without_metrics?.length ? (
        <DependencyNotice
          title={`${view.summary.objects_without_metrics.length} object type(s) have no governed metric`}
          hint={`${view.summary.objects_without_metrics.join(", ")} — questions about these fall through L1 to generation or abstain. Add a metric in the pack's semantic layer to make them answerable under a governed badge.`}
        />
      ) : null}

      <div className="mt-7 flex flex-col border-b border-[var(--color-line)] lg:flex-row lg:flex-wrap lg:items-center lg:gap-2">
        <div
          role="tablist"
          className="flex flex-nowrap overflow-x-auto lg:contents"
        >
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            onClick={() => setTab(t.id)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium max-lg:min-h-11 max-lg:shrink-0 max-lg:whitespace-nowrap ${
              tab === t.id
                ? "border-[var(--color-accent)] text-[var(--color-ink)]"
                : "border-transparent text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
            }`}
          >
            {t.label}
          </button>
        ))}
        </div>
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter objects, properties, metrics…"
          className="mb-1.5 h-8 w-full max-w-xs border max-lg:my-2 max-lg:h-11 max-lg:max-w-none max-lg:text-base lg:ml-auto border-[var(--color-line)] bg-[var(--color-surface)]/60 px-2.5 text-sm"
        />
      </div>

        {tab === "objects" && (
          <Section title="Object types" count={objects.length}>
            <ul className="flex flex-col gap-2">
              {ontologyWindow(objects, shown).rows.map((o) => (
                <ObjectCard
                  key={o.id}
                  object={o}
                  open={openObject === o.id}
                  onToggle={() => setOpenObject(openObject === o.id ? null : o.id)}
                  tagSpaceId={tagging ? activeSpaceId : null}
                  onMetric={(id) => {
                    setQuery(id);
                    setTab("metrics");
                  }}
                />
              ))}
              {!objects.length && (
                <li
                  data-testid="ontology-empty-objects"
                  className="border border-[var(--color-line)] px-3 py-6 text-sm text-[var(--color-ink-muted)]"
                >
                  {q ? (
                    `No object type matches “${query}”.`
                  ) : (
                    <>
                      No object types yet. Ingest a source in <StudioLink />, then a steward confirms
                      the draft so they appear here.
                    </>
                  )}
                </li>
              )}
            </ul>
            <WindowNote label={ontologyWindow(objects, shown).label} onMore={showMore} />
          </Section>
        )}

        {tab === "map" && (
          <Section
            title="Object map"
            description={
              isLg
                ? "Click an object to reveal the join keys and cardinality on its links."
                : "Tap an object to see what it links to, then tap a link to move there."
            }
          >
            {isLg ? (
              <OntologyMap
                nodes={view?.graph.nodes ?? []}
                edges={view?.graph.edges ?? []}
                selected={selectedNode}
                onSelect={setSelectedNode}
              />
            ) : (
              <OntologyNeighbourhood
                nodes={view?.graph.nodes ?? []}
                edges={view?.graph.edges ?? []}
              />
            )}
            <ul className="mt-3 max-lg:hidden divide-y divide-[var(--color-line)] border border-[var(--color-line)] bg-[var(--color-surface)]/60 text-sm">
              {ontologyWindow(view?.links ?? [], shown).rows.map((l) => (
                <li key={l.id} className="flex flex-wrap justify-between gap-2 px-3 py-2">
                  <span className="font-mono text-xs">
                    {l.from_object}.{l.from_property} → {l.to_object}.{l.to_property}
                  </span>
                  <Pill>{l.cardinality}</Pill>
                </li>
              ))}
            </ul>
            <WindowNote label={ontologyWindow(view?.links ?? [], shown).label} onMore={showMore} />
          </Section>
        )}

        {tab === "metrics" && (
          <Section
            title="Governed metrics"
            count={metrics.length}
            description="What the answer engine compiles deterministically at L1. If a question does not reach one of these, it is generated and checked, or it abstains."
          >
            <ul className="flex flex-col gap-1.5">
              {ontologyWindow(metrics, shown).rows.map((m) => (
                <MetricRow key={m.id} metric={m} />
              ))}
              {!metrics.length && (
                <li
                  data-testid="ontology-empty-metrics"
                  className="border border-[var(--color-line)] px-3 py-6 text-sm text-[var(--color-ink-muted)]"
                >
                  {q ? (
                    `No metric matches “${query}”.`
                  ) : (
                    <>
                      No governed metrics yet. Ingest a source in <StudioLink />, then a steward
                      confirms the draft so they appear here.
                    </>
                  )}
                </li>
              )}
            </ul>
            <WindowNote label={ontologyWindow(metrics, shown).label} onMore={showMore} />
          </Section>
        )}

        {tab === "actions" && (
          <>
            <Section
              title="Governed actions"
              count={tools.length}
              description="The only write paths that exist. Each one names the role it needs and whether a human has to confirm before it runs."
            >
              <ul className="flex flex-col gap-1.5">
                {ontologyWindow(tools, shown).rows.map((a) => (
                  <li
                    key={a.id}
                    className="border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-3.5 py-2.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono text-sm">{a.id}</span>
                      <span className="flex flex-wrap gap-1.5">
                        {a.required_role && <Pill tone="accent">{a.required_role}+</Pill>}
                        {a.requires_confirm && <Pill tone="warn">confirm required</Pill>}
                        {a.object_type && <Pill>{a.object_type}</Pill>}
                      </span>
                    </div>
                    <p className="mt-1 text-sm text-[var(--color-ink-muted)]">{a.description}</p>
                    <p className="mt-1 font-mono text-[11px] text-[var(--color-ink-muted)]">
                      ledger: {a.ledger_event_type}
                      {a.params.length ? ` · params: ${a.params.join(", ")}` : ""}
                    </p>
                  </li>
                ))}
                {!tools.length && (
                  <li className="border border-[var(--color-line)] px-3 py-6 text-sm text-[var(--color-ink-muted)]">
                    No invocable action registered. A steward confirms write paths after a source is
                    ingested in <StudioLink />.
                  </li>
                )}
              </ul>
              <WindowNote label={ontologyWindow(tools, shown).label} onMore={showMore} />
            </Section>
            <Section
              title="Registered ledger events"
              count={events.length}
              description="Event types the ledger already writes, named here so the audit namespace is one describable list rather than string literals scattered through the pack."
            >
              <ul className="divide-y divide-[var(--color-line)] border border-[var(--color-line)] bg-[var(--color-surface)]/60 text-sm">
                {ontologyWindow(events, shown).rows.map((a) => (
                  <li key={a.id} className="flex flex-wrap justify-between gap-2 px-3 py-2">
                    <span className="font-mono text-xs">{a.id}</span>
                    <span className="max-w-md text-right text-xs text-[var(--color-ink-muted)]">
                      {a.description}
                    </span>
                  </li>
                ))}
              </ul>
              <WindowNote label={ontologyWindow(events, shown).label} onMore={showMore} />
            </Section>
          </>
        )}

        {tab === "functions" && (
          <Section
            title="Functions"
            count={view?.functions.length}
            description="Business logic an agent or pipeline may call. Registered so capability is discoverable without reading the pack source."
          >
            <ul className="divide-y divide-[var(--color-line)] border border-[var(--color-line)] bg-[var(--color-surface)]/60">
              {ontologyWindow(view?.functions ?? [], shown).rows.map((f) => (
                <li key={f.id} className="px-3.5 py-2.5">
                  <p className="font-mono text-sm">{f.id}</p>
                  <p className="mt-0.5 text-sm text-[var(--color-ink-muted)]">{f.description}</p>
                  <p className="mt-0.5 font-mono text-[11px] text-[var(--color-ink-muted)]">
                    {f.module}:{f.callable}
                  </p>
                </li>
              ))}
            </ul>
            <WindowNote label={ontologyWindow(view?.functions ?? [], shown).label} onMore={showMore} />
          </Section>
        )}
      </>
      )}
      </>
      )}
      </div>
    </Page>
  );
}
