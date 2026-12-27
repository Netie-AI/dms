import { useEffect, useRef, useState } from "react";
import {
  answerRuleLine,
  fetchRuleDocument,
  fileHref,
  leftOut,
  notUsedCitations,
  notUsedLine,
  ruleCitations,
  ruleLine,
  type RuleCitationItem,
  type RuleDocumentView,
  type RuleFields,
} from "@/lib/companyRules";
import { useModalFocus } from "@/lib/useModalFocus";

/**
 * DMS_COMPANY_RULES. Beside the figure: "Rule: file, place, “quoted line”".
 * A press opens the file's text at that place, with the line marked, and a link
 * to the original file (a PDF opens at its page). With the flag off the envelope
 * has no `rules` and nothing renders.
 */
export function RuleCitation({
  envelope,
  spaceId,
}: {
  envelope: RuleFields | null | undefined;
  spaceId: string | null | undefined;
}) {
  const rules = ruleCitations(envelope);
  const notUsed = notUsedCitations(envelope);
  const note = typeof envelope?.rules_note === "string" ? envelope.rules_note : "";
  const conflict = envelope?.rules_conflict === true;
  const [open, setOpen] = useState<RuleCitationItem | null>(null);
  if (rules.length === 0 && !note && notUsed.length === 0) return null;
  return (
    <div data-testid="rule-citation" className="mt-3 text-xs text-[var(--color-ink)]">
      {conflict ? (
        <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          Rules that disagree
        </p>
      ) : null}
      {rules.length > 0 ? (
        <ul className="space-y-1">
          {rules.map((rule) => (
            <li key={rule.rule_id || `${rule.doc_id}-${rule.passage}`}>
              <button
                type="button"
                data-testid="rule-citation-open"
                data-rule-id={rule.rule_id}
                onClick={() => setOpen(rule)}
                className="min-h-11 w-full border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-2 text-left text-xs leading-snug text-[var(--color-ink)] hover:border-[var(--color-accent)] focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] sm:min-h-0"
              >
                <span dir="auto">{ruleLine(rule)}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {notUsed.length > 0 ? (
        // The answer named these rules; the query that ran did not apply them.
        <p data-testid="rule-citation-not-used" dir="auto" className="mt-1 text-[var(--color-ink-muted)]">
          {notUsedLine(notUsed)}
        </p>
      ) : null}
      {note ? (
        <p data-testid="rule-citation-none" className="text-[var(--color-ink-muted)]">
          {note}
        </p>
      ) : null}
      {open ? (
        <RuleViewer rule={open} spaceId={spaceId ?? ""} onClose={() => setOpen(null)} />
      ) : null}
    </div>
  );
}

/**
 * DMS_COMPANY_RULES. One line under the figure, outside Details: "Company rule used:
 * <short text>, <file>, <place>", "Company rule sent, not proven to be used: ...", or
 * "No approved company rule was used.". A press opens the full text of each rule
 * named, and from there the file. It wraps at 390 px; each control is 44 px tall
 * there. Flag off: the envelope has no rule fields and nothing renders.
 */
export function RuleUsedLine({
  envelope,
  spaceId,
  initialOpen = false,
}: {
  envelope: (RuleFields & { abstained?: unknown }) | null | undefined;
  spaceId: string | null | undefined;
  initialOpen?: boolean;
}) {
  const line = answerRuleLine(envelope);
  const [expanded, setExpanded] = useState(initialOpen);
  const [open, setOpen] = useState<RuleCitationItem | null>(null);
  if (!line) return null;
  if (line.kind === "none") {
    return (
      <p data-testid="answer-rule-line" data-kind="none" className="mt-2 text-sm text-[var(--color-ink-muted)]">
        {line.text}
      </p>
    );
  }
  return (
    <div data-testid="answer-rule-line" data-kind={line.kind} className="mt-2 text-sm">
      <button
        type="button"
        data-testid="answer-rule-line-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((v) => !v)}
        className="min-h-11 w-full break-words text-left text-[var(--color-ink)] underline decoration-[var(--color-line)] underline-offset-2 hover:decoration-[var(--color-accent)] focus-visible:outline-2 focus-visible:outline-[var(--color-accent)] sm:min-h-0"
      >
        <span dir="auto">{line.text}</span>
      </button>
      {expanded ? (
        <ul data-testid="answer-rule-line-full" className="mt-1 space-y-2 border-l-2 border-[var(--color-line)] pl-3">
          {line.rules.map((rule) => (
            <li key={rule.rule_id || `${rule.doc_id}-${rule.passage}`}>
              <p dir="auto" className="whitespace-pre-wrap break-words text-[var(--color-ink)]">
                {rule.quote}
              </p>
              <button
                type="button"
                data-testid="rule-citation-open"
                onClick={() => setOpen(rule)}
                className="min-h-11 text-xs text-[var(--color-accent)] underline sm:min-h-0"
              >
                {rule.location ? `${rule.file}, ${rule.location}` : rule.file}
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {open ? (
        <RuleViewer rule={open} spaceId={spaceId ?? ""} onClose={() => setOpen(null)} />
      ) : null}
    </div>
  );
}

/**
 * DMS_COMPANY_RULES. Above the figure when approved rules were not sent: "N approved
 * rules were not looked at for this answer." The person may name one; the question
 * is asked again with that rule sent.
 */
export function RulesLeftOut({
  envelope,
  onName,
  initialOpen = false,
}: {
  envelope: RuleFields | null | undefined;
  onName?: (ruleId: string) => void;
  initialOpen?: boolean;
}) {
  const left = leftOut(envelope);
  const [choosing, setChoosing] = useState(initialOpen);
  if (!left) return null;
  return (
    <div
      data-testid="rules-left-out"
      className="mb-2 border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-2 text-sm text-[var(--color-ink)]"
    >
      <p>{left.message}</p>
      {onName && left.rules.length > 0 ? (
        <>
          <button
            type="button"
            data-testid="rules-left-out-name"
            aria-expanded={choosing}
            onClick={() => setChoosing((v) => !v)}
            className="mt-1 min-h-11 text-[var(--color-accent)] underline sm:min-h-0"
          >
            Name a rule for this question
          </button>
          {choosing ? (
            <ul className="mt-1 space-y-1" data-testid="rules-left-out-list">
              {left.rules.map((rule) => (
                <li key={rule.rule_id}>
                  <button
                    type="button"
                    data-testid="rules-left-out-pick"
                    data-rule-id={rule.rule_id}
                    onClick={() => onName(rule.rule_id)}
                    className="min-h-11 w-full break-words border border-[var(--color-line)] bg-[var(--color-panel)] px-2 py-1 text-left hover:border-[var(--color-accent)] sm:min-h-0"
                  >
                    <span dir="auto">
                      Ask again with “{rule.short}” ({rule.location ? `${rule.file}, ${rule.location}` : rule.file})
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

type Load =
  | { state: "loading" }
  | { state: "ready"; doc: RuleDocumentView }
  | { state: "failed"; error: string };

function reducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
    : true;
}

/** The file's text in order, opened at the cited passage. */
export function RuleViewer({
  rule,
  spaceId,
  onClose,
  initial,
}: {
  rule: RuleCitationItem;
  spaceId: string;
  onClose: () => void;
  /** Tests pass the loaded file; the app loads it. */
  initial?: Load;
}) {
  const [load, setLoad] = useState<Load>(initial ?? { state: "loading" });
  const box = useRef<HTMLDivElement | null>(null);
  const cited = useRef<HTMLLIElement | null>(null);
  useModalFocus(true, box, onClose, '[data-testid="rule-citation-open"]');

  useEffect(() => {
    if (initial) return;
    if (!spaceId) {
      setLoad({ state: "failed", error: "Pick a Space first, then open the rule again." });
      return;
    }
    const ctrl = new AbortController();
    fetchRuleDocument(rule.doc_id, spaceId, ctrl.signal)
      .then((res) =>
        setLoad(res.ok ? { state: "ready", doc: res.value } : { state: "failed", error: res.error }),
      )
      .catch(() => undefined);
    return () => ctrl.abort();
  }, [rule.doc_id, spaceId, initial]);

  useEffect(() => {
    if (load.state !== "ready") return;
    cited.current?.scrollIntoView({ block: "center", behavior: reducedMotion() ? "auto" : "smooth" });
  }, [load]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" onClick={onClose}>
      <div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-labelledby="rule-viewer-title"
        data-testid="rule-viewer"
        onClick={(e) => e.stopPropagation()}
        className="flex max-h-[85vh] w-full max-w-3xl flex-col border border-[var(--color-line)] bg-[var(--color-surface)]"
      >
        <div className="flex items-start justify-between gap-3 border-b border-[var(--color-line)] px-4 py-3">
          <div>
            <h2 id="rule-viewer-title" className="text-sm font-semibold text-[var(--color-ink)]" dir="auto">
              {rule.file}
            </h2>
            <p className="text-xs text-[var(--color-ink-muted)]" dir="auto">
              {rule.location}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="min-h-11 min-w-11 border border-[var(--color-line)] px-3 text-sm sm:min-h-0"
          >
            Close
          </button>
        </div>
        <div className="overflow-y-auto px-4 py-3 text-sm text-[var(--color-ink)]">
          {load.state === "loading" ? (
            <p data-testid="rule-viewer-loading" role="status">
              Opening {rule.file}
            </p>
          ) : null}
          {load.state === "failed" ? (
            <p data-testid="rule-viewer-error" role="alert" className="text-[var(--color-danger)]">
              {load.error}
            </p>
          ) : null}
          {load.state === "ready" ? (
            <>
              {!load.doc.current ? (
                <p className="mb-2 text-xs text-[var(--color-ink-muted)]">
                  This is version {load.doc.version}. A newer version of the file has been uploaded.
                </p>
              ) : null}
              <ol className="space-y-2" data-testid="rule-viewer-passages">
                {load.doc.passages.map((p) => {
                  const here = p.passage === rule.passage;
                  return (
                    <li
                      key={p.passage}
                      ref={here ? cited : undefined}
                      data-cited={here ? "true" : undefined}
                      aria-current={here ? "true" : undefined}
                      className={here ? "border-l-2 border-[var(--color-accent)] pl-2" : "pl-2.5"}
                    >
                      <p className="text-[11px] text-[var(--color-ink-muted)]">{p.location}</p>
                      <p dir="auto" className="whitespace-pre-wrap">
                        {here ? <Marked text={p.text} quote={rule.quote} /> : p.text}
                      </p>
                    </li>
                  );
                })}
              </ol>
            </>
          ) : null}
        </div>
        <div className="border-t border-[var(--color-line)] px-4 py-3">
          <a
            href={fileHref(rule)}
            target="_blank"
            rel="noopener noreferrer"
            data-testid="rule-viewer-original"
            className="text-sm text-[var(--color-accent)] underline"
          >
            Open the original file{rule.page ? ` at page ${rule.page}` : ""}
          </a>
        </div>
      </div>
    </div>
  );
}

/** The passage with the quoted line marked. Spacing in the file may differ from the quote. */
function Marked({ text, quote }: { text: string; quote: string }) {
  const at = text.indexOf(quote);
  if (at < 0) return <mark>{text}</mark>;
  return (
    <>
      {text.slice(0, at)}
      <mark>{quote}</mark>
      {text.slice(at + quote.length)}
    </>
  );
}
