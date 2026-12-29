import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  applyBlocked,
  applyFixes,
  CleanRefused,
  defaultPicks,
  readLook,
  startLook,
  type ApplyResult,
  type Finding,
  type ScanJob,
  type TableView,
} from "@/lib/spaceClean";
import {
  ApplyOutcome,
  LookProgress,
  SpaceCleanPanel,
  TableFindings,
  TableProgressRow,
} from "./SpaceCleanPanel";

const text = (html: string) =>
  html
    .replace(/<[^>]+>/g, " ")
    .replace(/&gt;/g, ">")
    .replace(/&lt;/g, "<")
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();

const finding = (over: Partial<Finding>): Finding => ({
  id: "x",
  kind: "extra_spaces",
  column: "city name",
  rows: 2,
  before: " Kuala Lumpur",
  after: "Kuala Lumpur",
  action: "fix",
  choices: {},
  detail: {},
  ...over,
});

const FINDINGS: Finding[] = [
  finding({ id: "duplicate_rows", kind: "duplicate_rows", column: null, rows: 1, before: "A1, KL", after: null, action: "set_aside" }),
  finding({ id: "extra_spaces:city name" }),
  finding({ id: "letter_case:city name", kind: "letter_case", rows: 1, before: "KUALA LUMPUR" }),
  finding({ id: "number_as_text:amount", kind: "number_as_text", column: "amount", rows: 19, before: "RM 1,234.50", after: "1234.5", detail: { not_read: 1 } }),
  finding({
    id: "mixed_date_order:ship date",
    kind: "mixed_date_order",
    column: "ship date",
    rows: 20,
    before: "01/02/2024",
    after: null,
    action: "ask",
    choices: { day_first: "2024-02-01", month_first: "2024-01-02" },
  }),
  finding({ id: "cancelled_lines:status", kind: "cancelled_lines", column: "status", rows: 1, before: "dibatalkan", after: null, action: "name" }),
  finding({ id: "negative_values:amount", kind: "negative_values", column: "amount", rows: 1, before: "-20", after: null, action: "name" }),
  finding({ id: "extra_spaces:城市", column: "城市", rows: 3, before: "槟城 ", after: "槟城", new_since_apply: true }),
];

const VIEW: TableView = {
  table: "bronze.orders",
  scan: {
    table: "bronze.orders",
    relation: "bronze.orders",
    rows: 20,
    columns: 7,
    findings: FINDINGS,
    not_checked: [{ kind: "spelled_several_ways", why: "needs dms#1121" }],
    scanned_at: "2026-12-27T05:00:00Z",
  },
  applied: null,
  figure: { table: "bronze.orders", table_read: "bronze.orders", rows: 20 },
  receipt: { target: "silver.orders_clean_1", state: "no_receipt_yet", runs: 0, receipt: null },
};

afterEach(() => vi.unstubAllGlobals());

describe("SpaceCleanPanel", () => {
  it("renders nothing while the flag is off", () => {
    expect(renderToStaticMarkup(createElement(SpaceCleanPanel, { spaceId: "sp-1" }))).toBe("");
  });
});

