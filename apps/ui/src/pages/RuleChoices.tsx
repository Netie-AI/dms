import { useRef, useState, type ReactNode } from "react";
import {
  dayWords,
  localToday,
  type ProposedRule,
  type RuleConflictDetail,
  type RuleFile,
} from "@/lib/companyRules";
import { useModalFocus } from "@/lib/useModalFocus";

/**
 * DMS_COMPANY_RULES. The questions a steward answers before a rule is live:
 * which of two rules on one subject counts and from when, whether scanned PDF
 * pages may be left out, and whether a file replaces an earlier one.
 */

const button =
  "min-h-11 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-left text-sm hover:border-[var(--color-accent)] focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] sm:min-h-0 sm:py-1";


function RuleText({ rule, label }: { rule: ProposedRule; label: string }) {
  return (
    <div className="border border-[var(--color-line)] px-3 py-2">
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">{label}</p>
      <p className="mt-1 text-xs text-[var(--color-ink-muted)]" dir="auto">
        {rule.file}, {rule.location}
      </p>
      <blockquote dir="auto" className="mt-1 text-sm text-[var(--color-ink)]">
        “{rule.quote}”
      </blockquote>
    </div>
  );
}

function Dialog({
  title,
  onClose,
  children,
  testId,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  testId: string;
}) {
  const box = useRef<HTMLDivElement | null>(null);
  useModalFocus(true, box, onClose, '[data-testid="rules-upload"]');
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/40 p-0 sm:items-center sm:p-4" onClick={onClose}>
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby={`${testId}-title`}
        data-testid={testId}
        onClick={(e) => e.stopPropagation()}
        className="max-h-[90vh] w-full max-w-2xl overflow-y-auto border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-4"
      >
        <h2 id={`${testId}-title`} className="text-sm font-semibold text-[var(--color-ink)]">
          {title}
        </h2>
        {children}
      </div>
    </div>
  );
}

/** Two rules on one subject say different things: the steward says which counts, and from when. */
export function ConflictChoice({
  conflict,
  busy,
  onChoose,
  onClose,
  error = "",
  today = localToday(),
}: {
  conflict: RuleConflictDetail;
  busy: boolean;
  onChoose: (resolve: "use_new" | "keep_old" | "keep_both", starts: string) => void;
  onClose: () => void;
  /** A choice that failed: said here, inside the dialog, not behind it. */
  error?: string;
  /** The company's today from the server (its time zone), else this computer's day. */
  today?: string;
}) {
  const [starts, setStarts] = useState(today);
  const fromWords = starts === today ? "today" : dayWords(`${starts}T00:00:00Z`);
  return (
    <Dialog title="Which rule counts?" onClose={onClose} testId="rule-conflict">
      <p className="mt-2 text-sm" role="alert">
        {conflict.message}
      </p>
      {error ? (
        <p data-testid="rule-conflict-error" role="alert" className="mt-2 text-sm text-[var(--color-danger)]">
          {error}
        </p>
      ) : null}
      <div className="mt-3 space-y-2">
        <RuleText rule={conflict.newRule} label="The rule you are approving" />
        {conflict.live.map((rule) => (
          <RuleText key={rule.rule_id} rule={rule} label="The approved rule now" />
        ))}
      </div>
      <label className="mt-3 block text-sm" htmlFor="rule-conflict-starts">
        The new rule counts from
      </label>
      <input
        id="rule-conflict-starts"
        type="date"
        value={starts}
        min={today}
        onChange={(e) => setStarts(e.target.value || today)}
        className="mt-1 min-h-11 border border-[var(--color-line)] px-2 text-sm sm:min-h-0"
      />
      <div className="mt-3 flex flex-col gap-2">
        <button type="button" disabled={busy} className={button} onClick={() => onChoose("use_new", starts)}>
          Use the new rule from {fromWords} and stop the old one
        </button>
        <button type="button" disabled={busy} className={button} onClick={() => onChoose("keep_old", "")}>
          Keep the old rule and drop the new one
        </button>
        {conflict.canKeepBoth ? (
          <button type="button" disabled={busy} className={button} onClick={() => onChoose("keep_both", "")}>
            Keep both: they are about different things
          </button>
        ) : null}
        <button type="button" disabled={busy} className={button} onClick={onClose}>
          Cancel, change nothing
        </button>
      </div>
    </Dialog>
  );
}

/** Some PDF pages gave no text. Nothing is stored until the steward says they may be left out. */
export function PagesChoice({
  sentence,
  busy,
  onLeaveOut,
  onClose,
}: {
  sentence: string;
  busy: boolean;
  onLeaveOut: () => void;
  onClose: () => void;
}) {
  return (
    <Dialog title="Some pages have no text" onClose={onClose} testId="rule-pages">
      <p className="mt-2 text-sm" role="alert" dir="auto">
        {sentence}
      </p>
      <div className="mt-3 flex flex-col gap-2 sm:flex-row">
        <button type="button" disabled={busy} className={button} onClick={onLeaveOut}>
          Leave out these pages and upload the rest
        </button>
        <button type="button" disabled={busy} className={button} onClick={onClose}>
          Cancel, upload nothing
        </button>
      </div>
    </Dialog>
  );
}

/** "Does this file replace an earlier one?" Empty value: it is a new file. */
export function ReplacesPicker({
  files,
  value,
  disabled,
  onChange,
}: {
  files: RuleFile[];
  value: string;
  disabled: boolean;
  onChange: (docId: string) => void;
}) {
  if (files.length === 0) return null;
  return (
    <label className="mt-3 block text-sm" htmlFor="rules-replaces">
      <span className="font-medium">Does this file replace an earlier one?</span>
      <select
        id="rules-replaces"
        data-testid="rules-replaces"
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        className="mt-1 block min-h-11 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-2 text-sm sm:min-h-0 sm:py-1"
      >
        <option value="">No, it is a new file</option>
        {files.map((f) => (
          <option key={f.doc_id} value={f.doc_id}>
            Yes, it replaces {f.file} (version {f.version})
          </option>
        ))}
      </select>
    </label>
  );
}

/** When a rule starts or stops on a later day, in words. */
export function laterWords(rule: Pick<ProposedRule, "starts_at" | "ends_at">): string {
  if (rule.starts_at) return `Counts from ${dayWords(rule.starts_at)}`;
  if (rule.ends_at) return `Stops counting on ${dayWords(rule.ends_at)}`;
  return "";
}
