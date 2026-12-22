import { useState } from "react";
import { figure, full, labelColumn, moneyIn, periodKey, periodName, runningPeriod, short, valueColumns, type Tile } from "@/lib/business";
import { useIsLg } from "@/lib/viewport";

/** One bar for each month or week. Sales can hold their profit inside: one scale, part of a whole. */
export function SeriesChart({ sales, profit, currency, noun = "Sales" }: { sales: Tile; profit?: Tile; currency: string; noun?: string }) {
  const isLg = useIsLg();
  const [at, setAt] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  const [name, value] = [labelColumn(sales), valueColumns(sales)[0]];
  const sign = moneyIn(sales, value) ? currency : "";
  const inner = profit ? { name: labelColumn(profit), value: valueColumns(profit)[0] } : null;
  const profitBy = new Map(
    (inner ? profit!.rows : []).map((r) => [String(r[inner!.name]).slice(0, 7), figure(r[inner!.value]) ?? 0]),
  );
  const data = sales.rows.slice(isLg ? -24 : -12).map((r) => {
    const month = periodKey(sales, r[name]);
    return { month, sales: figure(r[value]) ?? 0, profit: profitBy.get(month) };
  });
  const [W, H, L, B] = isLg ? [760, 250, 46, 24] : [350, 200, 40, 22];
  const top = Math.max(...data.map((d) => d.sales), 1);
  const step = [1, 2, 2.5, 5, 10].map((m) => m * 10 ** Math.floor(Math.log10(top / 3))).find((s) => top / s <= 4) ?? top;
  const max = Math.ceil(top / step) * step;
  const slot = (W - L) / Math.max(data.length, 1);
  const bar = Math.min(slot * 0.68, 26);
  const y = (n: number) => 8 + (H - B - 8) * (1 - Math.max(n, 0) / max);
  const path = (x: number, n: number) => {
    const [t, b] = [y(n), H - B];
    const r = Math.min(4, bar / 2, Math.max(b - t, 0));
    return `M${x} ${b}V${t + r}Q${x} ${t} ${x + r} ${t}H${x + bar - r}Q${x + bar} ${t} ${x + bar} ${t + r}V${b}Z`;
  };
  const seen = data[at ?? data.length - 1];
  const thisMonth = runningPeriod(sales);

  return (
    <div>
      <div className="flex min-h-11 flex-wrap items-baseline justify-between gap-x-6 gap-y-1">
        {seen ? (
          <p className="text-sm" aria-live="polite">
            <span className="font-semibold">{periodName(seen.month, true).replace(/^the week/, "The week")}</span>
            {seen.month === thisMonth ? " so far" : ""}: {noun.toLowerCase()} {sign}
            {full(Math.round(seen.sales))}
            {seen.profit !== undefined ? `, profit ${currency}${full(Math.round(seen.profit))}` : ""}
          </p>
        ) : null}
        <div className="flex items-center gap-4 text-sm text-[var(--biz-soft)]">
          {inner ? (
            <>
              <span className="inline-flex items-center gap-1.5"><i className="h-2.5 w-2.5 bg-[var(--biz-bar)]" />{noun}</span>
              <span className="inline-flex items-center gap-1.5"><i className="h-2.5 w-2.5 bg-[var(--biz-bar-in)]" />Gross profit</span>
            </>
          ) : null}
          <button type="button" className="biz-link" onClick={() => setTable(!table)}>
            {table ? "Show chart" : "Show table"}
          </button>
        </div>
      </div>
      {table ? (
        <div className="mt-2 max-h-64 overflow-auto">
          <table className="biz-table">
            <thead><tr><th>{sales.every === "week" ? "Week of" : "Month"}</th><th className="num">{noun}</th>{inner ? <th className="num">Gross profit</th> : null}</tr></thead>
            <tbody>
              {[...data].reverse().map((d) => (
                <tr key={d.month}>
                  <td>{periodName(d.month, true).replace(/^the week of /, "")}</td>
                  <td className="num">{sign}{full(Math.round(d.sales))}</td>
                  {inner ? <td className="num">{d.profit === undefined ? "none" : currency + full(Math.round(d.profit))}</td> : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="mt-1 block w-full"
          role="img"
          aria-label={`${sales.title}, ${data.length} ${sales.every ?? "month"}s. Use Show table for every figure.`}
          onPointerLeave={() => setAt(null)}
        >
          {Array.from({ length: Math.round(max / step) + 1 }, (_, i) => i * step).map((n) => (
            <g key={n}>
              <line x1={L} x2={W} y1={y(n)} y2={y(n)} stroke="var(--biz-rule)" />
              <text x={L - 8} y={y(n) + 4} textAnchor="end" fontSize="12" fill="var(--biz-soft)">{short(n)}</text>
            </g>
          ))}
          {data.map((d, i) => {
            const x = L + slot * i + (slot - bar) / 2;
            const jan = d.month.length === 7 && d.month.endsWith("-01");
            const every = isLg ? 3 : 2;
            return (
              <g key={d.month} onPointerEnter={() => setAt(i)} onPointerDown={() => setAt(i)}>
                <rect x={L + slot * i} y={0} width={slot} height={H} fill={at === i ? "var(--biz-hover)" : "transparent"} />
                <path d={path(x, d.sales)} fill="var(--biz-bar)" opacity={d.month === thisMonth ? 0.55 : 1} />
                {d.profit !== undefined && d.profit > 0 ? <path d={path(x, d.profit)} fill="var(--biz-bar-in)" opacity={d.month === thisMonth ? 0.55 : 1} /> : null}
                {i % every === 0 ? (
                  <text x={x + bar / 2} y={H - 6} textAnchor="middle" fontSize="12" fill="var(--biz-soft)">
                    {jan ? d.month.slice(0, 4) : periodName(d.month)}
                  </text>
                ) : null}
              </g>
            );
          })}
        </svg>
      )}
    </div>
  );
}
