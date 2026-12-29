import { expect, test, type Page } from "@playwright/test";

/**
 * SPACE-CLEAN-01: the cleaning panel at 390 px and 1440 px, by keyboard, with and
 * without reduced motion. The API is mocked; the numbers on screen are the mock's.
 */

const SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc";

const FINDINGS = [
  {
    id: "duplicate_rows",
    kind: "duplicate_rows",
    column: null,
    rows: 1,
    before: "A1, Kuala Lumpur",
    after: null,
    action: "set_aside",
    choices: {},
    detail: {},
  },
  {
    id: "extra_spaces:city name",
    kind: "extra_spaces",
    column: "city name",
    rows: 2,
    before: " Kuala Lumpur",
    after: "Kuala Lumpur",
    action: "fix",
    choices: {},
    detail: {},
  },
  {
    id: "mixed_date_order:ship date",
    kind: "mixed_date_order",
    column: "ship date",
    rows: 20,
    before: "01/02/2024",
    after: null,
    action: "ask",
    choices: { day_first: "2024-02-01", month_first: "2024-01-02" },
    detail: {},
  },
  {
    id: "extra_spaces:城市",
    kind: "extra_spaces",
    column: "城市",
    rows: 3,
    before: "槟城 ",
    after: "槟城",
    action: "fix",
    choices: {},
    detail: {},
  },
];

const SCAN = {
  table: "bronze.orders",
  relation: "bronze.orders",
  rows: 20,
  columns: 7,
  findings: FINDINGS,
  not_checked: [{ kind: "spelled_several_ways", why: "needs dms#1121" }],
  scanned_at: "2026-12-27T05:00:00Z",
};

const RUNNING = {
  job_id: "job1",
  space_id: SPACE,
  state: "running",
  tables: [
    { table: "bronze.orders", state: "reading", step: "reading", rows_read: 250000, rows_total: 1000010 },
    { table: "bronze.empty", state: "waiting", step: null, rows_read: 0, rows_total: null },
  ],
};

const DONE = {
  job_id: "job1",
  space_id: SPACE,
  state: "done",
  tables: [
    { table: "bronze.orders", state: "done", step: "values", rows_read: 20, rows_total: 20, result: SCAN },
    {
      table: "bronze.empty",
      state: "done",
      step: "counted",
      rows_read: 0,
      rows_total: 0,
      result: { ...SCAN, table: "bronze.empty", relation: "bronze.empty", rows: 0, findings: [] },
    },
  ],
};

const VIEW = {
  table: "bronze.orders",
  scan: SCAN,
  applied: null,
  figure: { table: "bronze.orders", table_read: "bronze.orders", rows: 20 },
  receipt: { target: "silver.orders_clean_ab", state: "no_receipt_yet", runs: 0, receipt: null },
};

