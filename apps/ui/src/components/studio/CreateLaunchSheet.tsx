import { useCallback, useRef } from "react";
import { composerEl } from "@/lib/useFocusHandoff";
import { useModalFocus } from "@/lib/useModalFocus";

export type CreateKind = "app" | "doc" | "slides";

const COPY: Record<
  CreateKind,
  { title: string; lede: string; ready: string; empty: string; save?: string }
> = {
  app: {
    title: "Create app",
    lede: "An app is the current answer, with its table and chart. No figure is added.",
    ready: "This answer can be shown as an app. Ask another question to change it.",
    empty: "Ask a question first. The app is that answer, with its table and chart.",
  },
  doc: {
    title: "Create doc",
    lede: "A document uses the current answer and adds no figure.",
    ready: "Download a Word file from this answer, or ask a different question.",
    empty: "Ask a question first. A document uses that answer and adds no figure.",
    save: "Download Word",
  },
  slides: {
    title: "Create slides",
    lede: "Slides use the current answer and add no figure.",
    ready: "Download slides from this answer, or ask a different question.",
    empty: "Ask a question first. Slides use that answer and add no figure.",
    save: "Download slides",
  },
};

type Props = {
  kind: CreateKind;
  hasAnswer: boolean;
  onClose: () => void;
  onAsk: () => void;
  onSave?: () => void;
};

/**
 * Side sheet for + New Create app / doc / slides. The create flows stay gated
 * elsewhere; this is the visible destination so a click is not a thin strip.
 */
export function CreateLaunchSheet({ kind, hasAnswer, onClose, onAsk, onSave }: Props) {
  const copy = COPY[kind];
  const sheet = useRef<HTMLElement | null>(null);
  const close = useCallback(() => onClose(), [onClose]);
  useModalFocus(true, sheet, close, '[data-testid="topbar-new"]');

  return (
    <>
      <button
        type="button"
        data-testid="create-launch-backdrop"
        aria-label="Dismiss create panel"
        className="fixed inset-0 z-50 bg-black/40"
        onClick={onClose}
      />
      <aside
        ref={sheet}
        role="dialog"
        aria-modal="true"
        aria-labelledby="create-launch-title"
        data-testid="create-launch-sheet"
        className="fixed inset-y-0 right-0 z-50 flex w-full max-w-lg flex-col border-l border-[var(--color-line)] bg-[var(--color-panel)] shadow-[-8px_0_24px_rgba(0,0,0,0.12)] max-lg:inset-x-0 max-lg:top-12 max-lg:bottom-0 max-lg:max-h-[85%] max-lg:w-full max-lg:border-t max-lg:border-l-0"
      >
        <div className="flex items-start justify-between gap-3 border-b border-[var(--color-line)] px-5 py-4">
          <div>
            <h2
              id="create-launch-title"
              className="font-[family-name:var(--font-display)] text-xl font-semibold text-[var(--color-ink)]"
            >
              {copy.title}
            </h2>
            <p className="mt-1 text-sm text-[var(--color-ink-muted)]">{copy.lede}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="flex min-h-11 min-w-11 items-center justify-center text-sm text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
            aria-label="Close create panel"
          >
            Close
          </button>
        </div>
        <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-5 py-5">
          <p className="text-sm text-[var(--color-ink)]">{hasAnswer ? copy.ready : copy.empty}</p>
          <div className="mt-auto flex flex-wrap gap-2">
            {hasAnswer && copy.save && onSave ? (
              <button
                type="button"
                onClick={onSave}
                className="min-h-11 border border-[var(--color-accent)] bg-[var(--color-accent)] px-4 text-sm font-medium text-[var(--color-on-accent)]"
              >
                {copy.save}
              </button>
            ) : null}
            <button
              type="button"
              onClick={() => {
                onClose();
                onAsk();
              }}
              className="min-h-11 border border-[var(--color-line)] px-4 text-sm text-[var(--color-ink)] hover:border-[var(--color-accent)]"
            >
              Ask a question
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}

export function focusComposer(): void {
  window.setTimeout(() => composerEl()?.focus(), 0);
}
