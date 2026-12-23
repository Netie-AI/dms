import { useCallback, useEffect, useState } from "react";
import { Button, Field, INPUT, Problem } from "@/components/onto/bits";
import { OntologyThings } from "@/components/onto/OntologyThings";
import { Pill, Section } from "@/components/PageShell";
import { useFeature } from "@/lib/features";
import {
  confirmTogether,
  decideItem,
  fetchReview,
  proposeAll,
  writeMeasure,
  type ReviewBody,
  type ReviewItem,
  type ReviewKind,
} from "@/lib/ontoReview";

const GROUPS: { kind: ReviewKind; title: string; about: string; none: string }[] = [
  {
    kind: "object",
    title: "Things",
    about: "What the rows of each table are.",
    none: "No things yet. Press Find what is in the data.",
  },
  {
    kind: "link",
    title: "How they hang together",
    about: "Which thing points to which. An answer never joins two things without one of these.",
    none: "No links yet.",
  },
  {
    kind: "measure",
    title: "Figures",
    about: "The only sums, counts and averages an answer may give. Confirm each one yourself.",
    none: "No figures yet. Without one, a question for a number is not answered.",
  },
];

const says = (err: unknown) => (err instanceof Error ? err.message : "That did not work.");

/** Renders nothing, and calls nothing, until /v1/features says the review is switched on. */
export function OntologyReview({ spaceId, onChanged }: { spaceId: string | null; onChanged?: () => void }) {
  const on = useFeature("onto_review");
  const [body, setBody] = useState<ReviewBody | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (!on || !spaceId) return setBody(null);
      try {
        const got = await fetchReview(spaceId, signal);
        if (!signal?.aborted) setBody(got);
      } catch (err) {
        if (!signal?.aborted) setProblem(says(err));
      }
    },
    [on, spaceId],
  );
  useEffect(() => {
    const ctrl = new AbortController();
    setBody(null);
    setProblem(null);
    setNote("");
    void load(ctrl.signal);
    return () => ctrl.abort();
  }, [load]);

  async function run(name: string, work: () => Promise<string | void>) {
    setBusy(name);
    setProblem(null);
    setNote("");
    try {
      setNote((await work()) ?? "");
      onChanged?.();
    } catch (err) {
      setProblem(says(err));
    } finally {
      await load();
      setBusy("");
    }
  }

  if (!spaceId || !body) return problem ? <Problem text={problem} /> : null;
  return (
    <ReviewList
      body={body}
      busy={busy}
      note={note}
      problem={problem}
      onReload={load}
      onPropose={() =>
        run("propose", async () => {
          const got = await proposeAll(spaceId);
          if (got.status !== "proposed") return "Nothing new was found in this data.";
          return got.measures_by
            ? "Done. Check each one below."
            : "Things and links are below. The AI service was not reached, so no figures were proposed. You can write one yourself.";
        })
      }
      onConfirmAll={(items) =>
        run("all", async () => {
          // One at a time: a link needs both of its things confirmed first.
          for (const item of items) await decideItem(spaceId, item.item_id, "confirm");
        })
      }
      onDecide={(item, decision, changes) =>
        run(item.item_id, async () => {
          await decideItem(spaceId, item.item_id, decision, changes);
        })
      }
      onWrite={(fields) =>
        run("write", async () => {
          await writeMeasure(spaceId, fields);
          return "Added below, waiting for you to confirm.";
        })
      }
    />
  );
}

