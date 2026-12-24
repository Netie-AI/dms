import { useCallback, useRef, useState } from "react";
import { PreviewGrid } from "@/components/PreviewGrid";
import { useApp, useSourcePanelOpen } from "@/context/AppContext";
import { useSession } from "@/components/SignInGate";
import { postReveal } from "@/lib/api";
import { isFilesystemOriginUri } from "@/lib/filesystemOrigin";
import { sheetForSource } from "@/lib/previewFixtures";
import { scopeChipLabel } from "@/lib/scopeChipLabel";
import { sourcesHeadline } from "@/lib/sourcePanel";
import { composerEl, useFocusHandoff } from "@/lib/useFocusHandoff";
import { useModalFocus } from "@/lib/useModalFocus";
import { useIsLg } from "@/lib/viewport";

function formatMoney(n: number) {
  return new Intl.NumberFormat("en-MY", {
    style: "currency",
    currency: "MYR",
    maximumFractionDigits: 2,
  }).format(n);
}

/**
 * The closed-state opener. At lg it is the vertical tab on the dock rail. Below
 * lg ChatPage renders it in the composer row: fixed under the top bar it sat on
 * top of the demo banner, which rule 11 says must stay unmissable.
 */
export function SourcesOpenButton() {
  const { setSourcePanelOpen, activeSpace, scopedSourceCount } = useApp();
  const isLg = useIsLg();
  // Phone: the name carries the whole scope. An unknown count is left out, never shown as 0.
  const scope =
    scopedSourceCount === null
      ? (activeSpace?.name ?? "Company (default ACL)")
      : scopeChipLabel(activeSpace?.name, scopedSourceCount).replace(/^Asking: /, "");
  return (
    <button
      type="button"
      data-testid="source-panel-open"
      aria-label={isLg ? "Open sources" : `Sources: ${scope}`}
      onClick={() => setSourcePanelOpen(true)}
      className="flex items-center justify-center bg-[var(--color-panel)] text-[10px] font-semibold uppercase tracking-wider text-[var(--color-ink-muted)] max-lg:min-h-11 max-lg:min-w-[3.5rem] max-lg:shrink-0 max-lg:self-end max-lg:border max-lg:border-[var(--color-line)] max-lg:gap-1 max-lg:px-2 lg:relative lg:w-9 lg:shrink-0 lg:items-start lg:border-l lg:border-[var(--color-line)] lg:pt-4 lg:[writing-mode:vertical-rl]"
    >
      {/* Phone: an icon, the row has no room for the word. aria-label names it. */}
      <svg
        aria-hidden="true"
        viewBox="0 0 24 24"
        className="h-5 w-5 lg:hidden"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinejoin="round"
      >
        <path d="M12 4 3 8.5l9 4.5 9-4.5L12 4Z" />
        <path d="m3 12.5 9 4.5 9-4.5" />
        <path d="m3 16.5 9 4.5 9-4.5" />
      </svg>
      {!isLg && scopedSourceCount !== null && (
        <span data-testid="source-count" className="text-xs tabular-nums lg:hidden">
          {scopedSourceCount}
        </span>
      )}
      <span className="max-lg:hidden">Sources</span>
    </button>
  );
}

