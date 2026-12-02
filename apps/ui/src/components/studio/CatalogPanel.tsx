import { useCallback, useEffect, useState } from "react";
import { FEATURE_ESTATE_CATALOG, useFeature } from "@/lib/features";

/** ESTATE-CATALOG-01 (dms#632). Renders nothing unless GET /v1/catalog answers 200,
 *  which needs DMS_ESTATE_CATALOG=1 and the steward grant. */

type CatalogObject = { name: string; granted: boolean };

export type CatalogSource = {
  source_id: string;
  kind: string;
  db: string;
  connector_id: string;
  object_count: number;
  granted_count: number;
  objects: CatalogObject[];
  connected_at: string | null;
  last_activity_at: string | null;
  owner: string | null;
};

type CatalogPage = {
  sources: CatalogSource[];
  total: number;
  object_total: number;
  next_offset: number | null;
};

type ClusterTable = { source_id: string; table: string };

export type ClusterProposal = {
  proposal_id: string;
  name: string;
  status: "proposed" | "confirming" | "confirmed" | "rejected";
  tables: ClusterTable[];
  evidence: { kind: string; detail: string; stated_by: string }[];
  dropped: { source_id: string; table: string; reason: string }[];
  space_id: string | null;
};

const PAGE = 100;

/** Short date for a catalog row, or a dash when the store has none. */
export function shortDate(value: string | null): string {
  if (!value) return "-";
  return value.slice(0, 10);
}

/** Source label for a cluster table: kind and database, never a credential. */
export function sourceLabel(sources: CatalogSource[], sourceId: string): string {
  const s = sources.find((row) => row.source_id === sourceId);
  return s ? `${s.kind} ${s.db}` : sourceId.slice(0, 8);
}

/** A catalog page, or null for any body that is not one (the panel then renders nothing). */
export function asCatalogPage(body: unknown): CatalogPage | null {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const page = body as Partial<CatalogPage>;
  if (!Array.isArray(page.sources) || typeof page.total !== "number") return null;
  return {
    sources: page.sources.filter(
      (s): s is CatalogSource =>
        !!s && typeof s === "object" && typeof (s as CatalogSource).source_id === "string",
    ),
    total: page.total,
    object_total: typeof page.object_total === "number" ? page.object_total : 0,
    next_offset: typeof page.next_offset === "number" ? page.next_offset : null,
  };
}

async function detail(res: Response): Promise<string> {
  const body = (await res.json().catch(() => null)) as { detail?: unknown; reason?: unknown } | null;
  const code = body?.detail ?? body?.reason;
  return typeof code === "string" ? code : `HTTP ${res.status}`;
}