export function ReviewList({
  body,
  busy,
  note,
  problem,
  onReload,
  onPropose,
  onConfirmAll,
  onDecide,
  onWrite,
}: {
  body: ReviewBody;
  busy: string;
  note: string;
  problem: string | null;
  onReload: () => Promise<void>;
  onPropose: () => void;
  onConfirmAll: (items: ReviewItem[]) => void;
  onDecide: (item: ReviewItem, decision: "confirm" | "refuse", changes?: Record<string, string>) => void;
  onWrite: (fields: Record<string, string>) => void;
}) {
  const together = confirmTogether(body.items);
  const things = body.items.filter((i) => i.kind === "object" && i.status === "approved");
  return (
    <div data-testid="ontology-review" className="mt-6">
      <div className="border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-3.5 py-3">
        <p className="text-sm">
          {body.waiting
            ? `${body.waiting} to check, ${body.confirmed} confirmed.`
            : `${body.confirmed} confirmed. Nothing is waiting for you.`}{" "}
          Answers in this Space use only what is confirmed.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button testId="review-propose" main={!body.items.length} disabled={!!busy} onClick={onPropose}>
            {busy === "propose" ? "Looking…" : body.items.length ? "Look again" : "Find what is in the data"}
          </Button>
          {together.length > 0 && (
            <Button testId="review-all" main disabled={!!busy} onClick={() => onConfirmAll(together)}>
              {busy === "all" ? "Confirming…" : `Confirm the ${together.length} things and links that fit`}
            </Button>
          )}
        </div>
        {note && <p className="mt-2 text-sm text-[var(--color-ink-muted)]">{note}</p>}
        <Problem text={problem} />
      </div>
      {GROUPS.map((group) => (
        <Section
          key={group.kind}
          title={group.title}
          count={body.items.filter((i) => i.kind === group.kind && i.status !== "revoked").length}
          description={group.about}
        >
          <Group group={group} items={body.items} busy={busy} onDecide={onDecide} />
          {group.kind === "measure" && things.length > 0 && (
            <WriteMeasure things={things.map((t) => t.title)} busy={!!busy} onWrite={onWrite} />
          )}
        </Section>
      ))}
      {body.actions && (
        <OntologyThings spaceId={body.space_id} types={things} onChanged={onReload} />
      )}
    </div>
  );
}

