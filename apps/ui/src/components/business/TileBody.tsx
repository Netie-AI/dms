import { useState } from "react";
import { cell, figure, full, heading, labelColumn, moneyIn, valueColumns, type Tile } from "@/lib/business";

/** Names with one figure each, longest bar first as the query returned them. */
export function RankBars({ tile, currency }: { tile: Tile; currency: string }) {
  const name = labelColumn(tile);
  const [value, second] = valueColumns(tile);
  const top = Math.max(...tile.rows.map((r) => Math.abs(figure(r[value]) ?? 0)), 1);
  const money = moneyIn(tile, value) ? currency : "";
  return (
    <ul className="space-y-3">
      {tile.rows.slice(0, 10).map((r, i) => {
        const n = figure(r[value]) ?? 0;
        const more = second ? figure(r[second]) : null;
        return (
          <li key={i}>
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className="min-w-0 truncate">{String(r[name] ?? "none")}</span>
              <span className="shrink-0 font-semibold tabular-nums">
                {money}{full(Math.round(n))}
                {more !== null ? <span className="ml-2 font-normal text-[var(--biz-soft)]">{tile.unit && moneyIn(tile, second) ? currency : ""}{full(more)} {/deal/i.test(second) ? "deals" : heading(second).toLowerCase()}</span> : null}
              </span>
            </div>
            <div className="mt-1 h-1.5 bg-[var(--biz-rule)]">
              <div className="h-full rounded-r bg-[var(--biz-bar)]" style={{ width: `${Math.max((Math.abs(n) / top) * 100, 1)}%` }} />
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** On a phone each row is a small block: name first, then its figures. */
export function RowsTable({ tile, currency, phone }: { tile: Tile; currency: string; phone: boolean }) {
  const numeric = new Set(valueColumns(tile));
  const first = labelColumn(tile);
  const rest = tile.columns.filter((c) => c !== first);
  const [all, setAll] = useState(false);
  if (phone) {
    const count = Math.min(tile.rows.length, 10);
    return (
      <>
      <ul className="divide-y divide-[var(--biz-rule)]">
        {tile.rows.slice(0, all ? 10 : 4).map((r, i) => (
          <li key={i} className="py-3 first:pt-0">
            <p className="font-semibold">{cell(first, r[first], currency, moneyIn(tile, first))}</p>
            <dl className="mt-1 grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
              {rest.map((c) => (
                <div key={c} className="min-w-0">
                  <dt className="truncate text-[13px] text-[var(--biz-soft)]">{heading(c)}</dt>
                  <dd className="truncate tabular-nums">{cell(c, r[c], currency, moneyIn(tile, c))}</dd>
                </div>
              ))}
            </dl>
          </li>
        ))}
      </ul>
      {count > 4 ? <button className="biz-link mt-1 text-sm" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${count}`}</button> : null}
      </>
    );
  }
  return (
    <div className="overflow-x-auto">
      <table className="biz-table">
        <thead>
          <tr>
            {[first, ...rest].map((c) => <th key={c} className={numeric.has(c) ? "num" : ""}>{heading(c)}</th>)}
          </tr>
        </thead>
        <tbody>
          {tile.rows.slice(0, 10).map((r, i) => (
            <tr key={i}>
              {[first, ...rest].map((c) => <td key={c} className={numeric.has(c) ? "num" : /^\d{4}-\d{2}-\d{2}/.test(String(r[c])) ? "whitespace-nowrap" : ""}>{cell(c, r[c], currency, moneyIn(tile, c))}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
