import { useState } from "react";
import { Link } from "react-router-dom";
import { Button, Problem } from "@/components/onto/bits";
import { proposeNeed, type NotConfirmed, type OntologyUsed } from "@/lib/ontoReview";

/** What a confirmed answer rests on. Nothing when the answer did not come that way. */
export function OntologyUsedNote({ used }: { used?: OntologyUsed | null }) {
  if (!used) return null;
  return (
    <details data-testid="ontology-used" className="mt-2 text-sm">
      <summary className="cursor-pointer py-1 text-[var(--color-ink-muted)]">
        What this rests on
      </summary>
      <dl className="mt-1 grid gap-2 border-l-2 border-[var(--color-line)] pl-3">
        {used.measures.map((m) => (
          <div key={m.title}>
            <dt className="font-medium">{m.title}</dt>
            <dd className="text-[var(--color-ink-muted)]">
              {m.description || "Counted as the steward wrote it."} Counted on {m.counted_on}
              {m.latest ? `, on the latest ${m.latest}` : ""}.
              <span className="block break-words font-mono text-xs leading-6">{m.formula}</span>
            </dd>
          </div>
        ))}
        {used.links.map((l) => (
          <div key={`${l.from}-${l.on}-${l.to}`}>
            <dt className="font-medium">
              {l.from} to {l.to}
            </dt>
            <dd className="text-[var(--color-ink-muted)]">
              {l.title ? `${l.title}, ` : ""}found by {l.on}
            </dd>
          </div>
        ))}
        {!used.measures.length && <div>{used.objects.map((o) => o.title).join(", ")}</div>}
      </dl>
    </details>
  );
}

/** A question that needs something nobody confirmed: say so above, and offer to propose it. */
export function NotConfirmedCard({
  need,
  spaceId,
}: {
  need?: NotConfirmed | null;
  spaceId: string | null;
}) {
  const [state, setState] = useState<"" | "busy" | "done" | "none" | "down">("");
  const [problem, setProblem] = useState<string | null>(null);
  if (!need || !need.can_propose || !spaceId) return null;
  const waiting = need.waiting || state === "done";
  async function go() {
    if (!need || !spaceId) return;
    setState("busy");
    setProblem(null);
    try {
      const got = await proposeNeed(spaceId, need);
      // "Not in the data" is only said when something looked.
      setState(
        got.status === "proposed" ? "done" : got.reason === "model_unavailable" ? "down" : "none",
      );
    } catch (err) {
      setState("");
      setProblem(err instanceof Error ? err.message : "That did not work.");
    }
  }
  return (
    <div
      data-testid="not-confirmed"
      className="mt-3 border border-[var(--color-line)] bg-[var(--color-surface)]/60 px-3.5 py-3 text-sm"
    >
      {waiting ? (
        <p>
          A proposal for this is waiting.{" "}
          <Link to="/ontology" className="text-[var(--color-accent)] hover:underline">
            Check it
          </Link>
          , then ask again.
        </p>
      ) : state === "none" || state === "down" ? (
        <p>
          {state === "down"
            ? "The AI service did not answer, so nothing was proposed."
            : "The data here does not hold it, as far as I can see."}{" "}
          <Link to="/ontology" className="text-[var(--color-accent)] hover:underline">
            Write it yourself
          </Link>{" "}
          if you know how it is worked out.
        </p>
      ) : (
        <Button main disabled={state === "busy"} onClick={() => void go()}>
          {state === "busy" ? "Looking…" : "Propose it"}
        </Button>
      )}
      <Problem text={problem} />
    </div>
  );
}
