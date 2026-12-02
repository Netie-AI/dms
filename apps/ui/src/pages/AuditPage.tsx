import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ConstraintTracePanel } from "@/components/ConstraintTracePanel";
import { GovAudit } from "@/components/studio/GovAudit";
import { FeedbackAuditList } from "@/components/FeedbackLoop";
import { useApp } from "@/context/AppContext";
import { SignGate } from "@/pages/SignPanel";

export const AUDIT_EMPTY =
  "No audit entries yet. Ingest a file in Studio or confirm an Amend proposal; each writes a ledger receipt here.";

type Ref = { seq: number; cortex_entry_id: string; created_at?: string | null };

export type LedgerState =
  | { kind: "loading" }
  | { kind: "ok"; rows: Ref[] }
  | { kind: "forbidden" }
  | { kind: "error" };

export type VerifyState =
  | { kind: "idle" }
  | { kind: "ok"; checked: number | null }
  | { kind: "broken"; at: number }
  | { kind: "failed"; message: string; code: string | null };

type Fetcher = (input: string, init?: RequestInit) => Promise<Response>;

export async function loadLedger(f: Fetcher = (u, i) => fetch(u, i)): Promise<LedgerState> {
  try {
    const r = await f("/api/v1/audit/ledger");
    if (r.status === 403) return { kind: "forbidden" };
    if (!r.ok) return { kind: "error" };
    const body = await r.json();
    return Array.isArray(body) ? { kind: "ok", rows: body } : { kind: "error" };
  } catch {
    return { kind: "error" };
  }
}

export async function checkRecord(f: Fetcher = (u, i) => fetch(u, i)): Promise<VerifyState> {
  try {
    const res = await f("/api/v1/audit/ledger/verify", { method: "POST" });
    if (!res.ok) {
      const raw = (await res.text().catch(() => "")).slice(0, 80);
      const code = raw || String(res.status);
      if (res.status === 403) {
        return { kind: "failed", message: "You are not allowed to check the record.", code };
      }
      if (res.status === 503 || raw.includes("cortex_unavailable")) {
        return {
          kind: "failed",
          message: "The record service is not running, so nothing was checked.",
          code,
        };
      }
      return { kind: "failed", message: "The check could not run. Try again.", code };
    }
    const body = (await res.json()) as {
      ok?: boolean;
      first_break?: number | null;
      checked?: number;
    };
    if (body.first_break != null) return { kind: "broken", at: body.first_break };
    if (body.ok) return { kind: "ok", checked: typeof body.checked === "number" ? body.checked : null };
    return { kind: "failed", message: "The check could not run. Try again.", code: null };
  } catch {
    return { kind: "failed", message: "The check could not run. Try again.", code: null };
  }
}

export function LedgerList({ state, onRetry }: { state: LedgerState; onRetry: () => void }) {
  return (
    <ul className="mt-8 divide-y divide-[var(--color-line)] border border-[var(--color-line)] bg-[var(--color-surface)]/70">
      {state.kind === "loading" && (
        <li className="px-3 py-4 text-sm text-[var(--color-ink-muted)]">Loading…</li>
      )}
      {state.kind === "forbidden" && (
        <li className="px-3 py-4 text-sm text-[var(--color-ink-muted)]">
          You are not allowed to see the record.
        </li>
      )}
      {state.kind === "error" && (
        <li className="px-3 py-4 text-sm text-[var(--color-ink-muted)]">
          The record is unavailable right now.{" "}
          <button
            type="button"
            onClick={onRetry}
            className="ml-2 border border-[var(--color-line)] px-2 py-1 hover:border-[var(--color-accent)]"
          >
            Try again
          </button>
        </li>
      )}
      {state.kind === "ok" && state.rows.length === 0 && (
        <li
          data-testid="audit-empty"
          className="px-3 py-4 text-sm text-[var(--color-ink-muted)]"
        >
          No audit entries yet. Ingest a file in{" "}
          <Link to="/studio" className="text-[var(--color-accent)] hover:underline">
            Studio
          </Link>{" "}
          or confirm an{" "}
          <Link to="/amend" className="text-[var(--color-accent)] hover:underline">
            Amend
          </Link>{" "}
          proposal; each writes a ledger receipt here.
        </li>
      )}
      {state.kind === "ok" &&
        state.rows.map((r) => (
          <li key={r.seq} className="flex justify-between px-3 py-3 text-sm">
            <span className="font-mono text-xs">{r.cortex_entry_id}</span>
            <span className="text-[var(--color-ink-muted)]">#{r.seq}</span>
          </li>
        ))}
    </ul>
  );
}

export function VerifyResult({ state }: { state: VerifyState }) {
  if (state.kind === "idle") return null;
  if (state.kind === "ok") {
    return (
      <p role="status" className="mt-3 text-sm">
        <span aria-hidden="true">✓ </span>
        {state.checked == null
          ? "Record intact."
          : `Record intact: ${state.checked} ${state.checked === 1 ? "entry" : "entries"} checked.`}
      </p>
    );
  }
  if (state.kind === "broken") {
    return (
      <p role="status" className="mt-3 text-sm">
        <span aria-hidden="true">✗ </span>
        {`The record changed at entry ${state.at}.`}
      </p>
    );
  }
  return (
    <p role="status" className="mt-3 text-sm" title={state.code ?? undefined}>
      <span aria-hidden="true">✗ </span>
      {state.message}
    </p>
  );
}

export function AuditPage() {
  const [ledger, setLedger] = useState<LedgerState>({ kind: "loading" });
  const [verify, setVerify] = useState<VerifyState>({ kind: "idle" });
  const [busy, setBusy] = useState(false);
  // The trace belongs to the answer, so it is read from the envelope the app
  // already holds. Audit does not re-ask, and there is no cascade endpoint to
  // poll: a second read path would be a second source of truth.
  const { latestAnswer } = useApp();

  const load = () => {
    setLedger({ kind: "loading" });
    void loadLedger().then(setLedger);
  };

  useEffect(load, []);

  const runVerify = async () => {
    if (busy) return;
    setBusy(true);
    try {
      setVerify(await checkRecord());
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="h-full overflow-y-auto px-8 py-8">
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-[var(--color-ink-muted)]">
        Record
      </p>
      <h1 className="mt-2 font-[family-name:var(--font-display)] text-3xl font-semibold tracking-tight">
        Audit
      </h1>
      <p className="mt-3 max-w-xl text-[var(--color-ink-muted)]">
        Every recorded change, in the order it was written.
      </p>
      <GovAudit />
      <button
        type="button"
        disabled={busy}
        onClick={() => void runVerify()}
        className="mt-6 border border-[var(--color-line)] px-3 py-2 text-sm hover:border-[var(--color-accent)] disabled:opacity-60"
      >
        {busy ? "Checking…" : "Check the record"}
      </button>
      <VerifyResult state={verify} />
      <LedgerList state={ledger} onRetry={load} />
      <ConstraintTracePanel trace={latestAnswer?.constraint_trace} />
      <SignGate />
      <FeedbackAuditList />
    </div>
  );
}
