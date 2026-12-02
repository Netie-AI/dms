import { useEffect, useState, type FormEvent } from "react";
import {
  approveKnowledgeNote,
  fetchKnowledgeNotes,
  knowledgeLoadRefusal,
  noteAuditLine,
  proposeKnowledgeNote,
  reviseKnowledgeNote,
  stewardRefusal,
  type KnowledgeNote,
  StewardApiError,
} from "@/lib/ontologyApi";

export const KNOWLEDGE_EMPTY =
  "No business definitions yet. Write the first one in a plain sentence, then approve it.";

export const KNOWLEDGE_NO_SPACE = "Pick a Space first. Notes belong to one Space.";

function asError(err: unknown, fallback: string): string {
  if (err instanceof StewardApiError) return err.message;
  return fallback;
}

export function KnowledgeNotesView({
  spaceId,
  notes,
  loading,
  error,
  busyId,
  onApprove,
  onPropose,
  onRevise,
}: {
  spaceId: string | null;
  notes: KnowledgeNote[];
  loading: boolean;
  error: string | null;
  busyId: string | null;
  onApprove: (id: string) => void;
  onPropose: (body: string) => void;
  onRevise: (id: string, body: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const [reviseId, setReviseId] = useState<string | null>(null);
  const [reviseBody, setReviseBody] = useState("");

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const text = draft.trim();
    if (!text) return;
    onPropose(text);
    setDraft("");
  };

  return (
    <section
      data-testid="steward-knowledge"
      className="mt-6 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-4 py-4"
    >
      <p className="text-[11px] font-semibold uppercase tracking-[0.1em] text-[var(--color-ink-muted)]">
        Business definitions
      </p>
      <p className="mt-2 text-sm text-[var(--color-ink)]">
        Plain sentences the model can use as context. Propose, then approve. Nothing is served until
        a steward approves it.
      </p>
      {!spaceId ? (
        <p data-testid="steward-knowledge-empty" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          {KNOWLEDGE_NO_SPACE}
        </p>
      ) : null}
      {loading ? (
        <p data-testid="steward-knowledge-loading" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          Loading notes…
        </p>
      ) : null}
      {error ? (
        <p data-testid="steward-knowledge-error" className="mt-3 text-sm text-[var(--color-danger)]">
          {error}
        </p>
      ) : null}
      {!loading && !error && spaceId && notes.length === 0 ? (
        <p data-testid="steward-knowledge-empty" className="mt-3 text-sm text-[var(--color-ink-muted)]">
          {KNOWLEDGE_EMPTY}
        </p>
      ) : null}
      <ul className="mt-3 flex flex-col gap-2">
        {notes.map((note) => {
          const audit = noteAuditLine(note);
          return (
            <li
              key={note.note_id}
              data-testid={`steward-note-${note.note_id}`}
              className="border border-[var(--color-line)] px-3 py-2"
            >
              <p className="text-sm text-[var(--color-ink)]">{note.body}</p>
              <p className="mt-0.5 font-mono text-[11px] text-[var(--color-ink-muted)]">
                {note.status} · v{note.version}
              </p>
              {audit ? (
                <p
                  data-testid={`steward-note-audit-${note.note_id}`}
                  className="mt-1 text-xs text-[var(--color-ink-muted)]"
                >
                  {audit}
                </p>
              ) : null}
              {note.status === "proposed" ? (
                <button
                  type="button"
                  data-testid={`steward-note-approve-${note.note_id}`}
                  disabled={busyId === note.note_id}
                  onClick={() => onApprove(note.note_id)}
                  className="mt-2 min-h-11 border border-[var(--color-accent)] px-3 text-sm text-[var(--color-accent)]"
                >
                  Approve
                </button>
              ) : (
                <button
                  type="button"
                  data-testid={`steward-note-revise-${note.note_id}`}
                  onClick={() => {
                    setReviseId(note.note_id);
                    setReviseBody(note.body);
                  }}
                  className="mt-2 min-h-11 border border-[var(--color-line)] px-3 text-sm"
                >
                  Revise
                </button>
              )}
              {reviseId === note.note_id ? (
                <form
                  className="mt-2 flex flex-col gap-2"
                  onSubmit={(event) => {
                    event.preventDefault();
                    const text = reviseBody.trim();
                    if (!text) return;
                    onRevise(note.note_id, text);
                    setReviseId(null);
                  }}
                >
                  <textarea
                    data-testid={`steward-note-revise-body-${note.note_id}`}
                    value={reviseBody}
                    onChange={(e) => setReviseBody(e.target.value)}
                    rows={3}
                    className="w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-2 py-1 text-sm"
                  />
                  <button
                    type="submit"
                    className="min-h-11 self-start border border-[var(--color-line)] px-3 text-sm"
                  >
                    Save revision
                  </button>
                </form>
              ) : null}
            </li>
          );
        })}
      </ul>
      {spaceId ? (
        <form className="mt-4 flex flex-col gap-2" onSubmit={submit}>
          <label className="text-xs text-[var(--color-ink-muted)]" htmlFor="steward-knowledge-body">
            New definition
          </label>
          <textarea
            id="steward-knowledge-body"
            data-testid="steward-knowledge-body"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={3}
            className="w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-2 py-1 text-sm"
          />
          <button
            type="submit"
            data-testid="steward-knowledge-propose"
            disabled={busyId === "propose" || !draft.trim()}
            className="min-h-11 self-start border border-[var(--color-line)] px-3 text-sm"
          >
            Propose note
          </button>
        </form>
      ) : null}
    </section>
  );
}

/** Hidden while DMS_SPACE_KNOWLEDGE is off (the route 404s). */
export function KnowledgeNotes({
  spaceId,
  initialNotes,
}: {
  spaceId: string | null;
  initialNotes?: KnowledgeNote[] | null;
}) {
  const seeded = initialNotes !== undefined;
  const [on, setOn] = useState(seeded);
  const [notes, setNotes] = useState<KnowledgeNote[]>(initialNotes ?? []);
  const [loading, setLoading] = useState(!seeded);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  useEffect(() => {
    if (seeded) return;
    const id = (spaceId ?? "").trim();
    if (!id) {
      setOn(false);
      setNotes([]);
      setLoading(false);
      setError(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError(null);
    void fetchKnowledgeNotes(id)
      .then((body) => {
        if (cancelled) return;
        if (body === null) {
          setOn(false);
          setNotes([]);
        } else {
          setOn(true);
          setNotes(body);
        }
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setOn(true);
        setError(asError(err, knowledgeLoadRefusal()));
        setNotes([]);
        setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [spaceId, seeded]);

  if (!on) return null;

  const run = async (id: string, work: () => Promise<void>) => {
    setBusyId(id);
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
    <KnowledgeNotesView
      spaceId={spaceId}
      notes={notes}
      loading={loading}
      error={error}
      busyId={busyId}
      onApprove={(id) => {
        void run(id, async () => {
          const next = await approveKnowledgeNote(id);
          setNotes((prev) => (prev ?? []).map((row) => (row.note_id === id ? next : row)));
        });
      }}
      onPropose={(body) => {
        const id = (spaceId ?? "").trim();
        if (!id) return;
        void run("propose", async () => {
          const next = await proposeKnowledgeNote(id, body);
          setNotes((prev) => [...(prev ?? []), next]);
        });
      }}
      onRevise={(id, body) => {
        void run(id, async () => {
          const next = await reviseKnowledgeNote(id, body);
          setNotes((prev) => [...(prev ?? []).filter((row) => row.note_id !== next.note_id), next]);
        });
      }}
    />
  );
}
