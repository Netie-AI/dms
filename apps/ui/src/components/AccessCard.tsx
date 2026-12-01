import { useId, useState } from "react";
import { nextAccessRequestState, postAccessRequest, postGrantAskback } from "@/lib/api";
import type { AccessCandidate, AccessNeeded, AnswerEnvelope, GrantedSpace } from "@/lib/types";
import { accessRequestVisible, switchableSpaces } from "@/components/studio/abstainReason";

const BUTTON =
  "min-h-[44px] w-full border px-3 py-2 text-left text-sm font-medium focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-accent)] disabled:opacity-50 sm:w-auto";

type GrantAction = "grant" | "define_measure" | "pick_measure";

function candidateLabel(row: AccessCandidate): string {
  const where = `${row.table}.${row.column}`;
  const named = row.kind === "measure" && row.name !== row.column ? `${row.name} (${where})` : where;
  return row.source ? `${named} from ${row.source}` : named;
}

function headline(access: AccessNeeded): string {
  if (!access.token || !access.column) return `${access.table} is not shared with this Space.`;
  const where = `${access.table}.${access.column}`;
  if (access.kind === "define") return `${where} is shared with this Space, but no measure is declared.`;
  return access.source
    ? `${where} from ${access.source} is not shared with this Space.`
    : `${where} is not shared with this Space.`;
}

/**
 * Which Space has the table, plus Switch and (only when the route exists)
 * Ask the steward. A missing route hides the request button.
 *
 * UX-GRANT-DATA-01: with a token the card also lists the ranked candidates.
 * A shared one can be picked (the question is asked again on that table).
 * An unshared one can be allowed by a steward, which grants and asks again.
 * The proposed formula and SQL are shown and never run here.
 */
