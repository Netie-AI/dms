import { Fragment, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Badge, ConfidenceBadge } from "@/components/Badge";
import { AnswerRowsTable } from "@/components/AnswerRowsTable";
import { AbstainNote, AnswerDetails } from "@/components/answerStamp";
import { SimpleChart } from "@/components/SimpleChart";
import { AccessCard } from "@/components/AccessCard";
import { ClarifyCard, clarifyPickBody } from "@/components/studio/ClarifyCard";
import {
  isAbstain,
  namedAbstainReason,
  readAccess,
  readClarify,
  serverSpaceIds,
  switchableSpaces,
} from "@/components/studio/abstainReason";
import { CreateDocsPanel, seedFromEnvelope, type CreateDocsSeed } from "@/components/studio/CreateDocsPanel";
import { ResultView } from "@/components/studio/ResultView";
import { SellAnswerCard } from "@/components/studio/SellAnswerCard";
import { NotConfirmedCard, OntologyUsedNote } from "@/components/onto/OntologyAnswer";
import { useApp } from "@/context/AppContext";
import {
  auditReceiptLines,
  checkAnswerTotals,
  shareEnvelopePayload,
} from "@/lib/answerDelivery";
import { ceoSafeHref } from "@/lib/productMode";
import {
  biCopyText,
  biPanelHeadline,
  biStub,
  type BiExportResponse,
  type BiTarget,
} from "@/lib/biExport";
import { COPILOT_PROMPTS, copilotClipboard, copyText } from "@/lib/copilotPrompts";
import { describeApiError, postAskConfirm, postClarifyPick } from "@/lib/api";
import { downloadDocx, downloadPptx, downloadXlsx } from "@/lib/officeExport";
import {
  csvDownloadName,
  isSummaryExport,
  rowsToCsv,
  xlsxDownloadName,
} from "@/lib/rowsToCsv";
import { plainReceiptWhy, plainShownReason, visibleReason } from "@/lib/reasonCopy";
import { splitInsights } from "@/lib/splitInsights";
import { answerAddress, crewBase, crewJobHref } from "@/lib/crewJob";
import type { AnswerEnvelope, BadgeKind, ClarifyReading, GrantedSpace } from "@/lib/types";
import { useIsLg } from "@/lib/viewport";

const EXCLUSION_YES_RE = /^Yes — exclude\b/i;
const EXCLUSION_NO_RE = /^No — show\b|without excluding/i;

/** Decline chips must not re-send "without excluding" — Cortex parses EXCLUDING as a SKU. */
function resolveExclusionNoChip(q: string): string {
  const m = q.match(
    /^(?:No\s*[—-]\s*)?(?:Show\s+)?(?:top\s+(\d+)\b|.*?\btop\s+(\d+)\b).*without\s+exclud/i,
  );
  if (m) {
    const n = m[1] || m[2] || "5";
    return `Top ${n} selling SKUs by revenue`;
  }
  return q.replace(/\bwithout\s+exclud(?:e|ing|ed|sion)\b/gi, "").replace(/\s+/g, " ").trim();
}

/**
 * Usability rule 4 — four clicks to bedrock, progressive disclosure. The badge is
 * the first click, and it has to say what it actually means in the user's words:
 * who wrote this SQL, and how much of it a model touched.
 */
const LAYER_COPY: Record<BadgeKind, { headline: string; detail: string }> = {
  L0_CERTIFIED: {
    headline: "A human wrote this query, and it was reviewed.",
    detail:
      "The question matched the certified library exactly. No model chose the SQL — it was picked by name.",
  },
  L1_GOVERNED_METRIC: {
    headline: "A governed metric answered this.",
    detail:
      "The question routed to a metric in the semantic layer. A model only chose which metric and filled its slots; the SQL was compiled from the metric definition and re-checked before running.",
  },
  L2_VALIDATED: {
    headline: "This SQL was generated, then checked.",
    detail:
      "No governed metric matched, so the query was generated against the retrieved schema, parsed, EXPLAINed and validated before it ran. Read the sources before acting on it.",
  },
  L2_ANOMALOUS: {
    headline: "Generated, and the result looks unusual.",
    detail:
      "The query passed validation but the result is out of line with history. Verify against the sources before acting on it.",
  },
  AI_SQL_RAN: {
    headline: "The model wrote this SQL. It ran. It was not checked.",
    detail:
      "This is the plain path. The query ran on granted tables and the figures are in the rows. Cortex did not validate it, so read the rows before acting on it.",
  },
  ABSTAIN: {
    headline: "No answer, on purpose.",
    detail:
      "Nothing here could be proved, so the engine declined rather than guessing. A wrong number with a confident badge is the failure this avoids.",
  },
};

/** A document answer carries the amber L2 chip, but no SQL ran: say what did. */
const DOCUMENT_LAYER_COPY = {
  headline: "Answered from this Space's documents.",
  detail:
    "No query ran. The answer quotes the documents listed under Sources. It is not governed data, so read the cited passage before acting on it.",
};

