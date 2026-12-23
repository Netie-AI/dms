import { useCallback, useEffect, useState } from "react";
import { Button, Field, INPUT, Problem } from "@/components/onto/bits";
import { Pill, Section } from "@/components/PageShell";
import {
  applyRun,
  changeSteps,
  declareType,
  declineRun,
  fetchRuns,
  fetchThings,
  proposeRun,
  undoRun,
  valueText,
  type OntoRun,
  type OwnProperty,
  type OwnRule,
  type ReviewItem,
  type Thing,
  type ThingsBody,
} from "@/lib/ontoReview";

const says = (err: unknown) => (err instanceof Error ? err.message : "That did not work.");
const label = (p: OwnProperty) => p.title || p.name.replace(/_/g, " ");
const keyLine = (key: Record<string, string>) => Object.values(key).join(", ");

/** Values DMS keeps itself, beside the customer's rows. Rendered only when it is switched on. */
export function OntologyThings({
  spaceId,
  types,
  onChanged,
}: {
  spaceId: string;
  types: ReviewItem[];
  /** Reads the types again: a second value is added to the list as it is now. */
  onChanged: () => Promise<void>;
}) {
  const [picked, setPicked] = useState("");
  const [runs, setRuns] = useState<OntoRun[]>([]);
  const [problem, setProblem] = useState<string | null>(null);
  const [seen, setSeen] = useState(0);
  const type = types.find((t) => t.item_id === picked);

  const load = useCallback(async () => {
    try {
      setRuns((await fetchRuns(spaceId))?.runs ?? []);
    } catch (err) {
      setProblem(says(err));
    }
  }, [spaceId]);
  useEffect(() => {
    void load();
  }, [load]);

  async function act(work: () => Promise<unknown>) {
    setProblem(null);
    try {
      await work();
    } catch (err) {
      setProblem(says(err));
    } finally {
      await Promise.all([load(), onChanged()]);
      setSeen((n) => n + 1);
    }
  }

  return (
    <Section
      title="Our own notes and levels"
      description="Values DMS keeps beside your data, such as a reorder level or a note. Your own systems are only read, never changed."
    >
      <RunList
        runs={runs}
        onApply={(run, ref) => act(() => applyRun(spaceId, run.id, ref))}
        onDecline={(run) => act(() => declineRun(spaceId, run.id))}
        onUndo={(run) => act(() => undoRun(spaceId, run.id))}
      />
      <Problem text={problem} />
      {types.length ? (
        <div className="mt-4 max-w-sm">
          <Field label="Which thing">
            <select
              data-testid="things-type"
              className={INPUT}
              value={picked}
              onChange={(e) => setPicked(e.target.value)}
            >
              <option value="">Choose one</option>
              {types.map((t) => (
                <option key={t.item_id} value={t.item_id}>
                  {t.title}
                </option>
              ))}
            </select>
          </Field>
        </div>
      ) : (
        <p className="text-sm text-[var(--color-ink-muted)]">Confirm a thing first.</p>
      )}
      {type && (
        <>
          <Declare
            key={`d-${type.item_id}`}
            type={type}
            types={types}
            onSave={(props, rules) => act(() => declareType(spaceId, type.item_id, props, rules))}
          />
          <ThingPicker
            key={`t-${type.item_id}`}
            spaceId={spaceId}
            type={type.title}
            seen={seen}
            parentKeys={Object.fromEntries(types.map((t) => [t.title, t.key ?? []]))}
            onPropose={(steps) => act(() => proposeRun(spaceId, steps))}
          />
        </>
      )}
    </Section>
  );
}

