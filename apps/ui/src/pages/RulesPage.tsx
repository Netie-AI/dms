import { useCallback, useEffect, useState } from "react";
import { useApp } from "@/context/AppContext";
import {
  approveWithChoice,
  changeRule,
  listRules,
  pagesWithoutText,
  reviseRule,
  ruleConflict,
  STATUS_WORDS,
  uploadRuleDocument,
  type ProposedRule,
  type Refusal,
  type RuleConflictDetail,
  type RuleFile,
} from "@/lib/companyRules";
import { ConflictChoice, laterWords, PagesChoice, ReplacesPicker } from "@/pages/RuleChoices";

/**
 * DMS_COMPANY_RULES. A steward uploads the company's Word and PDF files, then
 * approves each proposed rule: file, place, and the quoted line. Only approved
 * rules reach answers. The route exists only while the flag is the digit 1.
 */
export function RulesPage() {
  const { activeSpaceId, role } = useApp();
  const [rules, setRules] = useState<ProposedRule[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [files, setFiles] = useState<RuleFile[]>([]);
  const [replaces, setReplaces] = useState("");
  const [conflict, setConflict] = useState<RuleConflictDetail | null>(null);
  const [pages, setPages] = useState<{ file: File; sentence: string } | null>(null);

  const load = useCallback(
    async (offset = 0) => {
      if (!activeSpaceId) return;
      setLoading(true);
      const res = await listRules(activeSpaceId, offset);
      setLoading(false);
      if (!res.ok) {
        setError(res.error);
        return;
      }
      setError("");
      setTotal(res.value.total);
      setFiles(res.value.files ?? []);
      setRules((before) => (offset === 0 ? res.value.rules : [...before, ...res.value.rules]));
    },
    [activeSpaceId],
  );

  useEffect(() => {
    void load(0);
  }, [load]);

  if (!activeSpaceId) {
    return (
      <section className="mx-auto max-w-3xl px-4 py-6">
        <h1 className="text-lg font-semibold">Company rules</h1>
        <p className="mt-2 text-sm">Pick a Space first. Rules belong to one Space.</p>
      </section>
    );
  }

  const upload = async (file: File | undefined, pagesLeftOut = false) => {
    if (!file) return;
    setBusy(true);
    setNotice("");
    setError("");
    setPages(null);
    const res = await uploadRuleDocument(activeSpaceId, file, {
      replaces: replaces || undefined,
      pagesLeftOut,
    });
    setBusy(false);
    if (!res.ok) {
      if (pagesWithoutText(res)) {
        setPages({ file, sentence: res.error });
        return;
      }
      setError(res.error);
      return;
    }
    setNotice(res.value.message);
    setReplaces("");
    await load(0);
  };

  const act = async (run: () => Promise<{ ok: true } | Refusal>) => {
    setBusy(true);
    setError("");
    const res = await run();
    setBusy(false);
    if (!res.ok) {
      const asked = ruleConflict(res);
      if (asked) {
        setConflict(asked);
        return;
      }
      setError(res.error);
      return;
    }
    setConflict(null);
    await load(0);
  };

  return (
    <section className="mx-auto max-w-3xl px-4 py-6" data-testid="rules-page">
      <h1 className="text-lg font-semibold text-[var(--color-ink)]">Company rules</h1>
      <p className="mt-1 text-sm text-[var(--color-ink-muted)]">
        Upload the Word or PDF files that hold your company's rules. Approve each rule before
        answers can use it.
      </p>
      {role !== "steward" && role !== "admin" ? (
        <p className="mt-3 text-sm">Only a steward can upload or approve rules.</p>
      ) : (
        <>
        <ReplacesPicker files={files} value={replaces} disabled={busy} onChange={setReplaces} />
        <label className="mt-4 block text-sm">
          <span className="font-medium">Add a file (PDF or .docx)</span>
          <input
            type="file"
            accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            disabled={busy}
            data-testid="rules-upload"
            onChange={(e) => {
              void upload(e.target.files?.[0]);
              e.target.value = "";
            }}
            className="mt-1 block w-full text-sm"
          />
        </label>
        </>
      )}
      {conflict ? (
        <ConflictChoice
          conflict={conflict}
          busy={busy}
          onClose={() => setConflict(null)}
          onChoose={(resolve, starts) =>
            void act(() => approveWithChoice(conflict.newRule.rule_id, resolve, starts, conflict))
          }
        />
      ) : null}
      {pages ? (
        <PagesChoice
          sentence={pages.sentence}
          busy={busy}
          onClose={() => setPages(null)}
          onLeaveOut={() => void upload(pages.file, true)}
        />
      ) : null}
      <div aria-live="polite" className="mt-3 text-sm">
        {busy ? <p role="status">Working on it</p> : null}
        {notice ? <p data-testid="rules-notice">{notice}</p> : null}
        {error ? (
          <p data-testid="rules-error" role="alert" className="text-[var(--color-danger)]">
            {error}
          </p>
        ) : null}
      </div>
      {loading && rules.length === 0 ? <p className="mt-4 text-sm">Loading the rules</p> : null}
      {!loading && rules.length === 0 && !error ? (
        <p className="mt-4 text-sm" data-testid="rules-empty">
          No rules yet. Upload a file to propose some.
        </p>
      ) : null}
      <ul className="mt-4 space-y-3">
        {rules.map((rule) => (
          <RuleRow
            key={rule.rule_id}
            rule={rule}
            busy={busy}
            canChange={role === "steward" || role === "admin"}
            onApprove={() => void act(() => changeRule(rule.rule_id, "approve"))}
            onWithdraw={() => void act(() => changeRule(rule.rule_id, "withdraw"))}
            onRevise={(quote) => void act(() => reviseRule(rule.rule_id, quote))}
          />
        ))}
      </ul>
      {rules.length < total ? (
        <div className="mt-3 text-sm">
          <p>
            Showing {rules.length} of {total}
          </p>
          <button
            type="button"
            disabled={busy || loading}
            onClick={() => void load(rules.length)}
            className="mt-1 min-h-11 border border-[var(--color-line)] px-3 sm:min-h-0 sm:py-1"
          >
            Show more
          </button>
        </div>
      ) : null}
    </section>
  );
}

/** One rule: where it is, the quoted line, and the steward's choices. */
export function RuleRow({
  rule,
  busy,
  canChange,
  onApprove,
  onWithdraw,
  onRevise,
}: {
  rule: ProposedRule;
  busy: boolean;
  canChange: boolean;
  onApprove: () => void;
  onWithdraw: () => void;
  onRevise: (quote: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(rule.quote);
  const button =
    "min-h-11 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-sm hover:border-[var(--color-accent)] sm:min-h-0 sm:py-1";
  return (
    <li data-testid="rule-row" className="border border-[var(--color-line)] px-3 py-3">
      <p className="text-xs text-[var(--color-ink-muted)]" dir="auto">
        {rule.file}
        {rule.file_version ? ` (version ${rule.file_version})` : ""}, {rule.location}
      </p>
      {rule.before ? (
        <p dir="auto" data-testid="rule-before" className="mt-1 text-xs text-[var(--color-ink-muted)]">
          Before: {rule.before}
        </p>
      ) : null}
      <blockquote dir="auto" className="mt-1 text-sm text-[var(--color-ink)]">
        “{rule.quote}”
      </blockquote>
      {rule.after ? (
        <p dir="auto" data-testid="rule-after" className="mt-1 text-xs text-[var(--color-ink-muted)]">
          After: {rule.after}
        </p>
      ) : null}
      <p className="mt-1 text-xs" data-testid="rule-status">
        {STATUS_WORDS[rule.status] ?? rule.status}
        {rule.status === "approved" && rule.approved_by ? ` by ${rule.approved_by}` : ""}
        {laterWords(rule) ? `. ${laterWords(rule)}` : ""}
      </p>
      {rule.status === "proposed" && rule.not_compared ? (
        <p data-testid="rule-not-compared" className="mt-1 text-xs text-[var(--color-danger)]">
          {rule.not_compared}
        </p>
      ) : null}
      {canChange ? (
        <div className="mt-2 flex flex-wrap gap-2">
          {rule.status === "proposed" ? (
            <button type="button" disabled={busy} onClick={onApprove} className={button}>
              Approve
            </button>
          ) : null}
          {rule.status === "approved" ? (
            <button type="button" disabled={busy} onClick={() => setEditing((v) => !v)} className={button}>
              Change the wording
            </button>
          ) : null}
          {rule.status === "approved" || rule.status === "proposed" ? (
            <button type="button" disabled={busy} onClick={onWithdraw} className={button}>
              Withdraw
            </button>
          ) : null}
        </div>
      ) : null}
      {editing ? (
        <form
          className="mt-2"
          onSubmit={(e) => {
            e.preventDefault();
            setEditing(false);
            onRevise(draft);
          }}
        >
          <label className="block text-xs" htmlFor={`rule-quote-${rule.rule_id}`}>
            Copy the new line word for word from the file
          </label>
          <textarea
            id={`rule-quote-${rule.rule_id}`}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            rows={3}
            className="mt-1 w-full border border-[var(--color-line)] p-2 text-sm"
          />
          <button type="submit" disabled={busy || draft.trim().length < 3} className={`${button} mt-1`}>
            Propose this wording
          </button>
        </form>
      ) : null}
    </li>
  );
}