const APPLIED = {
  run_id: "r1",
  table: "bronze.orders",
  kept_table: "silver.orders_clean_ab",
  aside_table: "quarantine.orders_clean_ab",
  rows_in: 20,
  rows_kept: 19,
  rows_set_aside: 1,
  set_aside: [{ reason: "duplicate_row", column: null, rows: 1 }],
  changed: [],
  figure_before: { table: "bronze.orders", table_read: "bronze.orders", rows: 20 },
  figure_after: { table: "bronze.orders", table_read: "silver.orders_clean_ab", rows: 19 },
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
      passed: 19,
      quarantined: 1,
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

async function install(page: Page, posted: unknown[]) {
  let polls = 0;
  let applied = false;
  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = req.url();
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (url.includes("/v1/features")) return json({ space_clean: true, sources_page: false });
    if (url.includes("/health")) {
      return json({ status: "ok", ask_mode: "live", demo_fallback: false, database_configured: false, backend: "memory" });
    }
    if (url.includes("/clean/scans") && req.method() === "POST") return json(RUNNING, 202);
    if (url.includes("/clean/scans/")) {
      polls += 1;
      return json(polls < 2 ? RUNNING : DONE);
    }
    if (url.includes("/clean/table")) {
      return json(
        applied
          ? { ...VIEW, applied: { state: "applied", run_id: "r1", fixes: [], new_findings: [], applied_at: null, undone_at: null, actor: "s" }, figure: APPLIED.figure_after }
          : VIEW,
      );
    }
    if (url.includes("/clean/apply")) {
      posted.push(JSON.parse(req.postData() ?? "{}"));
      applied = true;
      return json(APPLIED);
    }
    const path = new URL(url).pathname;
    if (path === "/api/v1/spaces") {
      return json({ spaces: [{ id: SPACE, name: "Finance", source_count: 1, member_count: 1 }], persisted: true });
    }
    if (path.endsWith("/sources")) return json({ sources: [] });
    if (path === "/api/v1/library/tree") return json({ space_id: SPACE, space_name: "Finance", nodes: [] });
    if (path.startsWith("/api/v1/ontology")) {
      return json({ ok: false, reason: "empty_store", hint: "This Space has no approved ontology yet." });
    }
    if (path === "/api/v1/runs") return json({ runs: [], counts: {}, configured: true });
    if (path === "/api/v1/audit/ledger" || path === "/api/v1/amend/proposals") return json([]);
    if (path.endsWith("/status") || path === "/api/v1/catalog") return json({ detail: "Not Found" }, 404);
    return json({});
  });
}

for (const width of [390, 1440]) {
  test(`SPACE-CLEAN-01 at ${width} px: look, choose, apply by keyboard`, async ({ page }) => {
    const posted: unknown[] = [];
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await install(page, posted);
    await page.goto("/studio");
    if (width < 1024) {
      // On a phone the sources area sits behind the existing "Sources" toggle.
      const toggle = page.getByTestId("studio-sources-toggle");
      await toggle.focus();
      await page.keyboard.press("Enter");
    }
    const panel = page.getByTestId("space-clean");
    await expect(panel).toBeVisible();

    const look = panel.getByRole("button", { name: "Look at the data" });
    await look.focus();
    await page.keyboard.press("Enter");
    await expect(panel.getByText("250,000 of 1,000,010 rows read")).toBeVisible();
    await expect(panel.getByText("Waiting · Not started")).toBeVisible();
    await expect(panel.getByText("20 of 20 rows read")).toBeVisible();

    await expect(panel.getByText("This Space reads: 20 rows, read from bronze.orders.")).toBeVisible();
    await expect(panel.getByText("Spaces before or after values in 城市")).toBeVisible();
    await expect(panel.getByText("Dates in ship date can be read two ways")).toBeVisible();

    // No sideways scroll: the panel fits the screen.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `test-results/space-clean-${width}.png`, fullPage: true });

    await panel.getByRole("radio", { name: /Day first/ }).check();
    const apply = panel.getByRole("button", { name: "Apply 4 fixes" });
    await apply.focus();
    await page.keyboard.press("Enter");
    await expect(panel.getByTestId("clean-conservation")).toHaveText("Rows in 20 = kept 19 + set aside 1");
    await expect(panel.getByText("Now: 19 rows, read from silver.orders_clean_ab.")).toBeVisible();
    await expect(panel.getByRole("button", { name: "Undo the cleaning" })).toBeVisible();
    expect(posted).toEqual([
      {
        table: "bronze.orders",
        fixes: ["duplicate_rows", "extra_spaces:city name", "extra_spaces:城市", "mixed_date_order:ship date"],
        choices: { "mixed_date_order:ship date": "day_first" },
      },
    ]);
  });
}

test("SPACE-CLEAN-01: no motion with reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await install(page, []);
  await page.goto("/studio");
  await page.getByRole("button", { name: "Look at the data" }).click();
  const bar = page.locator('[role="progressbar"] > div').first();
  await expect(bar).toBeVisible();
  const style = await bar.evaluate((el) => {
    const s = getComputedStyle(el);
    return { property: s.transitionProperty, duration: s.transitionDuration };
  });
  expect(style).toEqual({ property: "none", duration: "0s" });
});