export function RunList({
  runs,
  onApply,
  onDecline,
  onUndo,
}: {
  runs: OntoRun[];
  onApply: (run: OntoRun, ref: string) => void;
  onDecline: (run: OntoRun) => void;
  onUndo: (run: OntoRun) => void;
}) {
  const waiting = runs.filter((r) => r.status === "waiting");
  const past = runs.filter((r) => r.status !== "waiting");
  return (
    <>
      {waiting.map((run) => (
        <WaitingRun key={run.id} run={run} onApply={onApply} onDecline={onDecline} />
      ))}
      {past.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer py-2 text-[var(--color-ink-muted)]">
            {past.length} earlier {past.length === 1 ? "change" : "changes"}
          </summary>
          <ul className="mt-1 divide-y divide-[var(--color-line)] border border-[var(--color-line)]">
            {past.map((run) => (
              <li key={run.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
                <span className="min-w-0 break-words">
                  {run.status === "refused"
                    ? `Stopped: ${run.reason_text}`
                    : `${run.status === "declined" ? "Not approved: " : run.undo_of ? "Undone: " : ""}${run.changes
                        .map((c) => `${c.title} ${keyLine(c.key)}`)
                        .slice(0, 3)
                        .join("; ")}${run.changes.length > 3 ? ` and ${run.changes.length - 3} more` : ""}`}
                  {run.approval_ref && (
                    <span className="ml-2 text-[var(--color-ink-muted)]">{run.approval_ref}</span>
                  )}
                </span>
                {run.status === "applied" && !run.undo_of && !run.undone_by ? (
                  <Button onClick={() => onUndo(run)}>Undo</Button>
                ) : run.undone_by ? (
                  <Pill>undone</Pill>
                ) : null}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function WaitingRun({
  run,
  onApply,
  onDecline,
}: {
  run: OntoRun;
  onApply: (run: OntoRun, ref: string) => void;
  onDecline: (run: OntoRun) => void;
}) {
  const [ref, setRef] = useState("");
  return (
    <div
      data-testid="run-waiting"
      className="mb-3 border border-[var(--color-accent)]/50 bg-[var(--color-accent-soft)]/40 px-3.5 py-3"
    >
      <p className="font-medium">
        {run.undo_of ? "Put it back as it was?" : "Make this change?"} Nothing is changed yet.
      </p>
      <div className="mt-2 max-h-80 overflow-auto">
        <table className="w-full text-left text-sm">
          <thead>
            <tr className="text-xs text-[var(--color-ink-muted)]">
              <th className="py-1 pr-3 font-medium">Thing</th>
              <th className="py-1 pr-3 font-medium">Value</th>
              <th className="py-1 pr-3 font-medium">Now</th>
              <th className="py-1 font-medium">After</th>
            </tr>
          </thead>
          <tbody>
            {run.changes.flatMap((c) =>
              (c.fields.length ? c.fields : [{ name: "", before: null, after: null }]).map((f) => (
                <tr
                  key={`${c.type}-${keyLine(c.key)}-${f.name}`}
                  className="border-t border-[var(--color-line)] align-top"
                >
                  <td className="py-1.5 pr-3">
                    {c.title} {keyLine(c.key)}
                  </td>
                  <td className="py-1.5 pr-3">
                    {f.name ? f.name.replace(/_/g, " ") : c.after === null ? "removed" : "added"}
                  </td>
                  <td className="break-words py-1.5 pr-3 text-[var(--color-ink-muted)]">
                    {f.name ? valueText(f.before) : ""}
                  </td>
                  <td className="break-words py-1.5 font-medium">{f.name ? valueText(f.after) : ""}</td>
                </tr>
              )),
            )}
          </tbody>
        </table>
      </div>
      <div className="mt-3 flex flex-wrap items-end gap-2">
        <div className="w-56">
          <Field label="Ticket or reference, such as CHG-104">
            <input
              data-testid="run-ref"
              className={INPUT}
              value={ref}
              maxLength={200}
              onChange={(e) => setRef(e.target.value)}
            />
          </Field>
        </div>
        <Button testId="run-apply" main disabled={ref.trim().length < 3} onClick={() => onApply(run, ref.trim())}>
          Approve
        </Button>
        <Button onClick={() => onDecline(run)}>Do not</Button>
      </div>
    </div>
  );
}

const KINDS: [OwnProperty["type"], string][] = [
  ["number", "a number"],
  ["text", "text"],
  ["date", "a date"],
  ["yes_no", "yes or no"],
  ["link", "a link to a thing"],
];
const CHECKS = ["<", "<=", ">", ">=", "=", "<>", "is empty"];

/** ``our level`` is stored as ``our_level``; the words stay as its shown name. */
export function propertyName(text: string): string {
  const name = text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^[^a-z]+|_+$/g, "");
  return name.slice(0, 64);
}

/** Stop when A is more than B. A value of ours that is still blank does not trip it. */
export function ruleFrom(
  left: string,
  op: string,
  right: string,
  text: string,
  props: OwnProperty[],
  taken: string[],
): OwnRule {
  const own = new Set(props.map((p) => p.name));
  const number = right.trim() !== "" && !Number.isNaN(Number(right));
  const known = own.has(propertyName(right)) ? propertyName(right) : right.trim();
  const guards = [left, ...(number || op === "is empty" ? [] : [known])]
    .filter((n) => own.has(n) && op !== "is empty")
    .map((n) => ({ left: { property: n }, op: "is not empty" }));
  let name = propertyName(text).slice(0, 40) || "rule";
  while (taken.includes(name)) name += "_2";
  return {
    name,
    text: text.trim(),
    block_when: [
      ...guards,
      {
        left: { property: left },
        op,
        ...(op === "is empty" ? {} : { right: number ? { value: Number(right) } : { property: known } }),
      },
    ],
  };
}

function Declare({
  type,
  types,
  onSave,
}: {
  type: ReviewItem;
  types: ReviewItem[];
  onSave: (props: OwnProperty[], rules: OwnRule[]) => void;
}) {
  const props = type.own_properties ?? [];
  const rules = type.rules ?? [];
  const [name, setName] = useState("");
  const [kind, setKind] = useState<OwnProperty["type"]>("number");
  const [to, setTo] = useState(types[0]?.title ?? "");
  const [left, setLeft] = useState("");
  const [op, setOp] = useState("<");
  const [right, setRight] = useState("");
  const [why, setWhy] = useState("");
  // A name in another script keeps its words as the title and gets a plain name to store.
  const id = propertyName(name) || (name.trim() ? `value_${props.length + 1}` : "");
  return (
    <details className="mt-3 text-sm" open={!props.length}>
      <summary className="cursor-pointer py-2 text-[var(--color-accent)]">
        What DMS keeps for each {type.title}
      </summary>
      <ul className="mt-1">
        {props.map((p) => (
          <li key={p.name} className="flex flex-wrap items-center justify-between gap-2 py-1">
            <span>
              {label(p)}, {KINDS.find((k) => k[0] === p.type)?.[1]}
              {p.to ? ` (${p.to})` : ""}
            </span>
            <Button onClick={() => onSave(props.filter((x) => x !== p), rules)}>Remove</Button>
          </li>
        ))}
        {rules.map((r) => (
          <li key={r.name} className="flex flex-wrap items-center justify-between gap-2 py-1">
            <span>Stops with: {r.text}</span>
            <Button onClick={() => onSave(props, rules.filter((x) => x !== r))}>Remove</Button>
          </li>
        ))}
      </ul>
      <div className="mt-2 flex flex-wrap items-end gap-2">
        <div className="w-44">
          <Field label="New value to keep">
            <input
              data-testid="prop-name"
              className={INPUT}
              value={name}
              maxLength={60}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
        </div>
        <div className="w-40">
          <Field label="It is">
            <select
              className={INPUT}
              value={kind}
              onChange={(e) => setKind(e.target.value as OwnProperty["type"])}
            >
              {KINDS.map(([k, words]) => (
                <option key={k} value={k}>
                  {words}
                </option>
              ))}
            </select>
          </Field>
        </div>
        {kind === "link" && (
          <div className="w-40">
            <Field label="To">
              <select className={INPUT} value={to} onChange={(e) => setTo(e.target.value)}>
                {types.map((t) => (
                  <option key={t.item_id}>{t.title}</option>
                ))}
              </select>
            </Field>
          </div>
        )}
        <Button
          testId="prop-add"
          disabled={!id}
          onClick={() => {
            onSave(
              [...props, { name: id, title: name.trim(), type: kind, ...(kind === "link" ? { to } : {}) }],
              rules,
            );
            setName("");
          }}
        >
          Add
        </Button>
      </div>
      {props.length > 0 && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <div className="w-44">
            <Field label="Stop a change when">
              <select className={INPUT} value={left} onChange={(e) => setLeft(e.target.value)}>
                <option value="">Choose a value</option>
                {props.map((p) => (
                  <option key={p.name} value={p.name}>
                    {label(p)}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <div className="w-28">
            <Field label="is">
              <select className={INPUT} value={op} onChange={(e) => setOp(e.target.value)}>
                {CHECKS.map((c) => (
                  <option key={c}>{c}</option>
                ))}
              </select>
            </Field>
          </div>
          {op !== "is empty" && (
            <div className="w-44">
              <Field label="A number, or a column">
                <input className={INPUT} value={right} onChange={(e) => setRight(e.target.value)} />
              </Field>
            </div>
          )}
          <div className="w-64">
            <Field label="Say why">
              <input className={INPUT} value={why} maxLength={200} onChange={(e) => setWhy(e.target.value)} />
            </Field>
          </div>
          <Button
            disabled={!left || !why.trim() || (op !== "is empty" && !right.trim())}
            onClick={() => {
              onSave(props, [...rules, ruleFrom(left, op, right, why, props, rules.map((r) => r.name))]);
              setRight("");
              setWhy("");
            }}
          >
            Add the rule
          </Button>
        </div>
      )}
    </details>
  );
}

function ThingPicker({
  spaceId,
  type,
  seen,
  parentKeys,
  onPropose,
}: {
  spaceId: string;
  type: string;
  seen: number;
  parentKeys: Record<string, string[]>;
  onPropose: (steps: Record<string, unknown>[]) => void;
}) {
  const [find, setFind] = useState("");
  const [body, setBody] = useState<ThingsBody | null>(null);
  const [open, setOpen] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    const timer = setTimeout(() => {
      fetchThings(spaceId, type, find, ctrl.signal)
        .then((got) => !ctrl.signal.aborted && setBody(got))
        .catch(() => !ctrl.signal.aborted && setBody(null));
    }, 250);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [spaceId, type, find, seen]);
  if (!body?.properties.length && !body?.own) return null;
  return (
    <div className="mt-3">
      <input
        type="search"
        value={find}
        onChange={(e) => setFind(e.target.value)}
        placeholder={`Find ${/^[aeiou]/i.test(type) ? "an" : "a"} ${type}`}
        className={INPUT}
      />
      <ul className="mt-2 divide-y divide-[var(--color-line)] border border-[var(--color-line)]">
        {body.things.map((thing) => {
          const id = keyLine(thing.key);
          return (
            <li key={id} className="px-3 py-2 text-sm">
              <button
                type="button"
                data-testid="thing"
                aria-expanded={open === id}
                onClick={() => setOpen(open === id ? "" : id)}
                className="flex w-full flex-wrap justify-between gap-2 text-left max-lg:min-h-11"
              >
                <span className="min-w-0 break-words">
                  <span className="font-medium">{id}</span>{" "}
                  <span className="text-[var(--color-ink-muted)]">
                    {Object.values(thing.source).slice(0, 3).map(valueText).join(", ")}
                  </span>
                </span>
                <span className="text-[var(--color-ink-muted)]">
                  {body.properties
                    .filter((p) => p.name in thing.own)
                    .map((p) => `${label(p)} ${valueText(thing.own[p.name])}`)
                    .join(", ") || "nothing kept"}
                </span>
              </button>
              {open === id && (
                <ThingForm
                  thing={thing}
                  props={body.properties}
                  onLook={(form) => {
                    const steps = changeSteps(type, thing, form, body.properties, parentKeys);
                    if (steps.length) onPropose(steps);
                    setOpen("");
                  }}
                />
              )}
            </li>
          );
        })}
        {!body.things.length && (
          <li className="px-3 py-4 text-sm text-[var(--color-ink-muted)]">Nothing matches.</li>
        )}
      </ul>
      {body.more && (
        <p className="mt-1 text-sm text-[var(--color-ink-muted)]">There are more. Type to narrow it.</p>
      )}
    </div>
  );
}

function ThingForm({
  thing,
  props,
  onLook,
}: {
  thing: Thing;
  props: OwnProperty[];
  onLook: (form: Record<string, string>) => void;
}) {
  const [form, setForm] = useState<Record<string, string>>(
    Object.fromEntries(
      props.map((p) => {
        const v = thing.own[p.name];
        return [p.name, v === undefined ? "" : p.type === "link" ? valueText(v) : String(v)];
      }),
    ),
  );
  return (
    <div className="mt-2 grid gap-3 pb-1 sm:grid-cols-2">
      {props.map((p) => (
        <Field key={p.name} label={p.to ? `${label(p)} (${p.to})` : label(p)}>
          {p.type === "yes_no" || p.choices?.length ? (
            <select
              className={INPUT}
              value={form[p.name]}
              onChange={(e) => setForm({ ...form, [p.name]: e.target.value })}
            >
              <option value="">blank</option>
              {(p.type === "yes_no" ? ["true", "false"] : p.choices!).map((c) => (
                <option key={c} value={c}>
                  {c === "true" ? "yes" : c === "false" ? "no" : c}
                </option>
              ))}
            </select>
          ) : (
            <input
              data-testid={`own-${p.name}`}
              className={INPUT}
              type={p.type === "date" ? "date" : "text"}
              inputMode={p.type === "number" ? "decimal" : undefined}
              value={form[p.name]}
              onChange={(e) => setForm({ ...form, [p.name]: e.target.value })}
            />
          )}
        </Field>
      ))}
      <div className="sm:col-span-2">
        <Button testId="thing-look" main onClick={() => onLook(form)}>
          See before and after
        </Button>
      </div>
    </div>
  );
}