export function SourcePanel() {
  const isLg = useIsLg();
  const sourcePanelOpen = useSourcePanelOpen();
  const {
    setSourcePanelOpen,
    contributingSources,
    focusedSourceId,
    setFocusedSourceId,
    selectedValueId,
    latestAnswer: answer,
  } = useApp();
  const session = useSession();
  const [revealNote, setRevealNote] = useState<string | null>(null);
  const sheet = useRef<HTMLElement | null>(null);
  const close = useCallback(() => setSourcePanelOpen(false), [setSourcePanelOpen]);
  useModalFocus(sourcePanelOpen && !isLg, sheet, close, '[data-testid="source-panel-open"]');
  // The dock and the composer's Sources button are different nodes: a focused Sources control does
  // not survive a crossing, so it goes to the Sources button on the other side (else the composer).
  useFocusHandoff((lost) =>
    lost.closest('[data-testid="source-panel"]') || lost.matches('[data-testid="source-panel-open"]')
      ? (document.querySelector<HTMLElement>('[data-testid="source-panel-open"]') ?? composerEl())
      : null,
  );

  if (!sourcePanelOpen) {
    return isLg ? <SourcesOpenButton /> : null;
  }

  const totalRows = contributingSources.reduce((s, c) => s + c.row_count, 0);
  const totalContribution = contributingSources.reduce(
    (s, c) => s + c.contribution,
    0,
  );
  const sorted = [...contributingSources].sort(
    (a, b) => b.contribution - a.contribution,
  );

  async function onReveal(uri: string) {
    setRevealNote(null);
    try {
      const result = await postReveal(uri);
      if (!result.ok) {
        setRevealNote(result.error || "Could not open path");
      }
    } catch (err) {
      setRevealNote(err instanceof Error ? err.message : "Reveal failed");
    }
  }

  return (
    <>
      <button
        type="button"
        data-testid="source-panel-backdrop"
        aria-label="Dismiss sources"
        className="fixed inset-0 top-12 z-30 bg-black/40 lg:hidden"
        onClick={() => setSourcePanelOpen(false)}
      />
      <aside
        ref={sheet}
        role={isLg ? undefined : "dialog"}
        aria-modal={isLg ? undefined : true}
        data-testid="source-panel"
        aria-label="Sources"
        className="flex w-[22rem] shrink-0 flex-col border-l border-[var(--color-line)] bg-[var(--color-panel)] max-lg:fixed max-lg:inset-x-0 max-lg:bottom-0 max-lg:z-40 max-lg:max-h-[75%] max-lg:min-h-[40%] max-lg:w-full max-lg:border-t max-lg:border-l-0 max-lg:pb-[env(safe-area-inset-bottom)] max-lg:shadow-[0_-8px_24px_rgba(0,0,0,0.18)]"
      >
      <div className="flex items-center justify-between border-b border-[var(--color-line)] px-3 py-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--color-ink-muted)]">
            Sources
          </p>
          <p className="mt-0.5 text-sm text-[var(--color-ink)]">
            {sourcesHeadline(answer, sorted, totalRows)}
          </p>
        </div>
        <button
          type="button"
          onClick={() => setSourcePanelOpen(false)}
          className="flex min-h-11 min-w-11 items-center justify-center text-sm text-[var(--color-ink-muted)] hover:text-[var(--color-ink)]"
          aria-label="Collapse sources"
        >
          <span className="lg:hidden" aria-hidden>✕</span>
          <span className="max-lg:hidden">Hide</span>
        </button>
      </div>

      {selectedValueId && answer && (
        <p className="border-b border-[var(--color-line)] bg-[var(--color-accent-soft)] px-3 py-2 text-xs text-[var(--color-accent)]">
          Tracing{" "}
          <strong>
            {answer.values.find((v) => v.id === selectedValueId)?.label}
          </strong>
        </p>
      )}

      {revealNote && (
        <p className="border-b border-[var(--color-line)] px-3 py-2 text-xs text-[var(--color-ink-muted)]">
          {revealNote}
        </p>
      )}

      <div className="flex-1 overflow-y-auto p-2">
        {sorted.length === 0 ? (
          <p className="px-2 py-6 text-sm text-[var(--color-ink-muted)]">
            {answer
              ? "Cortex did not attach a file card. Use SQL on the answer, or Library, to see the table."
              : "When an answer arrives, contributing sources appear here."}
          </p>
        ) : (
          <ul className="flex flex-col gap-2">
            {sorted.map((src) => {
              const pct =
                totalContribution > 0
                  ? ((src.contribution / totalContribution) * 100).toFixed(1)
                  : "0";
              const open = focusedSourceId === src.ref_id;
              const isDoc = src.kind !== "sql";
              const preview =
                answer?.ask_mode === "demo" && !isDoc ? sheetForSource(src) : null;
              // Opens a file on the server's own screen, which the server closes to people.
              const canReveal = !session && isFilesystemOriginUri(src.origin_uri);
              return (
                <li key={src.ref_id}>
                  <button
                    type="button"
                    onClick={() =>
                      setFocusedSourceId(open ? null : src.ref_id)
                    }
                    className={`w-full border px-3 py-2.5 text-left transition ${
                      open
                        ? "border-[var(--color-accent)] bg-[var(--color-accent-soft)]/40"
                        : "border-[var(--color-line)] bg-[var(--color-surface)]/50 hover:border-[var(--color-ink-muted)]"
                    }`}
                  >
                    <p className="text-sm font-medium text-[var(--color-ink)]">
                      ▸ {src.container}
                      {src.member ? ` › ${src.member}` : ""}
                    </p>
                    <p className="mt-1 text-xs text-[var(--color-ink-muted)]">
                      {isDoc
                        ? `chunk${src.chunk_index != null ? ` #${src.chunk_index + 1}` : ""}`
                        : `${src.row_count.toLocaleString()} rows`}
                      {" · "}
                      {formatMoney(src.contribution)} · {pct}%
                    </p>
                    {src.source_kind === "sql" && src.extracted_at ? (
                      <p
                        data-testid="source-extracted-at"
                        className="mt-1 text-[10px] text-[var(--color-ink-muted)]"
                      >
                        extracted {src.extracted_at}
                      </p>
                    ) : null}
                  </button>
                  {open && (
                    <div className="mt-1 space-y-2 px-1 pb-2">
                      {src.origin_uri && (
                        <p className="break-all font-mono text-[10px] text-[var(--color-ink-muted)]">
                          {src.origin_uri}
                        </p>
                      )}
                      {preview ? (
                        <PreviewGrid sheet={preview} />
                      ) : src.snippet ? (
                        <p className="border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-3 text-xs leading-relaxed text-[var(--color-ink)]">
                          {src.snippet}
                        </p>
                      ) : (
                        <p className="border border-[var(--color-line)] bg-[var(--color-paper)] px-3 py-4 text-xs text-[var(--color-ink-muted)]">
                          {isDoc
                            ? "Document excerpt unavailable for this source."
                            : "Cell preview unavailable for this source."}
                        </p>
                      )}
                      <div className="flex flex-wrap gap-2 text-xs">
                        {canReveal ? (
                          <button
                            type="button"
                            className="border border-[var(--color-line)] px-2 py-1 hover:border-[var(--color-ink-muted)]"
                            onClick={() => void onReveal(src.origin_uri!)}
                          >
                            Open original
                          </button>
                        ) : (
                          <span className="border border-[var(--color-line)] px-2 py-1 text-[var(--color-ink-muted)]">
                            Open original
                          </span>
                        )}
                        {src.origin_uri ? (
                          <button
                            type="button"
                            className="border border-[var(--color-line)] px-2 py-1 hover:border-[var(--color-ink-muted)]"
                            onClick={() => {
                              void navigator.clipboard?.writeText(src.origin_uri!);
                            }}
                          >
                            Copy path
                          </button>
                        ) : (
                          <span className="border border-[var(--color-line)] px-2 py-1 text-[var(--color-ink-muted)]">
                            Copy path
                          </span>
                        )}
                      </div>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </aside>
    </>
  );
}