export function layerCopy(envelope: AnswerEnvelope): { headline: string; detail: string } {
  if (envelope.route === "document" && !envelope.abstained) return DOCUMENT_LAYER_COPY;
  return LAYER_COPY[envelope.badge];
}

/** Tokenize answer text so each values[].id becomes a button — no regex over prose. */
function renderWithValues(
  text: string,
  values: AnswerEnvelope["values"],
  onValue: (id: string) => void,
): ReactNode[] {
  const parts: ReactNode[] = [];
  let remaining = text;
  const sorted = [...values].sort(
    (a, b) => String(b.value).length - String(a.value).length,
  );

  for (const v of sorted) {
    const formatted = new Intl.NumberFormat("en-MY", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(v.value);
    const candidates = [`RM ${formatted}`, formatted, String(v.value)];
    let hit: string | null = null;
    let idx = -1;
    for (const c of candidates) {
      const i = remaining.indexOf(c);
      if (i >= 0) {
        hit = c;
        idx = i;
        break;
      }
    }
    if (hit == null || idx < 0) continue;
    if (idx > 0) parts.push(remaining.slice(0, idx));
    parts.push(
      <button
        key={v.id}
        type="button"
        onClick={() => onValue(v.id)}
        className="tap-pad mx-0.5 inline border-b-2 border-[var(--color-accent)] font-semibold text-[var(--color-accent)] hover:bg-[var(--color-accent-soft)]"
      >
        {hit}
      </button>,
    );
    remaining = remaining.slice(idx + hit.length);
  }
  if (remaining) parts.push(remaining);
  return parts.length ? parts : [text];
}

function reconfirmCard(envelope: AnswerEnvelope): {
  token: string;
  reason: string;
  suggestion: string;
  definition: string;
} | null {
  const offer = envelope.reconfirm;
  if (offer == null || typeof offer.token !== "string" || offer.token.length === 0) return null;
  const suggestion =
    typeof offer.suggested_question === "string" ? offer.suggested_question.trim() : "";
  const definition = typeof offer.definition === "string" ? offer.definition.trim() : "";
  if (!suggestion && !definition) return null;
  const reasonText = typeof offer.reason_text === "string" ? offer.reason_text.trim() : "";
  return {
    token: offer.token,
    reason: visibleReason(reasonText, offer.reason_code),
    suggestion,
    definition,
  };
}

/**
 * Below lg the tools are one swipeable row of chips. A row that scrolls says so: while
 * more chips are off to the right, `data-more` is set and index.css fades the right
 * edge (a mask, so it draws no element, hides no chip and takes no tap).
 */
function ToolsStrip({ children }: { children: ReactNode }) {
  const strip = useRef<HTMLDivElement>(null);
  const [more, setMore] = useState(false);
  // Every render: a chip can come or go (the Share note changes its width).
  useEffect(() => {
    const el = strip.current;
    if (!el) return;
    const measure = () => setMore(el.scrollWidth - el.clientWidth - el.scrollLeft > 1);
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    ro?.observe(el);
    for (const chip of el.children) ro?.observe(chip);
    return () => {
      el.removeEventListener("scroll", measure);
      ro?.disconnect();
    };
  });
  return (
    <div
      ref={strip}
      role="group"
      aria-label="Answer tools"
      data-testid="answer-actions"
      data-more={more ? "true" : "false"}
      className="-mx-4 mt-4 flex gap-2 overflow-x-auto px-4 pb-1"
    >
      {children}
    </div>
  );
}

/** One row of equal boxes, so a button and a link in it look the same. */
const DESK_TOOLS =
  "mt-4 flex flex-wrap gap-2 [&>*]:inline-flex [&>*]:min-h-8 [&>*]:items-center [&>*]:border [&>*]:border-[var(--color-line)] [&>*]:px-3";

export function AnswerMessage({
  envelope,
  question,
  seeds,
}: {
  envelope: AnswerEnvelope;
  question?: string;
  seeds?: CreateDocsSeed[];
}) {
  const {
    selectValue,
    setSourcePanelOpen,
    ask,
    suggestions,
    productMode,
    role,
    activeSpaceId,
    setActiveSpaceId,
    sessionId,
    spaces,
    spacesFromApi,
  } = useApp();
  const isLg = useIsLg();
  const [follow, setFollow] = useState<AnswerEnvelope | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [showSql, setShowSql] = useState(false);
  const [showLayer, setShowLayer] = useState(false);
  const [showCopilot, setShowCopilot] = useState(false);
  const [showMore, setShowMore] = useState(false);
  const moreId = useId();
  const [drillRows, setDrillRows] = useState<Record<string, unknown>[] | null>(null);
  const [drillErr, setDrillErr] = useState<string | null>(null);
  const [drillBusy, setDrillBusy] = useState(false);
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);
  const [shareNote, setShareNote] = useState<string | null>(null);
  const [exportErr, setExportErr] = useState<string | null>(null);
  const [showApp, setShowApp] = useState(false);
  const [biPanel, setBiPanel] = useState<BiExportResponse | null>(null);
  const [biFocus, setBiFocus] = useState<BiTarget | null>(null);
  const [biNote, setBiNote] = useState<string | null>(null);
  const [checkNote, setCheckNote] = useState<string | null>(null);
  const [confirmLeft, setConfirmLeft] = useState<number | null>(null);
  const [cardBusy, setCardBusy] = useState(false);
  const [cardError, setCardError] = useState<string | null>(null);
  const confirmFired = useRef(false);
  useEffect(() => {
    setFollow(null);
    setConfirmError(null);
    setCardError(null);
    setCardBusy(false);
  }, [envelope]);

  const rows = envelope.rows ?? [];
  const { prose, insights } = splitInsights(envelope.text);
  const receipt = auditReceiptLines(envelope);

  async function fetchDrillRows(): Promise<Record<string, unknown>[] | null> {
    const token = envelope.drillthrough_token;
    if (!token) return null;
    const res = await fetch("/api/v1/chat/drillthrough", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    });
    if (!res.ok) return null;
    const body = (await res.json()) as { rows?: Record<string, unknown>[] };
    return body.rows?.length ? body.rows : null;
  }
  const chipSuggestions =
    envelope.suggestions?.length ? envelope.suggestions : suggestions;
  const yesChip = chipSuggestions.find((q) => EXCLUSION_YES_RE.test(q));
  const noChip = chipSuggestions.find((q) => EXCLUSION_NO_RE.test(q));
  const isExclusionConfirm = Boolean(yesChip && noChip && envelope.badge === "ABSTAIN");

  useEffect(() => {
    confirmFired.current = false;
    if (!isExclusionConfirm || !noChip) {
      setConfirmLeft(null);
      return;
    }
    setConfirmLeft(5);
    const tick = window.setInterval(() => {
      setConfirmLeft((n) => {
        if (n == null) return n;
        if (n <= 1) {
          window.clearInterval(tick);
          if (!confirmFired.current) {
            confirmFired.current = true;
            void ask(resolveExclusionNoChip(noChip));
          }
          return 0;
        }
        return n - 1;
      });
    }, 1000);
    return () => window.clearInterval(tick);
  }, [ask, envelope.answer_id, isExclusionConfirm, noChip]);

  async function rowsForExport(): Promise<Record<string, unknown>[]> {
    let exportRows = drillRows ?? rows;
    if (
      envelope.drillthrough_token &&
      !drillRows &&
      exportRows.length > 0 &&
      isSummaryExport(exportRows)
    ) {
      const detail = await fetchDrillRows();
      if (detail) exportRows = detail;
    }
    return exportRows;
  }

  async function downloadRowsCsv() {
    const exportRows = await rowsForExport();
    if (!exportRows.length) return;
    const blob = new Blob([rowsToCsv(exportRows)], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = csvDownloadName(envelope.answer_id);
    a.click();
    URL.revokeObjectURL(url);
  }

  async function downloadRowsXlsx() {
    setExportErr(null);
    const exportRows = await rowsForExport();
    if (!exportRows.length) {
      setExportErr("This answer has no rows to export.");
      return;
    }
    const res = await fetch("/api/v1/chat/export.xlsx", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        envelope: { ...envelope, rows: exportRows },
      }),
    });
    if (!res.ok) {
      downloadXlsx(exportRows, xlsxDownloadName(envelope.answer_id));
      setExportErr(`${describeApiError(await res.text())} Saved the rows on screen instead.`);
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = xlsxDownloadName(envelope.answer_id);
    a.click();
    URL.revokeObjectURL(url);
  }

  async function loadBi(target: BiTarget) {
    setExportErr(null);
    setBiNote(null);
    const exportRows = await rowsForExport();
    const res = await fetch("/api/v1/chat/export.bi", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        envelope: { ...envelope, rows: exportRows },
        target,
      }),
    });
    if (!res.ok) {
      setExportErr(await res.text());
      setBiPanel(null);
      setBiFocus(null);
      return;
    }
    const body = (await res.json()) as BiExportResponse;
    setBiPanel(body);
    setBiFocus(target);
  }

  function downloadBiStub(target: BiTarget) {
    if (!biPanel) return;
    const stub = biStub(biPanel, target);
    if (!stub) return;
    const blob = new Blob([biCopyText(stub)], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = stub.filename;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function runDrillthrough() {
    const token = envelope.drillthrough_token;
    if (!token) return;
    setDrillBusy(true);
    setDrillErr(null);
    try {
      const res = await fetch("/api/v1/chat/drillthrough", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!res.ok) {
        setDrillErr(await res.text());
        setDrillRows(null);
        return;
      }
      const body = (await res.json()) as { rows?: Record<string, unknown>[] };
      setDrillRows(body.rows ?? []);
      setSourcePanelOpen(true);
    } catch (e) {
      setDrillErr(String(e));
    } finally {
      setDrillBusy(false);
    }
  }

  const offer = reconfirmCard(envelope);
  const clarify = readClarify(envelope);
  const access = readAccess(envelope);
  // One sentence is shown once: the clarify card's question, else the answer text, else the note.
  const asked = clarify?.question.trim();
  const note = plainShownReason(namedAbstainReason(envelope));
  const noteRepeats = note === asked || note === prose.trim();

  async function pickReading(reading: ClarifyReading) {
    if (!clarify || cardBusy) return;
    setCardBusy(true);
    setCardError(null);
    try {
      const next = await postClarifyPick(
        clarifyPickBody(clarify, reading, {
          question,
          space_id: activeSpaceId,
          session_id: sessionId,
        }),
      );
      setFollow(next);
    } catch {
      setCardError("The reading did not run.");
    } finally {
      setCardBusy(false);
    }
  }

  const memberIds = serverSpaceIds(spaces, spacesFromApi);

  function switchSpace(space: GrantedSpace) {
    if (!switchableSpaces([space], memberIds).length) return;
    setActiveSpaceId(space.id);
    const asked = (question ?? "").trim();
    if (asked) void ask(asked);
  }

  async function choose(yes: boolean) {
    if (!offer) return;
    setConfirming(true);
    setConfirmError(null);
    try {
      const next = await postAskConfirm({ token: offer.token, yes });
      setFollow(next);
    } catch (err) {
      setConfirmError(err instanceof Error ? err.message : "confirm failed");
    } finally {
      setConfirming(false);
    }
  }

  if (follow) {
    return <AnswerMessage envelope={follow} question={question} seeds={seeds} />;
  }

  if (envelope.sell_profile === true) {
    return (
      <article
        data-testid="sell-answer-message"
        className="border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-4 py-4"
      >
        <SellAnswerCard
          envelope={envelope}
          busy={cardBusy}
          error={cardError}
          onPick={(reading) => {
            void pickReading(reading);
          }}
        />
      </article>
    );
  }

  // An abstained answer has no rows and no executed SQL. The tools that act on rows or SQL
  // (the downloads, the BI stubs, Check accuracy, a SQL view with no SQL, a sources panel
  // with no sources) have nothing to act on there, so they are left out at every width.
  const bare = isAbstain(envelope) && rows.length === 0;
  const hasSql = Boolean(envelope.sql_used);
  const hasSources = (envelope.contributing_sources?.length ?? 0) > 0;
  // Crew issue #13: open Netie Crew with this question and this answer's address. No setting, no button.
  const jobHref = crewJobHref(
    crewBase(),
    question ?? "",
    answerAddress(typeof window === "undefined" ? "" : window.location.origin, envelope.audit_id) ?? "",
  );

  // Each block is built once and placed once. DOM order is the order a person reads and
  // tabs in, so a phone places the blocks where they are drawn: below lg there is no CSS
  // `order` anywhere in an answer (WCAG 1.3.2, 2.4.3). At every width the answer comes
  // before its tools.
  const badgeBits = (
    <>
    <button
      type="button"
      onClick={() => setShowLayer((s) => !s)}
      aria-expanded={showLayer}
      title="What does this badge mean?"
      className="inline-flex cursor-pointer items-center"
    >
      <Badge kind={envelope.badge} />
    </button>
    {envelope.confidence?.label ? (
      <ConfidenceBadge
        label={envelope.confidence.label}
        measured={envelope.confidence.measured}
      />
    ) : null}
    {(envelope.demo_fallback_used || envelope.ask_mode === "demo") && (
      <span className="border border-[var(--color-warn)]/50 bg-[var(--color-warn-soft)] px-1.5 py-0.5 text-xs font-semibold uppercase tracking-wide text-[var(--color-warn)]">
        {envelope.demo_fallback_used ? "fallback → demo" : "demo"}
      </span>
    )}
    </>
  );
  const tools = {
    sql: (!bare || hasSql) && (
      <button
        type="button"
        onClick={() => setShowSql((s) => !s)}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        View SQL
      </button>
    ),
    csv: rows.length > 0 && (
      <button
        type="button"
        onClick={() => void downloadRowsCsv()}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Download CSV
      </button>
    ),
    excel: envelope.answer_id && !bare && (
      <button
        type="button"
        onClick={() => void downloadRowsXlsx()}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Download Excel
      </button>
    ),
    word: !bare && (
      <button
        type="button"
        data-testid="answer-word"
        onClick={() => downloadDocx(envelope)}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Download Word
      </button>
    ),
    slides: !bare && (
      <button
        type="button"
        data-testid="answer-slides"
        onClick={() => downloadPptx(envelope)}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Download slides
      </button>
    ),
    chart: !bare && (
      <button
        type="button"
        data-testid="answer-chart-button"
        onClick={(event) => {
          const chart = event.currentTarget.closest("article")?.querySelector("[data-answer-chart]");
          if (chart instanceof HTMLElement) chart.scrollIntoView({ block: "nearest" });
          else setExportErr("No chart. This answer has no rows to plot.");
        }}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Chart
      </button>
    ),
    insights: !bare && (
      <button
        type="button"
        data-testid="answer-insights-button"
        onClick={(event) => {
          const block = event.currentTarget.closest("article")?.querySelector("[data-answer-insights]");
          if (block instanceof HTMLElement) block.scrollIntoView({ block: "nearest" });
          else setExportErr("No insights on this answer.");
        }}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Insights
      </button>
    ),
    app: !bare && (
      <button
        type="button"
        data-testid="answer-create-app"
        onClick={() => setShowApp((open) => !open)}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Create app
      </button>
    ),
    powerbi: envelope.answer_id && !bare && (
      <button
        type="button"
        onClick={() => void loadBi("powerbi")}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Power BI
      </button>
    ),
    superset: envelope.answer_id && !bare && (
      <button
        type="button"
        onClick={() => void loadBi("superset")}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Superset
      </button>
    ),
    job: jobHref && (
      <a
        href={jobHref}
        target="_blank"
        rel="noopener noreferrer"
        data-testid="answer-make-job"
        title="Opens Netie Crew with this question"
        className="inline-flex min-h-8 items-center text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Make it a job
      </a>
    ),
    share: (
      <button
        type="button"
        onClick={() => {
          void copyText(shareEnvelopePayload(envelope)).then((ok) => {
            setShareNote(ok ? "Answer copied" : "Copy failed");
            window.setTimeout(() => setShareNote(null), 1600);
          });
        }}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        {shareNote ?? "Share answer"}
      </button>
    ),
    check: !bare && (
      <button
        type="button"
        onClick={() => {
          const r = checkAnswerTotals(envelope);
          setCheckNote(r.message);
        }}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Check accuracy
      </button>
    ),
    trust: (
      <Link
        to="/trust"
        className="inline-flex min-h-8 items-center text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Trust runs
      </Link>
    ),
    copilot: rows.length > 0 && (
      <button
        type="button"
        onClick={() => setShowCopilot((s) => !s)}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Copilot prompts
      </button>
    ),
    why: envelope.drillthrough_token && (
      <button
        type="button"
        // aria-disabled, not disabled: a disabled button drops focus, and this one opens the Sources
        // sheet, which must hand focus back to it on close.
        aria-disabled={drillBusy || undefined}
        onClick={() => {
          if (!drillBusy) void runDrillthrough();
        }}
        className="text-sm text-[var(--color-accent)] underline-offset-2 hover:underline aria-disabled:opacity-50"
      >
        {drillBusy ? "Drilling…" : "Show me why"}
      </button>
    ),
    sources: !envelope.drillthrough_token && (!bare || hasSources) && (
      <button
        type="button"
        onClick={() => setSourcePanelOpen(true)}
        className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
      >
        Sources
      </button>
    ),
    audit: envelope.audit_id && (
      <a
        href={ceoSafeHref(productMode, "/audit")}
        className="inline-flex min-h-8 items-center text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
        title={envelope.audit_id}
      >
        Audit log
      </a>
    ),
  };
  // Phone: every tool in one swipeable strip. lg: four tools and More, which opens the others in place.
  const phoneTools = Object.entries(tools).map(([name, tool]) => <Fragment key={name}>{tool}</Fragment>);
  const { excel, chart, sql, job, share, trust, sources, audit, ...others } = tools;
  const deskTools = bare ? (
    <div role="group" aria-label="Answer tools" data-testid="answer-actions" className={DESK_TOOLS}>
      {sql}
      {job}
      {share}
      {trust}
      {sources}
      {audit}
    </div>
  ) : (
    <>
      <div role="group" aria-label="Answer tools" data-testid="answer-actions" className={DESK_TOOLS}>
        {excel}
        {chart}
        {sql}
        {job}
        {share}
        <button
          type="button"
          data-testid="answer-more"
          aria-label="More tools"
          aria-expanded={showMore}
          aria-controls={moreId}
          onClick={() => setShowMore((open) => !open)}
          className="text-sm text-[var(--color-ink-muted)] underline-offset-2 hover:underline"
        >
          More
        </button>
      </div>
      <div
        id={moreId}
        role="group"
        aria-label="More answer tools"
        data-testid="answer-more-tools"
        hidden={!showMore}
        className={showMore ? DESK_TOOLS : undefined}
      >
        {Object.entries(others).map(([name, tool]) => (
          <Fragment key={name}>{tool}</Fragment>
        ))}
        {trust}
        {sources}
        {audit}
      </div>
    </>
  );
  const ontoBits = (
    <>
      <OntologyUsedNote used={envelope.ontology_used} />
      <NotConfirmedCard need={envelope.not_confirmed} spaceId={activeSpaceId} />
    </>
  );
  const abstainNote = (
    <>
      {noteRepeats ? null : <AbstainNote envelope={envelope} />}
      {clarify ? (
        <ClarifyCard block={clarify} busy={cardBusy} error={cardError} onPick={pickReading} />
      ) : null}
      {access ? (
        <AccessCard
          access={access}
          busy={cardBusy}
          serverSpaceIds={memberIds}
          onSwitch={switchSpace}
          onFollow={setFollow}
        />
      ) : null}
    </>
  );
  const layerPanel = (
    <>
    {showLayer && (
      <div className="mb-3 border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-2.5">
        <p className="text-sm font-medium text-[var(--color-ink)]">
          {layerCopy(envelope).headline}
        </p>
        <p className="mt-1 text-sm leading-relaxed text-[var(--color-ink-muted)]">
          {layerCopy(envelope).detail}
        </p>
        <p className="mt-2 flex flex-wrap gap-3 text-sm">
          <Link
            to={ceoSafeHref(productMode, "/ontology")}
            className="tap-pad text-[var(--color-accent)] hover:underline"
          >
            {productMode === "cream" ? "Open the tables" : "See the governed metrics"}
          </Link>
          <Link to="/trust" className="tap-pad text-[var(--color-accent)] hover:underline">
            See the evidence behind this badge
          </Link>
          {envelope.audit_id && (
            <Link
              to={ceoSafeHref(productMode, "/audit")}
              className="tap-pad text-[var(--color-accent)] hover:underline"
            >
              {productMode === "cream" ? "Check this number" : "Find this in the ledger"}
            </Link>
          )}
        </p>
      </div>
    )}
    </>
  );
  const checkPanel = (
    <>
    {checkNote && (
      <p
        className={`mt-3 border px-3 py-2 text-sm ${
          checkNote.startsWith("Mismatch")
            ? "border-[var(--color-danger)]/40 text-[var(--color-danger)]"
            : "border-[var(--color-line)] text-[var(--color-ink-muted)]"
        }`}
      >
        {checkNote}{" "}
        <Link to="/trust" className="tap-pad text-[var(--color-accent)] hover:underline">
          Open Trust
        </Link>
      </p>
    )}
    </>
  );
  const receiptPanel = (
    <>
    {receipt && (
      <div
        data-testid="audit-receipt"
        className="mb-3 border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-2.5 text-sm text-[var(--color-ink-muted)] mt-4 max-lg:mb-0"
      >
        <p className="text-xs font-semibold uppercase tracking-[0.12em]">
          Include / exclude / unsure
        </p>
        <p data-testid="audit-receipt-include" className="mt-1">
          Include: {plainReceiptWhy(receipt.include)}
        </p>
        <p data-testid="audit-receipt-exclude" className="mt-1">
          Exclude: {plainReceiptWhy(receipt.exclude)}
        </p>
        <p data-testid="audit-receipt-unsure" className="mt-1">
          Unsure: {plainReceiptWhy(receipt.unsure)}
        </p>
      </div>
    )}
    </>
  );
  const answerText = prose.trim() === asked ? null : (
    <>
    <p
      data-testid="answer-text"
      className={`${clarify || access ? "mt-3 " : ""}text-base leading-relaxed text-[var(--color-ink)]`}
    >
      {renderWithValues(prose, envelope.values, selectValue)}
    </p>
    {insights.length > 0 && (
      <div className="mt-3" data-answer-insights>
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          Insights
        </p>
        <ul className="mt-1 list-inside list-disc text-sm text-[var(--color-ink)]">
          {insights.map((b) => (
            <li key={b}>{b}</li>
          ))}
        </ul>
      </div>
    )}
    </>
  );
  const abstainChips = (
    <>
    {/* Usability rule 12 — abstain is never a dead end. */}
    {/* These come from the demo pack. A Space with its own ontology says what it has. */}
    {envelope.badge === "ABSTAIN" && envelope.plan_origin !== "ontology_plan" && (
      <div className="mt-3 border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-2.5">
        {chipSuggestions.length > 0 && (
          <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
            {isExclusionConfirm ? "Confirm exclusion" : "Try one of these instead"}
          </p>
        )}
        <ul className="mt-2 flex flex-wrap gap-1.5">
          {chipSuggestions.slice(0, 4).map((q) => {
            const isYes = EXCLUSION_YES_RE.test(q);
            const isNo = EXCLUSION_NO_RE.test(q);
            return (
              <li key={q}>
                <button
                  type="button"
                  onClick={() => {
                    confirmFired.current = true;
                    setConfirmLeft(null);
                    void ask(isNo ? resolveExclusionNoChip(q) : q);
                  }}
                  className={
                    isYes
                      ? "border border-[var(--color-accent)] bg-[var(--color-accent-soft)] px-2.5 py-1.5 text-sm font-semibold text-[var(--color-accent)]"
                      : "border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-2.5 py-1.5 text-left text-sm hover:border-[var(--color-accent)]"
                  }
                >
                  {isYes && confirmLeft != null && confirmLeft > 0
                    ? `${q} (${confirmLeft}s)`
                    : isNo && confirmLeft === 0
                      ? `${q} (auto)`
                      : q}
                </button>
              </li>
            );
          })}
        </ul>
        {isExclusionConfirm && confirmLeft != null && confirmLeft > 0 && (
          <p className="mt-2 text-sm text-[var(--color-ink-muted)]">
            Yes cancels automatically in {confirmLeft}s — then the unfiltered top ranking runs.
          </p>
        )}
        <p className="mt-2 flex flex-wrap gap-3 text-sm">
          <Link
            to={ceoSafeHref(productMode, "/ontology")}
            className="tap-pad text-[var(--color-accent)] hover:underline"
          >
            {productMode === "cream" ? "Pick a table in Library" : "Browse what can be asked"}
          </Link>
          <Link
            to={ceoSafeHref(productMode, "/studio")}
            className="tap-pad text-[var(--color-accent)] hover:underline"
          >
            {productMode === "cream" ? "Ask about this table" : "Attach the missing source"}
          </Link>
        </p>
      </div>
    )}
    </>
  );
  const rowsAndChart = (
    <>
    {rows.length > 0 && <AnswerRowsTable rows={rows} />}
    {showApp && (
      <section data-testid="answer-app" className="mt-4 border border-[var(--color-line)] bg-[var(--color-paper)] p-3">
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          App
        </p>
        <p className="mt-2 text-sm text-[var(--color-ink)]">{prose}</p>
        {rows.length > 0 ? <AnswerRowsTable rows={rows} /> : (
          <p className="mt-2 text-sm text-[var(--color-ink-muted)]">This answer has no rows to show in the app.</p>
        )}
        {envelope.chart && rows.length > 0 ? <SimpleChart chart={envelope.chart} rows={rows} /> : null}
      </section>
    )}
    {envelope.chart && rows.length > 0 && (
      <div data-answer-chart>
        <SimpleChart chart={envelope.chart} rows={rows} />
      </div>
    )}
    </>
  );
  const createDocs = (
    <CreateDocsPanel
      seeds={seeds && seeds.length > 0 ? seeds : [seedFromEnvelope(envelope, question)]}
    />
  );
  const toolPanels = (
    <>
    {showCopilot && rows.length > 0 && (
      <div className="mt-4 border border-[var(--color-line)] bg-[var(--color-paper)] p-3">
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          After Download CSV → Excel → Copilot
        </p>
        <ol className="mt-2 space-y-2">
          {COPILOT_PROMPTS.map((p, i) => (
            <li key={i} className="flex gap-2 text-sm text-[var(--color-ink)]">
              <span className="shrink-0 text-[var(--color-ink-muted)]">{i + 1}.</span>
              <span className="flex-1">{p}</span>
              <button
                type="button"
                className="shrink-0 underline-offset-2 hover:underline"
                onClick={() => {
                  void copyText(copilotClipboard(p)).then((ok) => {
                    if (ok) {
                      setCopiedIdx(i);
                      window.setTimeout(() => setCopiedIdx(null), 1200);
                    }
                  });
                }}
              >
                {copiedIdx === i ? "Copied" : "Copy"}
              </button>
            </li>
          ))}
        </ol>
      </div>
    )}
    {showSql && envelope.sql_used && (
      <pre className="mt-3 overflow-x-auto border border-[var(--color-line)] bg-[var(--color-paper)] p-3 text-sm text-[var(--color-ink-muted)]">
        {envelope.sql_used}
      </pre>
    )}
    {exportErr && (
      <p className="mt-3 text-sm text-[var(--color-danger)]">Export: {exportErr}</p>
    )}
    {biPanel && biFocus && biStub(biPanel, biFocus) && (
      <div className="mt-3 border border-[var(--color-warn)]/50 bg-[var(--color-warn-soft)] px-3 py-2.5">
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-warn)]">
          {biFocus === "powerbi" ? "Power BI" : "Superset"} starter file
        </p>
        <p className="mt-1 text-sm text-[var(--color-ink)]">
          {biPanelHeadline(biPanel, biFocus)}
        </p>
        <p className="mt-1 text-sm text-[var(--color-ink-muted)]">
          {biPanel.row_count} row(s) copied from this answer. It is a copy, not a live connection.
        </p>
        <ul className="mt-2 list-inside list-disc text-sm text-[var(--color-ink)]">
          {biStub(biPanel, biFocus)!.needs_you.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
        <p className="mt-2 flex flex-wrap gap-3 text-sm">
          <button
            type="button"
            className="text-[var(--color-accent)] underline-offset-2 hover:underline"
            onClick={() => {
              const stub = biStub(biPanel, biFocus);
              if (!stub) return;
              void copyText(biCopyText(stub)).then((ok) => {
                setBiNote(ok ? "Copied" : "Copy failed");
                window.setTimeout(() => setBiNote(null), 1600);
              });
            }}
          >
            {biNote ?? (biFocus === "powerbi" ? "Copy Power Query" : "Copy dataset JSON")}
          </button>
          <button
            type="button"
            className="text-[var(--color-accent)] underline-offset-2 hover:underline"
            onClick={() => downloadBiStub(biFocus)}
          >
            Download {biStub(biPanel, biFocus)!.filename}
          </button>
        </p>
      </div>
    )}
    {drillErr && (
      <p className="mt-3 text-sm text-[var(--color-danger)]">Drill-through: {drillErr}</p>
    )}
    {drillRows && (
      <div className="mt-3">
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          Drill-through rows
        </p>
        {drillRows.length ? (
          <AnswerRowsTable rows={drillRows} />
        ) : (
          <p className="mt-2 text-sm text-[var(--color-ink-muted)]">No drill rows returned.</p>
        )}
      </div>
    )}
    </>
  );
  const reconfirmCardEl = (
    <>
    {offer ? (
      <div
        data-testid="chat-reconfirm"
        className="mt-4 border border-[var(--color-line)] bg-[var(--color-panel)] px-4 py-3.5"
      >
        <p className="text-xs font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
          Please confirm
        </p>
        {offer.reason && offer.reason !== envelope.text.trim() ? (
          <p data-testid="chat-reconfirm-reason" className="mt-2 text-sm leading-relaxed text-[var(--color-ink)]">
            {offer.reason}
          </p>
        ) : null}
        {offer.definition ? (
          <p
            data-testid="chat-reconfirm-definition"
            className="mt-2 border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-2 text-sm leading-relaxed text-[var(--color-ink)]"
          >
            {offer.definition}
          </p>
        ) : null}
        {offer.suggestion ? (
          <p data-testid="chat-reconfirm-suggestion" className="mt-2 text-sm font-medium leading-relaxed text-[var(--color-ink)]">
            {offer.suggestion}
          </p>
        ) : null}
        <div className="mt-3 flex gap-2">
          <button
            type="button"
            data-testid="chat-reconfirm-yes"
            disabled={confirming}
            onClick={() => {
              void choose(true);
            }}
            className="border border-[var(--color-accent)] bg-[var(--color-accent-soft)] px-3 py-1.5 text-sm font-medium text-[var(--color-ink)] disabled:opacity-50"
          >
            Yes
          </button>
          <button
            type="button"
            data-testid="chat-reconfirm-no"
            disabled={confirming}
            onClick={() => {
              void choose(false);
            }}
            className="border border-[var(--color-line)] bg-[var(--color-panel)] px-3 py-1.5 text-sm text-[var(--color-ink)] disabled:opacity-50"
          >
            No
          </button>
        </div>
        {confirmError ? (
          <p data-testid="chat-reconfirm-error" className="mt-2 text-sm text-[var(--color-danger)]">
            {confirmError}
          </p>
        ) : null}
      </div>
    ) : null}
    </>
  );
  const detailsPanel = (
    <AnswerDetails envelope={envelope}>
      <ResultView envelope={envelope} question={question} spaceId={activeSpaceId} role={role} />
    </AnswerDetails>
  );

  return (
    <article
      data-testid="answer-message"
      className="border border-[var(--color-line)] bg-[var(--color-surface)]/70 px-4 py-4 max-lg:flex max-lg:scroll-mt-3 max-lg:flex-col"
    >
      {isLg ? (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2">{badgeBits}</div>
          {abstainNote}
          {layerPanel}
          {answerText}
          {ontoBits}
          {reconfirmCardEl}
          {abstainChips}
          {deskTools}
          {createDocs}
          {checkPanel}
          {toolPanels}
          {rowsAndChart}
          {receiptPanel}
          {detailsPanel}
        </>
      ) : (
        <>
          <div className="mb-2 flex flex-wrap items-center gap-2">{badgeBits}</div>
          {abstainNote}
          {layerPanel}
          {answerText}
          {ontoBits}
          {abstainChips}
          {rowsAndChart}
          {reconfirmCardEl}
          {detailsPanel}
          {receiptPanel}
          <ToolsStrip>{phoneTools}</ToolsStrip>
          {createDocs}
          {checkPanel}
          {toolPanels}
        </>
      )}
    </article>
  );
}