export function AccessCard({
  access,
  busy,
  onSwitch,
  onFollow,
  serverSpaceIds = [],
  initialRouteMissing = false,
}: {
  access: AccessNeeded;
  busy?: boolean;
  onSwitch: (space: GrantedSpace) => void;
  /** The envelope a grant, pick, or filed measure returned. */
  onFollow?: (envelope: AnswerEnvelope) => void;
  /** Space ids from the server list for this user. Empty offers no Switch. */
  serverSpaceIds?: readonly string[];
  initialRouteMissing?: boolean;
}) {
  const titleId = useId();
  const [routeMissing, setRouteMissing] = useState(initialRouteMissing);
  const [note, setNote] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const showRequest = accessRequestVisible(access.can_request, routeMissing);
  const canSwitch = new Set(switchableSpaces(access.granted_in_spaces, serverSpaceIds).map((s) => s.id));

  async function act(action: GrantAction, candidate?: string) {
    if (!access.token || pending) return;
    setPending(true);
    setNote(null);
    try {
      const result = await postGrantAskback({
        token: access.token,
        action,
        allow: action === "grant",
        candidate,
      });
      if (result.envelope) onFollow?.(result.envelope);
      setNote(result.note);
    } catch {
      setNote("The request was refused.");
    } finally {
      setPending(false);
    }
  }

  async function request(space: GrantedSpace) {
    if (!showRequest || pending) return;
    setPending(true);
    setNote(null);
    try {
      const result = await postAccessRequest(space.id, { table: access.table });
      const next = nextAccessRequestState(result);
      setRouteMissing(next.routeMissing);
      setNote(next.note);
    } catch {
      setNote("The access request was refused.");
    } finally {
      setPending(false);
    }
  }

  return (
    <section
      data-testid="access-card"
      role="region"
      aria-labelledby={titleId}
      className="mt-3 max-w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-3"
    >
      <h2
        id={titleId}
        className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]"
      >
        Access needed
      </h2>
      <p data-testid="access-table" className="mt-2 break-words text-sm text-[var(--color-ink)]">
        {headline(access)}
      </p>
      {access.granted_in_spaces.length > 0 ? (
        <ul className="mt-3 grid gap-3">
          {access.granted_in_spaces.map((space) => (
            <li key={space.id} data-testid={`access-space-${space.id}`} className="max-w-full">
              <p className="text-sm font-medium text-[var(--color-ink)]">{space.name}</p>
              <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
                {canSwitch.has(space.id) ? (
                  <button
                    type="button"
                    data-testid={`access-switch-${space.id}`}
                    disabled={busy || pending}
                    aria-label={`Switch to that Space, ${space.name}`}
                    onClick={() => onSwitch(space)}
                    className={`${BUTTON} border-[var(--color-accent)] bg-[var(--color-accent-soft)] text-[var(--color-ink)]`}
                  >
                    Switch to that Space
                  </button>
                ) : null}
                {showRequest ? (
                  <button
                    type="button"
                    data-testid={`access-request-${space.id}`}
                    disabled={busy || pending}
                    aria-label={`Ask the steward for access, ${space.name}`}
                    onClick={() => {
                      void request(space);
                    }}
                    className={`${BUTTON} border-[var(--color-line)] bg-[var(--color-surface)] text-[var(--color-ink)]`}
                  >
                    Ask the steward for access
                  </button>
                ) : null}
              </div>
            </li>
          ))}
        </ul>
      ) : null}
      {access.token && access.candidates && access.candidates.length > 0 ? (
        <div data-testid="access-grant-askback" className="mt-3">
          <p className="text-xs text-[var(--color-ink-muted)]">
            {access.measure ? `${access.measure}: closest columns` : "Closest columns"}
          </p>
          <ul className="mt-2 grid gap-3">
            {access.candidates.map((row) => (
              <li key={row.id} data-testid={`access-candidate-${row.id}`} className="max-w-full">
                <p className="break-words text-sm text-[var(--color-ink)]">
                  {candidateLabel(row)}
                  <span className="ml-2 text-xs text-[var(--color-ink-muted)]">
                    {row.granted ? "shared" : "not shared"}
                  </span>
                </p>
                <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
                  {row.granted ? (
                    <button
                      type="button"
                      data-testid={`access-pick-${row.id}`}
                      disabled={busy || pending}
                      aria-label={`Ask again using ${candidateLabel(row)}`}
                      onClick={() => {
                        void act("pick_measure", row.id);
                      }}
                      className={`${BUTTON} border-[var(--color-accent)] bg-[var(--color-accent-soft)] text-[var(--color-ink)]`}
                    >
                      Use this
                    </button>
                  ) : null}
                  {row.can_grant ? (
                    <button
                      type="button"
                      data-testid={`access-allow-${row.id}`}
                      disabled={busy || pending}
                      aria-label={`Steward: allow ${candidateLabel(row)} for this Space`}
                      onClick={() => {
                        void act("grant", row.id);
                      }}
                      className={`${BUTTON} border-[var(--color-line)] bg-[var(--color-surface)] text-[var(--color-ink)]`}
                    >
                      Steward: allow access
                    </button>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
          {access.formula ? (
            <p data-testid="access-formula" className="mt-3 break-words text-xs text-[var(--color-ink-muted)]">
              Proposed formula, not run: <code className="text-[var(--color-ink)]">{access.formula}</code>
            </p>
          ) : null}
          {access.sql_preview ? (
            <pre
              data-testid="access-sql"
              aria-label="Proposed SQL, not run"
              className="mt-2 max-w-full overflow-x-auto whitespace-pre-wrap text-xs text-[var(--color-ink)]"
            >
              {access.sql_preview}
            </pre>
          ) : null}
          {access.formula ? (
            <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:flex-wrap">
              <button
                type="button"
                data-testid="access-define"
                disabled={busy || pending}
                onClick={() => {
                  void act("define_measure");
                }}
                className={`${BUTTON} border-[var(--color-line)] bg-[var(--color-surface)] text-[var(--color-ink)]`}
              >
                File this measure as a proposal
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
      {note ? (
        <p data-testid="access-note" className="mt-2 text-xs text-[var(--color-ink-muted)]" role="status">
          {note}
        </p>
      ) : null}
    </section>
  );
}