describe("the look, while it reads", () => {
  it("shows each table with the rows read so far, from the server's numbers", () => {
    const job: ScanJob = {
      job_id: "j",
      space_id: "sp-1",
      state: "running",
      tables: [
        { table: "bronze.orders", state: "done", step: "values", rows_read: 20, rows_total: 20 },
        { table: "bronze.big", state: "reading", step: "reading", rows_read: 250000, rows_total: 1000010 },
        { table: "bronze.empty", state: "waiting", step: null, rows_read: 0, rows_total: null },
      ],
    };
    const html = renderToStaticMarkup(createElement(LookProgress, { job }));
    const words = text(html);
    expect(words).toContain("Reading 3 tables, one at a time.");
    expect(words).toContain("bronze.orders Checked · 20 of 20 rows read");
    expect(words).toContain("bronze.big Reading rows · 250,000 of 1,000,010 rows read");
    expect(words).toContain("bronze.empty Waiting · Not started");
    expect(html).toContain('aria-valuenow="250000"');
    expect(html).toContain("width:25%");
  });

  it("moves calmly, and not at all with reduced motion", () => {
    const html = renderToStaticMarkup(
      createElement(TableProgressRow, {
        t: { table: "t", state: "reading", step: "reading", rows_read: 1, rows_total: 2 },
      }),
    );
    expect(html).toContain("transition-[width]");
    expect(html).toContain("motion-reduce:transition-none motion-reduce:duration-0");
    expect(html).not.toMatch(/animate-/);
  });

  it("a table that failed says what happened and what to do", () => {
    const html = renderToStaticMarkup(
      createElement(TableProgressRow, {
        t: {
          table: "bronze.x",
          state: "failed",
          step: null,
          rows_read: 0,
          rows_total: 4,
          problem: { code: "failed", said: "DMS could not finish reading this table.", fix: "Try again." },
        },
      }),
    );
    expect(text(html)).toContain("DMS could not finish reading this table.");
    expect(text(html)).toContain("Try again.");
  });
});

describe("the proposed fixes", () => {
  const html = renderToStaticMarkup(
    createElement(TableFindings, { view: VIEW, busy: false, onApply: () => undefined, onUndo: () => undefined }),
  );
  const words = text(html);

  it("names the table the Space reads and its rows", () => {
    expect(words).toContain("This Space reads: 20 rows, read from bronze.orders.");
  });

  it("lists each fix with the column, one before and after example and the rows", () => {
    expect(words).toContain("Spaces before or after values in city name");
    expect(words).toContain("2 rows will have the spaces taken off.");
    expect(words).toContain("Example: “·Kuala Lumpur” → becomes “Kuala Lumpur”");
    expect(words).toContain("Numbers kept as text in amount");
    expect(words).toContain("19 rows will be read as numbers. 1 row cannot be read and will be set aside, not emptied.");
    expect(words).toContain("“RM 1,234.50” → becomes “1234.5”");
    expect(words).toContain("1 row copy another row exactly. One copy is kept; the copy is set aside.");
  });

  it("asks how dates that read two ways are read, and does not guess", () => {
    expect(words).toContain("Dates in ship date can be read two ways");
    expect(words).toContain("Day first (2024-02-01)");
    expect(words).toContain("Month first (2024-01-02)");
    expect(html).not.toMatch(/type="radio"[^>]*checked/);
  });

  it("names cancelled and negative lines and keeps them, with nothing to tick", () => {
    expect(words).toContain("Cancelled lines in status");
    expect(words).toContain("1 row say cancelled. DMS keeps them");
    expect(words).toContain("They may be refunds or returns, so DMS keeps them.");
    expect(defaultPicks(FINDINGS).has("cancelled_lines:status")).toBe(false);
    expect(defaultPicks(FINDINGS).has("negative_values:amount")).toBe(false);
  });

  it("shows Chinese and Malay data as it is, and what is new since the last Apply", () => {
    expect(words).toContain("Spaces before or after values in 城市");
    expect(words).toContain("“槟城·” → becomes “槟城”");
    expect(words).toContain("“dibatalkan”");
    expect(words).toContain("New since you applied");
  });

  it("says what is not checked yet", () => {
    expect(words).toContain("Not checked yet: one thing spelled several ways");
    expect(words).toContain("dms#1121");
  });

  it("applies with one press, and says why it cannot yet", () => {
    // Ticked by default: the repeats, both space fixes, the case fix and the number fix.
    // Named lines are not, and the date question waits for a choice.
    expect(words).toContain("Apply 5 fixes");
    const picked = new Set(["mixed_date_order:ship date"]);
    expect(applyBlocked(FINDINGS, picked, {})).toBe("Choose day first or month first for ship date first.");
    expect(applyBlocked(FINDINGS, picked, { "mixed_date_order:ship date": "day_first" })).toBeNull();
    expect(applyBlocked(FINDINGS, new Set(), {})).toBe("Tick at least one fix.");
  });

  it("an empty table has nothing to fix", () => {
    const empty: TableView = {
      ...VIEW,
      scan: { ...VIEW.scan!, rows: 0, findings: [] },
      figure: { table: "bronze.empty", table_read: "bronze.empty", rows: 0 },
    };
    const got = text(
      renderToStaticMarkup(
        createElement(TableFindings, { view: empty, busy: false, onApply: () => undefined, onUndo: () => undefined }),
      ),
    );
    expect(got).toContain("Nothing to fix in 0 rows.");
    expect(got).not.toContain("Apply");
  });
});

