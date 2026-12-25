import { useEffect, useRef, useState } from "react";
import { columnDecimals, formatCellValue } from "@/lib/formatCellValue";
import { useIsLg } from "@/lib/viewport";

type Props = {
  rows: Record<string, unknown>[];
  /** Client-only cap when server paging is not used. */
  maxRows?: number;
  /** Server total row count (warehouse/bronze table size). */
  totalRows?: number;
  pageOffset?: number;
  pageSize?: number;
  onPageChange?: (offset: number) => void;
};

/** Ranked / tabular answer body — architecture wants numbers you can scan, not only prose. */
export function AnswerRowsTable({
  rows,
  maxRows = 25,
  totalRows,
  pageOffset = 0,
  pageSize,
  onPageChange,
}: Props) {
  const isLg = useIsLg();
  const scroller = useRef<HTMLDivElement>(null);
  const [moreRight, setMoreRight] = useState(false);
  const [clientOffset, setClientOffset] = useState(0);

  useEffect(() => {
    setClientOffset(0);
  }, [rows]);

  // Below lg the table scrolls sideways inside its box; say so while columns hide.
  useEffect(() => {
    const el = scroller.current;
    if (!el || isLg) {
      setMoreRight(false);
      return;
    }
    const measure = () => setMoreRight(el.scrollWidth - el.clientWidth - el.scrollLeft > 1);
    measure();
    el.addEventListener("scroll", measure, { passive: true });
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    ro?.observe(el);
    if (el.firstElementChild) ro?.observe(el.firstElementChild);
    return () => {
      el.removeEventListener("scroll", measure);
      ro?.disconnect();
    };
  }, [isLg, rows.length]);

  if (!rows.length) return null;
  const cols = Object.keys(rows[0]);
  const serverPaging = totalRows != null && pageSize != null && onPageChange != null;
  const clientPaging = !serverPaging && rows.length > maxRows;
  const activeOffset = serverPaging
    ? pageOffset
    : clientPaging
      ? Math.min(clientOffset, Math.max(0, Math.floor((rows.length - 1) / maxRows) * maxRows))
      : 0;
  const shown = serverPaging ? rows : rows.slice(activeOffset, activeOffset + maxRows);
  const total = serverPaging ? totalRows : rows.length;
  const size = serverPaging ? pageSize : maxRows;
  const start = activeOffset + 1;
  const end = activeOffset + shown.length;
  const showPager = serverPaging || clientPaging;
  const canPrev = showPager && activeOffset > 0;
  const canNext = showPager && activeOffset + shown.length < total;
  const changePage = (next: number) => {
    const clamped = Math.max(0, next);
    if (serverPaging) {
      onPageChange(clamped);
    } else {
      setClientOffset(clamped);
    }
  };
  // Read from every row held, not only the page shown, so paging does not change a column.
  const isNumeric = (c: string) =>
    rows.every((r) => r[c] == null || typeof r[c] === "number") &&
    rows.some((r) => typeof r[c] === "number");
  const numCls = (c: string) => (isNumeric(c) ? " text-right tabular-nums" : "");
  const decimals = Object.fromEntries(cols.map((c) => [c, columnDecimals(rows.map((r) => r[c]))]));
  // The sticky cell is opaque so columns scrolling under it never show through. Its colour is
  // inherited from its own row: below lg every row paints an opaque colour (the stripe is the
  // /40 surface blended over paper), so the sticky cell always matches the row it sits in.
  const stickyTh = "max-lg:sticky max-lg:left-0 max-lg:z-10 max-lg:border-r max-lg:border-r-[var(--color-line)] ";
  const stickyTd =
    "max-lg:sticky max-lg:left-0 max-lg:z-10 max-lg:border-r max-lg:border-r-[var(--color-line)] max-lg:bg-inherit ";
  // Capped below lg so one long value can never fill the viewport and hide every other column.
  const capCls = "max-lg:max-w-[45vw] max-lg:truncate";
  const cap = (text: string) => (isLg ? undefined : text);

  return (
    <div
      data-testid="rows-block"
      className="mt-4 border border-[var(--color-line)] max-lg:bg-[var(--color-paper)] lg:overflow-x-auto lg:bg-[var(--color-paper)]/50"
    >
      <div className="relative">
      <div ref={scroller} data-testid="rows-scroller" className="max-lg:overflow-x-auto">
      <table data-testid="rows-table" className="min-w-full border-collapse text-left text-sm">
        <thead className="bg-[var(--color-paper-2)]">
          <tr>
            <th className="w-8 border-b border-[var(--color-line)] px-2 py-1.5 font-medium text-[var(--color-ink-muted)]">
              #
            </th>
            {cols.map((c, ci) => (
              <th
                key={c}
                className={`${ci === 0 ? stickyTh + "max-lg:bg-[var(--color-paper-2)] " : ""}border-b border-[var(--color-line)] px-2 py-1.5 font-medium text-[var(--color-ink-muted)]${numCls(c)}`}
              >
                {ci === 0 ? (
                  <div className={capCls} title={cap(c)}>
                    {c}
                  </div>
                ) : (
                  c
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {shown.map((row, i) => (
            <tr
              key={i}
              className="max-lg:bg-[var(--color-paper)] max-lg:odd:bg-[color-mix(in_srgb,var(--color-surface)_40%,var(--color-paper))] lg:odd:bg-[var(--color-surface)]/40"
            >
              <td className="border-b border-[var(--color-line)]/50 px-2 py-1 tabular-nums text-[var(--color-ink-muted)]">
                {activeOffset + i + 1}
              </td>
              {cols.map((c, ci) => (
                <td
                  key={c}
                  className={`${ci === 0 ? stickyTd : ""}border-b border-[var(--color-line)]/50 px-2 py-1 text-[var(--color-ink)]${numCls(c)}`}
                >
                  {ci === 0 ? (
                    <div className={capCls} title={cap(formatCellValue(row[c], decimals[c]))}>
                      {formatCellValue(row[c], decimals[c])}
                    </div>
                  ) : (
                    formatCellValue(row[c], decimals[c])
                  )}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      {moreRight && !isLg && (
        <div
          data-testid="more-columns-cue"
          aria-hidden="true"
          className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-[var(--color-ink)]/25 to-transparent"
        />
      )}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--color-line)] px-2 py-1.5 text-[var(--color-ink-muted)] text-xs">
        <p>
          {isLg ? "Showing " : "Rows "}
          {start}
          {isLg ? "-" : " to "}
          {end} of {total.toLocaleString()}
          {isLg ? ` row${total === 1 ? "" : "s"}` : ""}
          {!serverPaging && rows.length > maxRows
            ? " - Download CSV for the full set."
            : ""}
        </p>
        {showPager && (
          <div className="flex items-center gap-1">
            <button
              type="button"
              disabled={!canPrev}
              onClick={() => changePage(activeOffset - size)}
              className="border border-[var(--color-line)] px-2 py-0.5 disabled:opacity-40 max-lg:min-h-11 max-lg:min-w-11"
            >
              Prev
            </button>
            <button
              type="button"
              disabled={!canNext}
              onClick={() => changePage(activeOffset + size)}
              className="border border-[var(--color-line)] px-2 py-0.5 disabled:opacity-40 max-lg:min-h-11 max-lg:min-w-11"
            >
              Next
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export function hasTabularRows(envelope: { rows?: Record<string, unknown>[] | null }): boolean {
  return (envelope.rows?.length ?? 0) > 0;
}