function Group({
  group,
  items,
  busy,
  onDecide,
}: {
  group: (typeof GROUPS)[number];
  items: ReviewItem[];
  busy: string;
  onDecide: (item: ReviewItem, decision: "confirm" | "refuse", changes?: Record<string, string>) => void;
}) {
  const mine = items.filter((i) => i.kind === group.kind);
  const refused = mine.filter((i) => i.status === "revoked");
  const shown = [
    ...mine.filter((i) => i.status === "proposed"),
    ...mine.filter((i) => i.status === "approved"),
  ];
  return (
    <>
      {!shown.length && <p className="text-sm text-[var(--color-ink-muted)]">{group.none}</p>}
      <ul className="flex flex-col gap-2">
        {shown.map((item) => (
          <ItemCard key={item.item_id} item={item} busy={busy} onDecide={onDecide} />
        ))}
      </ul>
      {refused.length > 0 && (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer py-2 text-[var(--color-ink-muted)]">
            {refused.length} you refused
          </summary>
          <ul className="mt-1 flex flex-col gap-2">
            {refused.map((item) => (
              <ItemCard key={item.item_id} item={item} busy={busy} onDecide={onDecide} />
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

export function ItemCard({
  item,
  busy,
  onDecide,
  startOpen = false,
}: {
  item: ReviewItem;
  busy: string;
  onDecide: (item: ReviewItem, decision: "confirm" | "refuse", changes?: Record<string, string>) => void;
  startOpen?: boolean;
}) {
  const [editing, setEditing] = useState(startOpen);
  // A link nobody named yet is called by its two ends, not by a column.
  const ends = item.from && item.to ? `${item.from} to ${item.to}` : item.title;
  const name =
    item.kind !== "link" ? item.title : item.title === item.on ? ends : `${ends}: ${item.title}`;
  const mark =
    item.status === "approved" ? (
      <Pill tone={item.not_used ? "warn" : "ok"}>{item.not_used ? "not in use" : "confirmed"}</Pill>
    ) : item.status === "revoked" ? (
      <Pill>refused</Pill>
    ) : (
      <Pill tone={item.fits ? "accent" : "danger"}>{item.fits ? "to check" : "does not fit"}</Pill>
    );
  return (
    <li
      data-testid={`review-${item.kind}`}
      className="border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-3.5 py-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="min-w-0 break-words font-medium">{name}</h3>
        {mark}
      </div>
      <p className="mt-1 text-sm">{item.says}</p>
      <ul className="mt-1.5 text-sm text-[var(--color-ink-muted)]">
        {item.evidence.map((line) => (
          <li key={line}>{line}</li>
        ))}
        {item.example && <li>{item.kind === "measure" ? item.example : `Example: ${item.example}.`}</li>}
        {item.formula && item.description && (
          <li className="break-words font-mono text-xs leading-6">{item.formula}</li>
        )}
      </ul>
      {item.not_used && <p className="mt-2 text-sm text-[var(--color-warn)]">{item.not_used}</p>}
      {item.warning && <p className="mt-2 text-sm text-[var(--color-warn)]">{item.warning}</p>}
      {editing ? (
        <EditItem
          item={item}
          busy={!!busy}
          onCancel={() => setEditing(false)}
          onSave={(changes) => {
            setEditing(false);
            onDecide(item, "confirm", changes);
          }}
        />
      ) : (
        <div className="mt-3 flex flex-wrap gap-2">
          {item.status !== "approved" && (
            <Button main disabled={!!busy || !item.fits} onClick={() => onDecide(item, "confirm")}>
              {busy === item.item_id ? "Saving…" : "Confirm"}
            </Button>
          )}
          <Button disabled={!!busy || !item.fits} onClick={() => setEditing(true)}>
            {item.kind === "measure" ? "Change" : "Rename"}
          </Button>
          {item.status !== "revoked" && (
            <Button disabled={!!busy} onClick={() => onDecide(item, "refuse")}>
              {item.status === "approved" ? "Stop using it" : "Refuse"}
            </Button>
          )}
        </div>
      )}
    </li>
  );
}

function EditItem({
  item,
  busy,
  onCancel,
  onSave,
}: {
  item: ReviewItem;
  busy: boolean;
  onCancel: () => void;
  onSave: (changes: Record<string, string>) => void;
}) {
  const measure = item.kind === "measure";
  const first: Record<string, string> = {
    title: item.kind === "link" && item.title === item.on ? "" : item.title,
    description: item.description,
    ...(measure
      ? {
          synonyms: (item.synonyms ?? []).join(", "),
          unit: item.unit ?? "",
          as_of: item.as_of ?? "",
          expression: item.formula ?? "",
        }
      : {}),
  };
  const [form, setForm] = useState(first);
  const put = (name: string) => (e: { target: { value: string } }) =>
    setForm({ ...form, [name]: e.target.value });
  const changed = Object.fromEntries(Object.entries(form).filter(([k, v]) => v !== first[k]));
  return (
    <div className="mt-3 grid gap-3 sm:grid-cols-2">
      <Field label="Name">
        <input className={INPUT} value={form.title} maxLength={80} onChange={put("title")} />
      </Field>
      <Field label={measure ? "What it counts, and what it leaves out" : "What it is"}>
        <input className={INPUT} value={form.description} maxLength={400} onChange={put("description")} />
      </Field>
      {measure && (
        <>
          <Field label="Other words people use for it, with commas">
            <input className={INPUT} value={form.synonyms} maxLength={400} onChange={put("synonyms")} />
          </Field>
          <Field label="Unit">
            <input className={INPUT} value={form.unit} maxLength={40} onChange={put("unit")} />
          </Field>
          <Field label="Dates">
            <select className={INPUT} value={form.as_of} onChange={put("as_of")}>
              <option value="">Add up every row</option>
              {(item.date_columns ?? []).map((c) => (
                <option key={c} value={c}>{`Only the latest ${c}`}</option>
              ))}
            </select>
          </Field>
          <Field label="Formula">
            <input className={`${INPUT} font-mono`} value={form.expression} onChange={put("expression")} />
          </Field>
        </>
      )}
      <div className="flex flex-wrap gap-2 sm:col-span-2">
        <Button main disabled={busy || !form.title.trim()} onClick={() => onSave(changed)}>
          Save and confirm
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </div>
  );
}

function WriteMeasure({
  things,
  busy,
  onWrite,
}: {
  things: string[];
  busy: boolean;
  onWrite: (fields: Record<string, string>) => void;
}) {
  const [form, setForm] = useState({ title: "", counted_on: things[0], expression: "", description: "" });
  const put = (name: string) => (e: { target: { value: string } }) =>
    setForm({ ...form, [name]: e.target.value });
  return (
    <details className="mt-3 text-sm" data-testid="review-write">
      <summary className="cursor-pointer py-2 text-[var(--color-accent)]">Write a figure yourself</summary>
      <div className="mt-2 grid gap-3 border border-[var(--color-line)] px-3.5 py-3 sm:grid-cols-2">
        <Field label="Name">
          <input className={INPUT} value={form.title} maxLength={80} onChange={put("title")} />
        </Field>
        <Field label="Counted on">
          <select className={INPUT} value={form.counted_on} onChange={put("counted_on")}>
            {things.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </Field>
        <Field label="Formula, for example SUM(amount) FILTER (WHERE state = 'paid')">
          <input className={`${INPUT} font-mono`} value={form.expression} onChange={put("expression")} />
        </Field>
        <Field label="What it counts, and what it leaves out">
          <input className={INPUT} value={form.description} maxLength={400} onChange={put("description")} />
        </Field>
        <div className="sm:col-span-2">
          <Button
            main
            disabled={busy || !form.title.trim() || !form.expression.trim()}
            onClick={() => onWrite(form)}
          >
            Try it on the data
          </Button>
        </div>
      </div>
    </details>
  );
}
