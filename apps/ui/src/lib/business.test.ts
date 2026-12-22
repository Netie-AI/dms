import { describe, expect, it } from "vitest";
import {
  cell, currencyOf, figure, isMoney, kpis, labelColumn, moneyIn, outcome, periodName, runningPeriod, pool, short, valueColumns, type Action, type Tile,
} from "./business";

const tile = (over: Partial<Tile>): Tile => ({
  id: "t", group: "sales", kind: "rank", title: "T", question: "q", needs: "n",
  status: "ok", columns: [], rows: [], sql: "", ...over,
});
const series = (rows: [string, number][]) =>
  tile({ id: "sales_by_month", kind: "series", columns: ["month", "sales"], sql: "sum(x_rm)", rows: rows.map(([month, sales]) => ({ month, sales })) });

describe("business figures", () => {
  it("reads decimals sent as text, and leaves dates and codes alone", () => {
    expect([figure("12.50"), figure(3), figure("2026-01"), figure("00123"), figure("")]).toEqual([12.5, 3, null, null, null]);
  });
  it("finds the name and the figure whichever comes first", () => {
    const t = tile({ columns: ["value_rm", "stage"], rows: [{ value_rm: 9, stage: "Quoted" }] });
    expect([labelColumn(t), valueColumns(t)]).toEqual(["stage", ["value_rm"]]);
  });
  it("compares the last finished month, not the one still running", () => {
    const [k] = kpis([series([["2026-10", 200], ["2026-11", 150], ["2026-12", 20]])], new Date(2026, 11, 21));
    expect(k.label).toBe("Sales, November 2026");
    expect(k.value).toBe("RM 150");
    expect(k.note).toBe("down 25% on October 2026");
    expect(k.bad).toBe(true);
  });
  it("has no headline figure for a tile that is not ok", () => {
    expect(kpis([{ ...series([["2026-10", 200]]), status: "missing" }])).toEqual([]);
    expect(kpis([series([])])).toEqual([]);
  });
  it("shows RM only when the data says RM", () => {
    expect(currencyOf([tile({ sql: "select amount_rm from t" })])).toBe("RM ");
    expect(currencyOf([tile({ sql: "select amount from t" })])).toBe("");
  });
  it("does not put money on a count", () => {
    expect([isMoney("overdue_amount"), isMoney("overdue_invoices"), isMoney("total_value_rm")]).toEqual([true, false, true]);
    expect(cell("overdue_invoices", 4, "RM ")).toBe("4");
    expect(cell("sales_rm", "1234.6", "RM ")).toBe("RM 1,235");
    expect(cell("received_on", null, "RM ")).toBe("none");
  });
  it("shortens without lying", () => {
    expect([short(950), short(12_345), short(1_234_567)]).toEqual(["950", "12k", "1.23m"]);
  });
  it("runs every job, never more than the width at once", async () => {
    let live = 0, most = 0;
    const done: number[] = [];
    await pool([1, 2, 3, 4, 5], 2, async (n) => {
      most = Math.max(most, ++live);
      await new Promise((r) => setTimeout(r, 2));
      live--; done.push(n);
    });
    expect([done.sort(), most]).toEqual([[1, 2, 3, 4, 5], 2]);
  });
});

describe("outcome", () => {
  const base: Action = { id: "a", headline: "h", do_next: "d", tile: "overdue_customers", subject: "Beta", column: "overdue_rm", before: 250, now: 250, gone: false, started_at: 1 };
  it("shows the figure then and now and claims no cause", () => {
    expect(outcome(base, undefined, "RM ")).toBe("RM 250 when you started. No change yet.");
    expect(outcome({ ...base, now: 90 }, undefined, "RM ")).toBe("RM 250 when you started, RM 90 now.");
    expect(outcome({ ...base, now: null, gone: true }, undefined, "RM ")).toBe('Was RM 250. Beta is no longer in "the list".');
    // A renamed customer: the figure is unknown, so it is neither gone nor unchanged.
    const lost = outcome({ ...base, now: null, lost: true }, undefined, "RM ");
    expect(lost).toContain("cannot be found in your data now");
    expect(lost).not.toMatch(/no longer in|No change/);
    expect(outcome({ ...base, before: null, now: null }, undefined, "RM ")).toMatch(/^No single figure/);
  });
});

describe("the service page", () => {
  const weeks = tile({
    id: "work_by_week", kind: "series", unit: "count", every: "week", columns: ["week_start", "total_finished"],
    rows: [["2026-12-07", 4], ["2026-12-14", 5], ["2026-12-21", 1]].map(([week_start, total_finished]) => ({ week_start, total_finished })),
  });
  it("compares the last finished week, and a count takes no money sign", () => {
    const paid = tile({ id: "money_in_by_month", kind: "series", unit: "money", sql: "sum(amount_myr)", columns: ["month", "received"], rows: [{ month: "2026-11", received: 900 }] });
    const [work, money] = kpis([weeks, paid], new Date(2026, 11, 22));
    expect([work.label, work.value, work.note]).toEqual(["Finished, the week of 14 Dec 2026", "5", "up 25% on the week of 7 Dec 2026"]);
    expect(money.value).toBe("RM 900");
  });
  it("knows which week is running, also on a Sunday", () => {
    expect([runningPeriod(weeks, new Date(2026, 11, 21)), runningPeriod(weeks, new Date(2026, 11, 27))]).toEqual(["2026-12-21", "2026-12-21"]);
    // Read on a Friday: that week was not finished, however late the page is opened.
    expect(runningPeriod({ ...weeks, as_of: "2026-12-18" }, new Date(2027, 0, 9))).toBe("2026-12-14");
    expect([periodName("2026-12-14"), periodName("2026-12")]).toEqual(["14 Dec", "Dec"]);
  });
  it("reads money by what the tile says, not only by the column name", () => {
    expect([isMoney("total_finished"), moneyIn(weeks, "total_finished")]).toEqual([true, false]);
    const leads = tile({ unit: "count", columns: ["stage", "leads", "total_value_myr"], rows: [{ stage: "new", leads: 2, total_value_myr: 9 }] });
    expect([moneyIn(leads, "leads"), moneyIn(leads, "total_value_myr")]).toEqual([false, true]);
    const spent = tile({ unit: "money", columns: ["supplier", "spent"], rows: [{ supplier: "A", spent: 9 }] });
    expect([isMoney("spent"), moneyIn(spent, "spent")]).toEqual([false, true]);
  });
  it("shows more spending as the bad direction", () => {
    const spent = tile({ id: "spending_by_month", kind: "series", unit: "money", columns: ["month", "spent"], rows: [{ month: "2026-10", spent: 100 }, { month: "2026-11", spent: 150 }] });
    expect(kpis([spent], new Date(2026, 11, 22))[0].bad).toBe(true);
  });
});
