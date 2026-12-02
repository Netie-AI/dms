import { useEffect, useState } from "react";
import {
  confirmCustomerItem,
  editCustomerItem,
  listCustomerOntology,
  type CustomerItem,
  type CustomerOntology,
} from "@/lib/api";

/**
 * Proposed objects, links, and measures. Mounted only when the feature flag
 * is on, so a flag-off Ontology page does not render this.
 */
export function OntologyConfirm({ spaceId }: { spaceId: string }) {
  const [body, setBody] = useState<CustomerOntology | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!spaceId) {
      setBody(null);
      return;
    }
    let cancel = false;
    listCustomerOntology(spaceId)
      .then((got) => {
        if (!cancel) setBody(got);
      })
      .catch((err: unknown) => {
        if (!cancel) setError(err instanceof Error ? err.message : "Could not load proposals");
      });
    return () => {
      cancel = true;
    };
  }, [spaceId]);

  if (!spaceId) return null;
  if (error) {
    return (
      <p data-testid="ontology-confirm-error" className="mt-4 text-sm text-[var(--color-danger)]">
        {error}
      </p>
    );
  }
  if (!body) {
    return (
      <p data-testid="ontology-confirm-loading" className="mt-4 text-sm text-[var(--color-ink-muted)]">
        Loading proposals...
      </p>
    );
  }
  return (
    <OntologyConfirmList
      items={body}
      onEdit={async (id, description) => {
        await editCustomerItem(id, spaceId, { description });
        setBody(await listCustomerOntology(spaceId));
      }}
      onConfirm={async (id) => {
        await confirmCustomerItem(id, spaceId);
        setBody(await listCustomerOntology(spaceId));
      }}
    />
  );
}

export function OntologyConfirmList({
  items,
  onEdit,
  onConfirm,
}: {
  items: CustomerOntology;
  onEdit?: (id: string, description: string) => Promise<void>;
  onConfirm?: (id: string) => Promise<void>;
}) {
  return (
    <section data-testid="ontology-confirm" className="mt-4 border border-[var(--color-line)] px-3 py-3">
      <h2 className="text-sm font-semibold">Confirm the proposal</h2>
      <p className="mt-1 text-sm text-[var(--color-ink-muted)]">
        The model proposed these objects, links, and measures. Confirm or edit each one.
        A confirm records who, when, and the version. Confirmed items are the context for SQL.
      </p>
      <ul className="mt-3 flex flex-col gap-2">
        {items.proposed.map((row) => (
          <ProposalRow key={row.id} row={row} onEdit={onEdit} onConfirm={onConfirm} />
        ))}
        {!items.proposed.length && (
          <li className="text-sm text-[var(--color-ink-muted)]">No proposal waiting.</li>
        )}
      </ul>
      {items.confirmed.length ? (
        <ul data-testid="ontology-confirmed" className="mt-3 flex flex-col gap-2">
          {items.confirmed.map((row) => (
            <li key={row.id} className="text-sm">
              <span className="font-mono text-xs">{row.kind} {row.payload.name || row.id}</span>
              <span className="mt-1 block text-xs text-[var(--color-ink-muted)]">
                Confirmed by {row.confirmed_by || "unknown"} at {row.confirmed_at || row.ts}. Version{" "}
                {row.version_id}
                {typeof row.confirm_version === "number" ? `, confirm ${row.confirm_version}` : ""}.
              </span>
            </li>
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function ProposalRow({
  row,
  onEdit,
  onConfirm,
}: {
  row: CustomerItem;
  onEdit?: (id: string, description: string) => Promise<void>;
  onConfirm?: (id: string) => Promise<void>;
}) {
  const [description, setDescription] = useState(String(row.payload.description || ""));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function run(job: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await job();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save");
    } finally {
      setBusy(false);
    }
  }

  return (
    <li data-testid="ontology-proposal" className="border border-[var(--color-line)] px-2 py-2">
      <p className="font-mono text-xs">
        {row.kind} {row.payload.name || row.id}
      </p>
      <label className="mt-2 block text-xs text-[var(--color-ink-muted)]">
        Description
        <input
          value={description}
          onChange={(event) => setDescription(event.target.value)}
          className="mt-1 h-9 w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-2 text-sm"
        />
      </label>
      <div className="mt-2 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => run(() => onEdit?.(row.id, description) ?? Promise.resolve())}
          className="h-9 border border-[var(--color-line)] px-2 text-sm"
        >
          Save edit
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => run(() => onConfirm?.(row.id) ?? Promise.resolve())}
          className="h-9 border border-[var(--color-line)] px-2 text-sm"
        >
          Confirm
        </button>
      </div>
      {error ? <p className="mt-1 text-xs text-[var(--color-danger)]">{error}</p> : null}
    </li>
  );
}
