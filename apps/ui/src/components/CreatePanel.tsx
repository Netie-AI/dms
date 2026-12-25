import { useCallback, useRef, useState } from "react";
import { AnswerRowsTable } from "@/components/AnswerRowsTable";
import { SimpleChart } from "@/components/SimpleChart";
import { isAbstain } from "@/components/studio/abstainReason";
import { downloadDocx, downloadPptx } from "@/lib/officeExport";
import { splitInsights } from "@/lib/splitInsights";
import type { AnswerEnvelope } from "@/lib/types";
import { useModalFocus } from "@/lib/useModalFocus";

export type CreateKind = "app" | "doc" | "slides";

const COPY: Record<CreateKind, { title: string; first: string; ready: string }> = {
  app: {
    title: "Create app",
    first: "Ask a question first. An app is that answer, with its table and chart. No figure is added.",
    ready: "This is your last answer as an app, with its table and chart. No figure is added.",
  },
  doc: {
    title: "Create doc",
    first: "Ask a question first. A document uses that answer and adds no figure.",
    ready: "A Word file of your last answer. No figure is added.",
  },
  slides: {
    title: "Create slides",
    first: "Ask a question first. Slides use that answer and add no figure.",
    ready: "PowerPoint slides of your last answer. No figure is added.",
  },
};

const MAIN =
  "min-h-11 bg-[var(--color-accent)] px-4 text-sm font-medium text-[var(--color-on-accent)] hover:opacity-90";

/**
 * STUDIO-UI-03: what "+ New, Create ..." opens. It sits inside the page, so the top bar and the
 * demo banner above it are never covered (rule 11).
 */
export function CreatePanel({
  kind,
  answer,
  onClose,
  onAsk,
}: {
  kind: CreateKind;
  answer: AnswerEnvelope | null;
  onClose: () => void;
  onAsk: () => void;
}) {
  const panel = useRef<HTMLElement | null>(null);
  const [saved, setSaved] = useState<CreateKind | null>(null);
  const close = useCallback(() => onClose(), [onClose]);
  useModalFocus(true, panel, close, '[data-testid="topbar-new"]');
  const copy = COPY[kind];
  const ready = answer && !isAbstain(answer) ? answer : null;
  const rows = ready?.rows ?? [];

  return (
    <>
      <div
        aria-hidden="true"
        data-testid="create-panel-backdrop"
        className="absolute inset-0 z-20 bg-black/40"
        onClick={onClose}
      />
      <section
        ref={panel}
        role="dialog"
        aria-label={copy.title}
        data-testid="create-panel"
        className="absolute inset-y-0 right-0 z-30 flex w-full max-w-lg flex-col border-l border-[var(--color-line)] bg-[var(--color-panel)]"
      >
        <div className="flex items-center justify-between gap-3 border-b border-[var(--color-line)] py-2 pr-2 pl-5">
          <h2 className="font-[family-name:var(--font-display)] text-xl font-semibold tracking-tight text-[var(--color-ink)]">
            {copy.title}
          </h2>
          <button
            type="button"
            onClick={onClose}
            className="min-h-11 min-w-11 px-3 text-sm text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
          >
            Close
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5">
          <p data-testid="deliverable-note" className="text-sm leading-relaxed text-[var(--color-ink-muted)]">
            {ready ? copy.ready : copy.first}
          </p>
          {ready ? (
            <>
              {kind !== "app" && (
                <div className="mt-4 flex flex-wrap items-center gap-3">
                  <button
                    type="button"
                    onClick={() => {
                      if (kind === "doc") downloadDocx(ready);
                      else downloadPptx(ready);
                      setSaved(kind);
                    }}
                    className={MAIN}
                  >
                    {kind === "doc" ? "Download Word file" : "Download slides"}
                  </button>
                  {saved === kind && (
                    <p role="status" className="text-sm text-[var(--color-badge-ok)]">
                      Saved to your downloads.
                    </p>
                  )}
                </div>
              )}
              <div
                data-testid={kind === "app" ? "created-app" : "create-preview"}
                className="mt-5 border border-[var(--color-line)] bg-[var(--color-surface)] px-4 py-4"
              >
                <p className="leading-relaxed text-[var(--color-ink)]">{splitInsights(ready.text).prose}</p>
                {rows.length > 0 && <AnswerRowsTable rows={rows} />}
                {ready.chart && rows.length > 0 && <SimpleChart chart={ready.chart} rows={rows} />}
              </div>
            </>
          ) : (
            <button type="button" onClick={onAsk} className={`mt-5 ${MAIN}`}>
              Ask a question
            </button>
          )}
        </div>
      </section>
    </>
  );
}
