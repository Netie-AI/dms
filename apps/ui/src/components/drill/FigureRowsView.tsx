import { useEffect, useRef, useState } from "react";
import { AnswerRowsTable } from "@/components/AnswerRowsTable";
import { copyText } from "@/lib/copilotPrompts";
import {
  DRILL_PAGE_SIZE,
  cellDisplay,
  fetchFigureRows,
  headerLabel,
  type DrillPage,
  type FigureDrillEntry,
} from "@/lib/drillApi";
import { useModalFocus } from "@/lib/useModalFocus";
import { useIsLg } from "@/lib/viewport";

type Props = {
  entry: FigureDrillEntry;
  /** Preloaded page for tests. Absent: fetch via drillApi. */
  pageData?: DrillPage | null;
  onClose: () => void;
};

function labeledRows(page: DrillPage): Record<string, unknown>[] {
  const names = page.columns?.length
    ? page.columns
    : page.rows[0]
      ? Object.keys(page.rows[0])
      : [];
  return page.rows.map((row) => {
    const next: Record<string, unknown> = {};
    for (const column of names) {
      next[headerLabel(column, page.label_columns)] = cellDisplay(
        row,
        column,
        page.label_columns,
      );
    }
    return next;
  });
}

/**
 * Paged rows for one figure. Phone: bottom sheet, 44px paging, one-handed.
 * Pattern: Metabase "See these records" / Lightdash "View underlying data"
 * (AGPL, pattern only).
 */
export function FigureRowsView({ entry, pageData, onClose }: Props) {
  const isLg = useIsLg();
  const sheet = useRef<HTMLElement | null>(null);
  const [offset, setOffset] = useState(pageData?.offset ?? 0);
  const [data, setData] = useState<DrillPage | null>(pageData ?? null);
  const [busy, setBusy] = useState(!pageData);
  const [copied, setCopied] = useState(false);

  useModalFocus(!isLg, sheet, onClose, '[data-testid="figure-drill"]');

  useEffect(() => {
    if (pageData) {
      setData(pageData);
      setBusy(false);
      return;
    }
    let cancelled = false;
    setBusy(true);
    void fetchFigureRows({
      token: entry.token,
      figure_ref: entry.figure_ref,
      offset,
      limit: DRILL_PAGE_SIZE,
    }).then((got) => {
      if (cancelled) return;
      setData(got);
      setBusy(false);
    });
    return () => {
      cancelled = true;
    };
  }, [entry.token, entry.figure_ref, offset, pageData]);

  const knownTotal = typeof data?.total === "number";
  const total = data?.total;
  const size = data?.limit ?? DRILL_PAGE_SIZE;
  const shown = data ? labeledRows(data) : [];
  const title = entry.figure_ref || "Rows for this figure";
  const pageNum = Math.floor(offset / size) + 1;
  const pageCount = knownTotal && total !== undefined ? Math.max(1, Math.ceil(total / size)) : 0;

  return (
    <div
      className="fixed inset-0 z-40 flex items-end justify-center bg-[var(--color-ink)]/40 max-lg:items-end lg:items-center"
      data-testid="figure-rows-backdrop"
    >
      <section
        ref={sheet}
        role="dialog"
        aria-modal="true"
        aria-labelledby="figure-rows-title"
        data-testid="figure-rows"
        className="flex w-full max-w-3xl flex-col border border-[var(--color-line)] bg-[var(--color-panel)] max-lg:max-h-[85vh] max-lg:rounded-t-lg lg:max-h-[80vh]"
      >
        <div className="flex items-start justify-between gap-2 border-b border-[var(--color-line)] px-3 py-3">
          <div className="min-w-0">
            <h2
              id="figure-rows-title"
              className="text-sm font-semibold text-[var(--color-ink)]"
            >
              {title}
            </h2>
            {busy ? (
              <p data-testid="figure-rows-total" className="mt-1 text-xs text-[var(--color-ink-muted)]">
                Loading rows
              </p>
            ) : knownTotal && total !== undefined ? (
              <p data-testid="figure-rows-total" className="mt-1 text-xs text-[var(--color-ink-muted)]">
                {total.toLocaleString("en-US")} rows
              </p>
            ) : null}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {data?.permalink_token ? (
              <button
                type="button"
                data-testid="figure-rows-copy-link"
                className="min-h-11 border border-[var(--color-line)] bg-[var(--color-panel)] px-3 text-xs text-[var(--color-ink)]"
                onClick={() => {
                  void copyText(data.permalink_token ?? "").then((ok) => {
                    if (!ok) return;
                    setCopied(true);
                    window.setTimeout(() => setCopied(false), 1200);
                  });
                }}
              >
                {copied ? "Copied" : "Copy link"}
              </button>
            ) : null}
            <button
              type="button"
              data-testid="figure-rows-close"
              className="min-h-11 min-w-11 border border-[var(--color-line)] px-3 text-sm text-[var(--color-ink)]"
              onClick={onClose}
            >
              Close
            </button>
          </div>
        </div>
        <div className="min-h-0 flex-1 overflow-auto px-3 pb-3">
          {busy ? (
            <p className="mt-3 text-sm text-[var(--color-ink-muted)]">Loading this figure's rows.</p>
          ) : shown.length ? (
            <AnswerRowsTable
              rows={shown}
              totalRows={knownTotal ? total : undefined}
              pageOffset={offset}
              pageSize={size}
              onPageChange={(next) => setOffset(next)}
              hideRange={!knownTotal}
            />
          ) : (
            <p className="mt-3 text-sm text-[var(--color-ink-muted)]">No rows for this figure.</p>
          )}
          {!busy && shown.length > 0 && knownTotal ? (
            <p data-testid="figure-rows-page" className="mt-2 text-xs text-[var(--color-ink-muted)]">
              Page {pageNum} of {pageCount}
            </p>
          ) : null}
        </div>
      </section>
    </div>
  );
}
