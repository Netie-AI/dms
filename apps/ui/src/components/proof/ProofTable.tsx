import { useMemo, useState } from "react";
import {
  flexRender,
  getCoreRowModel,
  getPaginationRowModel,
  getSortedRowModel,
  useReactTable,
  type ColumnDef,
  type SortingState,
} from "@tanstack/react-table";
import { formatCellValue } from "@/lib/formatCellValue";
import { copyText } from "@/lib/copilotPrompts";
import { columnOrder, csvDownloadName, rowsToCsv } from "@/lib/rowsToCsv";

export const PROOF_PAGE_SIZE = 25;

type Props = {
  rows: Record<string, unknown>[];
  answerId?: string;
};

export function ProofTable({ rows, answerId }: Props) {
  const [sorting, setSorting] = useState<SortingState>([]);
  const [copied, setCopied] = useState<string | null>(null);
  const columns = useMemo<ColumnDef<Record<string, unknown>>[]>(
    () =>
      columnOrder(rows).map((key) => ({
        accessorKey: key,
        header: key,
        cell: (info) => formatCellValue(info.getValue()),
        size: 160,
        minSize: 72,
        maxSize: 480,
      })),
    [rows],
  );
  const table = useReactTable({
    data: rows,
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
    getPaginationRowModel: getPaginationRowModel(),
    initialState: { pagination: { pageSize: PROOF_PAGE_SIZE } },
  });
  const shown = table.getRowModel().rows.map((row) => row.original);
  const page = table.getState().pagination.pageIndex;
  const start = rows.length === 0 ? 0 : page * PROOF_PAGE_SIZE + 1;
  const end = Math.min(rows.length, (page + 1) * PROOF_PAGE_SIZE);

  function copyCell(key: string, value: unknown, row: number) {
    const text = formatCellValue(value);
    void copyText(text).then((ok) => {
      if (!ok) return;
      setCopied(`${row}:${key}`);
      window.setTimeout(() => setCopied(null), 1200);
    });
  }

  function downloadCsv() {
    const blob = new Blob([rowsToCsv(shown)], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = csvDownloadName(answerId || "proof");
    a.click();
    URL.revokeObjectURL(url);
  }

  if (!rows.length) {
    return (
      <p data-testid="proof-data-empty" className="mt-2 text-xs text-[var(--color-ink-muted)]">
        No rows on this answer.
      </p>
    );
  }

  return (
    <div data-testid="proof-data" className="mt-2">
      <div className="max-h-80 overflow-auto border border-[var(--color-line)] bg-[var(--color-paper)]">
        <table className="min-w-full border-collapse text-left text-xs">
          <thead className="sticky top-0 z-10 bg-[var(--color-paper-2)]">
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => (
                  <th
                    key={header.id}
                    style={{ width: header.getSize() }}
                    className="border-b border-[var(--color-line)] px-2 py-1.5 font-medium text-[var(--color-ink-muted)]"
                  >
                    {header.isPlaceholder ? null : (
                      <button
                        type="button"
                        data-testid={`proof-sort-${String(header.column.id)}`}
                        onClick={header.column.getToggleSortingHandler()}
                        className="text-left hover:text-[var(--color-ink)]"
                      >
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        {header.column.getIsSorted() === "asc"
                          ? " ^"
                          : header.column.getIsSorted() === "desc"
                            ? " v"
                            : ""}
                      </button>
                    )}
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row, i) => (
              <tr key={row.id} className="odd:bg-[var(--color-surface)]/40">
                {row.getVisibleCells().map((cell) => {
                  const mark = `${page * PROOF_PAGE_SIZE + i}:${cell.column.id}`;
                  return (
                    <td
                      key={cell.id}
                      style={{ width: cell.column.getSize() }}
                      className="border-b border-[var(--color-line)]/50 px-2 py-1 text-[var(--color-ink)]"
                    >
                      <button
                        type="button"
                        data-testid={`proof-cell-${cell.column.id}-${i}`}
                        title="Copy cell"
                        onClick={() => copyCell(String(cell.column.id), cell.getValue(), page * PROOF_PAGE_SIZE + i)}
                        className="block w-full truncate text-left hover:underline"
                      >
                        {copied === mark ? "Copied" : flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </button>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--color-ink-muted)]">
        <p data-testid="proof-page-label">
          Rows {start} to {end} of {rows.length}
        </p>
        <div className="flex items-center gap-1">
          <button
            type="button"
            data-testid="proof-page-prev"
            disabled={!table.getCanPreviousPage()}
            onClick={() => table.previousPage()}
            className="border border-[var(--color-line)] px-2 py-0.5 disabled:opacity-40"
          >
            Prev
          </button>
          <button
            type="button"
            data-testid="proof-page-next"
            disabled={!table.getCanNextPage()}
            onClick={() => table.nextPage()}
            className="border border-[var(--color-line)] px-2 py-0.5 disabled:opacity-40"
          >
            Next
          </button>
          <button
            type="button"
            data-testid="proof-csv"
            onClick={downloadCsv}
            className="border border-[var(--color-line)] px-2 py-0.5"
          >
            CSV
          </button>
        </div>
      </div>
    </div>
  );
}