describe("after Apply", () => {
  const result: ApplyResult = {
    run_id: "r1",
    table: "bronze.orders",
    kept_table: "silver.orders_clean_ab",
    aside_table: "quarantine.orders_clean_ab",
    rows_in: 20,
    rows_kept: 16,
    rows_set_aside: 4,
    set_aside: [
      { reason: "duplicate_row", column: null, rows: 1 },
      { reason: "blank_key", column: "id", rows: 1 },
      { reason: "impossible_date", column: "order-date", rows: 1 },
      { reason: "not_a_number", column: "amount", rows: 1 },
    ],
    changed: [],
    figure_before: { table: "bronze.orders", table_read: "bronze.orders", rows: 20 },
    figure_after: { table: "bronze.orders", table_read: "silver.orders_clean_ab", rows: 16 },
    receipt: {
      target: "silver.orders_clean_ab",
      state: "recorded",
      recorded_at: "2026-12-27T05:00:00Z",
      runs: 1,
      receipt: {
        run_id: "r1",
        target: "silver.orders_clean_ab",
        sources: ["bronze.orders"],
        source_rows: 20,
        passed: 16,
        quarantined: 4,
        unmatched: 0,
        reconciled: true,
        counts_by_reason: { duplicate_row: 1 },
        dedup_key: [],
        lineage: "propagate",
        table: "silver.orders_clean_ab",
        quarantine_table: "quarantine.orders_clean_ab",
      },
    },
  };
  const words = text(renderToStaticMarkup(createElement(ApplyOutcome, { result })));

  it("rows in = rows kept + rows set aside, with the reason for each", () => {
    expect(words).toContain("Rows in 20 = kept 16 + set aside 4");
    expect(words).toContain("1 row set aside: a copy of another row");
    expect(words).toContain("1 row set aside: no id");
    expect(words).toContain("1 row set aside: order-date is a date that cannot be right");
    expect(words).toContain("1 row set aside: amount is not a number");
    expect(words).toContain("bronze.orders itself was not changed.");
  });

  it("names the table read before and now, and shows the promote receipt", () => {
    expect(words).toContain("Before: 20 rows, read from bronze.orders.");
    expect(words).toContain("Now: 16 rows, read from silver.orders_clean_ab.");
    expect(words).toContain("20 -> 16 + 4");
  });
});

describe("the calls", () => {
  it("posts the chosen fixes and choices to the Space's own route", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ rows_in: 1 }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await applyFixes("sp 1", "bronze.orders", ["duplicate_rows"], { a: "day_first" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/spaces/sp%201/clean/apply",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ table: "bronze.orders", fixes: ["duplicate_rows"], choices: { a: "day_first" } }),
      }),
    );
  });

  it("a refusal is the server's sentence, never a raw code", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({ detail: { code: "lake_busy", said: "The data is being copied right now, so nothing was changed.", fix: "Try again in a minute." } }),
          { status: 409 },
        ),
      ),
    );
    await expect(startLook("sp-1")).rejects.toThrow("The data is being copied right now, so nothing was changed. Try again in a minute.");
  });

  it("no answer at all still ends in one plain sentence", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => Promise.reject(new TypeError("network"))));
    const got = await readLook("sp-1", "j").catch((e: unknown) => e);
    expect(got).toBeInstanceOf(CleanRefused);
    expect((got as CleanRefused).problem.said).toBe("DMS did not answer, so nothing was changed.");
  });

  it("a steward refusal says who may do it", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "steward_grant_required" }), { status: 403 })));
    await expect(startLook("sp-1")).rejects.toThrow("Only a steward may clean a Space's data.");
  });
});