export function CatalogPanel() {
  const [page, setPage] = useState<CatalogPage | null>(null);
  const [sources, setSources] = useState<CatalogSource[]>([]);
  const [query, setQuery] = useState("");
  const [proposals, setProposals] = useState<ClusterProposal[]>([]);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const catalogOn = useFeature(FEATURE_ESTATE_CATALOG);

  const load = useCallback(async (q: string, offset: number) => {
    const params = new URLSearchParams({ offset: String(offset), limit: String(PAGE) });
    if (q.trim()) params.set("q", q.trim());
    const res = await fetch(`/api/v1/catalog?${params.toString()}`).catch(() => null);
    if (!res || !res.ok) return null;
    return asCatalogPage(await res.json().catch(() => null));
  }, []);

  const loadClusters = useCallback(async () => {
    const res = await fetch("/api/v1/catalog/clusters").catch(() => null);
    if (res && res.ok) {
      const body = (await res.json().catch(() => null)) as { proposals?: unknown } | null;
      if (body && Array.isArray(body.proposals)) setProposals(body.proposals as ClusterProposal[]);
    }
  }, []);

  useEffect(() => {
    if (!catalogOn) return;
    let cancelled = false;
    void load("", 0).then((body) => {
      if (cancelled || !body) return;
      setPage(body);
      setSources(body.sources);
      void loadClusters();
    });
    return () => {
      cancelled = true;
    };
  }, [catalogOn, load, loadClusters]);

  if (!page) return null;

  const search = async (q: string) => {
    const body = await load(q, 0);
    if (body) {
      setPage(body);
      setSources(body.sources);
    }
  };

  const more = async () => {
    if (page.next_offset == null) return;
    const body = await load(query, page.next_offset);
    if (body) {
      setPage(body);
      setSources((rows) => [...rows, ...body.sources]);
    }
  };

  const propose = async () => {
    setBusy(true);
    setNote(null);
    const res = await fetch("/api/v1/catalog/clusters/propose", { method: "POST" });
    if (res.ok) {
      const body = (await res.json()) as { ok: boolean; reason: string | null };
      if (!body.ok) setNote(`No cluster proposed: ${body.reason ?? "unknown"}.`);
    } else {
      setNote(`Propose failed: ${await detail(res)}.`);
    }
    await loadClusters();
    setBusy(false);
  };

  const decide = async (id: string, verb: "confirm" | "reject") => {
    setBusy(true);
    setNote(null);
    const res = await fetch(`/api/v1/catalog/clusters/${encodeURIComponent(id)}/${verb}`, {
      method: "POST",
    });
    if (!res.ok) setNote(`${verb === "confirm" ? "Confirm" : "Reject"} failed: ${await detail(res)}.`);
    else if (verb === "confirm") setNote("Space created with exactly these tables granted.");
    await loadClusters();
    setBusy(false);
  };

  return (
    <section
      data-testid="estate-catalog"
      className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-4 py-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
          Estate catalog: {page.total} sources, {page.object_total} objects
        </p>
        <button
          type="button"
          disabled={busy}
          onClick={() => void propose()}
          className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-1.5 text-xs font-medium text-[var(--color-ink)] hover:border-[var(--color-accent)] disabled:opacity-50"
        >
          Propose clusters
        </button>
      </div>
      {note ? (
        <p role="status" className="mt-2 text-xs text-[var(--color-ink-muted)]">
          {note}
        </p>
      ) : null}

      {proposals.length > 0 ? (
        <ul className="mt-3 grid gap-2 sm:grid-cols-2" aria-label="Cluster proposals">
          {proposals.map((p) => (
            <li
              key={p.proposal_id}
              data-testid="cluster-card"
              className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[var(--color-ink)]">{p.name}</span>
                <span className="text-[var(--color-ink-muted)]">{p.status}</span>
              </div>
              <ul className="mt-1 text-[var(--color-ink)]">
                {p.tables.map((t) => (
                  <li key={`${t.source_id}/${t.table}`}>
                    {t.table} <span className="text-[var(--color-ink-muted)]">({sourceLabel(sources, t.source_id)})</span>
                  </li>
                ))}
              </ul>
              {p.evidence.length > 0 ? (
                <ul className="mt-1 text-[var(--color-ink-muted)]">
                  {p.evidence.map((e, i) => (
                    <li key={i}>
                      {e.kind}: {e.detail} (model)
                    </li>
                  ))}
                </ul>
              ) : null}
              {p.dropped.length > 0 ? (
                <p className="mt-1 text-[var(--color-ink-muted)]">
                  Dropped, not granted at the source: {p.dropped.map((d) => d.table).join(", ")}
                </p>
              ) : null}
              {p.status === "proposed" ? (
                <div className="mt-2 flex gap-2">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void decide(p.proposal_id, "confirm")}
                    className="bg-[var(--color-accent)] px-2 py-1 font-semibold text-white disabled:opacity-50"
                  >
                    Confirm as Space
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void decide(p.proposal_id, "reject")}
                    className="border border-[var(--color-line)] px-2 py-1 text-[var(--color-ink)] disabled:opacity-50"
                  >
                    Reject
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}

      <label className="mt-3 block text-xs text-[var(--color-ink-muted)]">
        Search sources and tables
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void search(query);
          }}
          className="mt-1 block w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-2 py-1.5 text-sm text-[var(--color-ink)]"
        />
      </label>
      <ul className="mt-2 divide-y divide-[var(--color-line)]" aria-label="Catalog sources">
        {sources.map((s) => (
          <li key={s.source_id} data-testid="catalog-source" className="py-1.5 text-xs">
            <span className="font-medium text-[var(--color-ink)]">
              {s.kind} {s.db}
            </span>{" "}
            <span className="text-[var(--color-ink-muted)]">
              {s.object_count} objects, {s.granted_count} granted, owner {s.owner ?? "-"}, connected{" "}
              {shortDate(s.connected_at)}, last activity {shortDate(s.last_activity_at)}
            </span>
          </li>
        ))}
      </ul>
      {page.next_offset != null ? (
        <button
          type="button"
          onClick={() => void more()}
          className="mt-2 text-xs font-medium text-[var(--color-accent)]"
        >
          Load more ({sources.length} of {page.total})
        </button>
      ) : null}
    </section>
  );
}
