import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * LANE 11: figure to rows, refusal evidence, path view.
 * Fake API uses lane 10 shapes from dms#852 (token, figure_ref, offset, limit).
 * No model call.
 */

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const ROWS = Array.from({ length: 40 }, (_, i) => ({
  location_id: `L${i + 1}`,
  name: `Site ${i + 1}`,
  amount: (i + 1) * 10,
}));

function envelope(over: Record<string, unknown> = {}) {
  return {
    answer_id: "ans_proof",
    text: "Spend is RM 10.00 in MY.",
    badge: "L2_VALIDATED",
    abstained: false,
    assumptions: [],
    values: [{ id: "v_spend", value: 10, label: "MY spend" }],
    rows: [
      { country: "MY", spend: 10 },
      { country: "SG", spend: 4 },
    ],
    chart: { kind: "bar", x: "country", y: "spend", title: "Spend" },
    contributing_sources: [{ ref_id: "src_1", container: "sales", kind: "xlsx", row_count: 40, contribution: 1 }],
    as_of: "2026-12-02T00:00:00Z",
    sql_used: "SELECT country, spend FROM sales",
    figure_drill: [{ figure_ref: "v_spend", token: "dt_fig_spend", row_count: 40 }],
    ask_stages: [
      { stage: "understand", t_ms: 20, status: "done" },
      { stage: "retrieve", t_ms: 80, status: "done" },
      { stage: "write", t_ms: 140, status: "done" },
      { stage: "validate", t_ms: 180, status: "done" },
      { stage: "run", t_ms: 240, status: "done" },
      { stage: "check", t_ms: 280, status: "done" },
    ],
    ...over,
  };
}

const REFUSAL_TODAY = envelope({
  answer_id: "ans_refuse",
  text: "That table is not shared with this Space.",
  badge: "ABSTAIN",
  abstained: true,
  values: [],
  rows: [],
  chart: undefined,
  figure_drill: [],
  sql_used: null,
});

const REFUSAL_EVIDENCE = {
  ...REFUSAL_TODAY,
  answer_id: "ans_refuse_ev",
  refusal_evidence: [
    {
      code: "missing_key",
      label: "596 of 7,433 rows point at a missing location",
      numerator: 596,
      denominator: 7433,
      source_table: "stock",
      source_column: "location_id",
    },
  ],
};

async function install(
  page: Page,
  opts: { figureDrill: boolean; ask: Record<string, unknown> },
): Promise<{ drillBodies: Record<string, unknown>[] }> {
  const drillBodies: Record<string, unknown>[] = [];
  await page.route("**/api/**", async (route: Route) => {
    const url = route.request().url();
    const method = route.request().method();
    if (url.includes("/v1/features")) {
      await route.fulfill({
        json: {
          ready_guide: false,
          sign: false,
          insight_proof: false,
          gov_console: false,
          actions: false,
          figure_drill: opts.figureDrill,
        },
      });
      return;
    }
    if (method === "POST" && url.includes("/v1/chat/ask") && !url.includes("/confirm")) {
      await route.fulfill({ json: opts.ask });
      return;
    }
    if (method === "POST" && url.includes("/v1/chat/drillthrough")) {
      const body = JSON.parse(route.request().postData() || "{}") as Record<string, unknown>;
      drillBodies.push(body);
      const offset = typeof body.offset === "number" ? body.offset : 0;
      const limit = typeof body.limit === "number" ? body.limit : 25;
      await route.fulfill({
        json: {
          rows: ROWS.slice(offset, offset + limit),
          total: ROWS.length,
          offset,
          limit,
          columns: ["location_id", "amount"],
          label_columns: [{ column: "location_id", label: "name", relation: "locations" }],
          permalink_token: `dth1.fake.${offset}`,
        },
      });
      return;
    }
    if (url.includes("/health")) {
      await route.fulfill({
        json: {
          status: "ok",
          ask_mode: "live",
          demo_fallback: false,
          database_configured: false,
          backend: "memory",
          dependencies: {
            cortex: { ok: true, contract_routes: true },
            openvault: { ok: true, trust: { jwks_ok: true } },
          },
        },
      });
      return;
    }
    if (url.includes("/v1/spaces")) {
      await route.fulfill({ json: { spaces: [FINANCE], persisted: false } });
      return;
    }
    if (url.includes("/v1/library/tree")) {
      await route.fulfill({
        json: { space_id: FINANCE.id, space_name: FINANCE.name, nodes: [] },
      });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  return { drillBodies };
}

async function askOnce(page: Page) {
  await page.goto("/");
  await expect(page.getByPlaceholder(/Ask about your data/i)).toBeVisible();
  await page.getByPlaceholder(/Ask about your data/i).fill("How much did we spend");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

test.describe("proof-refusal-path-ui", () => {
  test("click a figure, see page 1 of its rows and a total, then page 2", async ({ page }) => {
    const { drillBodies } = await install(page, { figureDrill: true, ask: envelope() });
    await askOnce(page);
    await expect(page.getByTestId("answer-path")).toBeVisible();
    await expect(page.getByTestId("answer-path")).toContainText("understood the question");
    await expect(page.getByTestId("proof-panel")).toBeVisible();
    await page.getByTestId("answer-text").getByTestId("figure-drill").click();
    const rows = page.getByTestId("figure-rows");
    await expect(rows).toBeVisible();
    await expect(page.getByTestId("figure-rows-total")).toContainText("40 rows");
    await expect(page.getByTestId("figure-rows-page")).toContainText("Page 1 of 2");
    await expect(rows.getByText("Site 1", { exact: true })).toBeVisible();
    expect(drillBodies[0]).toMatchObject({
      token: "dt_fig_spend",
      figure_ref: "v_spend",
      offset: 0,
      limit: 25,
    });
    expect(drillBodies[0]).not.toHaveProperty("filter");
    await rows.getByRole("button", { name: "Next" }).click();
    await expect(page.getByTestId("figure-rows-page")).toContainText("Page 2 of 2");
    await expect(rows.getByText("Site 26", { exact: true })).toBeVisible();
    const page2 = [...drillBodies].reverse().find((body) => body.offset === 25);
    expect(page2).toMatchObject({ offset: 25, limit: 25, figure_ref: "v_spend", token: "dt_fig_spend" });
    expect(page2).not.toHaveProperty("filter");
  });

  test("Data tab figure opens the same rows view", async ({ page }) => {
    await install(page, { figureDrill: true, ask: envelope() });
    await askOnce(page);
    await page.locator('[data-proof-data="true"]').click();
    await expect(page.getByTestId("figure-rows")).toBeVisible();
    await expect(page.getByTestId("figure-rows-total")).toContainText("40 rows");
  });

  test("refusal with evidence shows the sentences", async ({ page }) => {
    await install(page, { figureDrill: true, ask: REFUSAL_EVIDENCE });
    await askOnce(page);
    await expect(page.getByTestId("refusal-evidence")).toBeVisible();
    await expect(page.getByTestId("refusal-evidence-item")).toContainText(
      "596 of 7,433 rows point at a missing location",
    );
  });

  test("refusal without evidence shows today's text", async ({ page }) => {
    await install(page, { figureDrill: true, ask: REFUSAL_TODAY });
    await askOnce(page);
    await expect(page.getByTestId("abstain-reason")).toBeVisible();
    await expect(page.getByTestId("refusal-evidence")).toHaveCount(0);
    await expect(page.getByTestId("abstain-label")).toContainText("not shared");
  });

  test("chart bar with no matching figure_ref does not open rows", async ({ page }) => {
    await install(page, { figureDrill: true, ask: envelope() });
    await askOnce(page);
    const chart = page.locator("[data-answer-chart]").getByTestId("answer-chart");
    await expect(chart).toBeVisible();
    await chart.getByRole("button", { name: /^MY:/ }).click();
    await expect(page.getByTestId("figure-rows")).toHaveCount(0);
    await chart.getByRole("button", { name: /^SG:/ }).click();
    await expect(page.getByTestId("figure-rows")).toHaveCount(0);
  });

  test("flag off: no proof panel, no figure-drill rows view", async ({ page }) => {
    await install(page, { figureDrill: false, ask: envelope() });
    await askOnce(page);
    await expect(page.getByTestId("answer-text")).toBeVisible();
    await expect(page.getByTestId("proof-panel")).toHaveCount(0);
    await expect(page.getByTestId("answer-path")).toHaveCount(0);
    await expect(page.getByTestId("figure-drill")).toHaveCount(0);
  });

  test("mobile 390x844: rows view is a 44px one-handed sheet", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await install(page, { figureDrill: true, ask: envelope() });
    await askOnce(page);
    await page.getByTestId("answer-text").getByTestId("figure-drill").click();
    const sheet = page.getByTestId("figure-rows");
    await expect(sheet).toBeVisible();
    const box = await sheet.boundingBox();
    expect(box).toBeTruthy();
    expect(box!.y + box!.height).toBeGreaterThan(844 - 80);
    const next = sheet.getByRole("button", { name: "Next" });
    const nextBox = await next.boundingBox();
    expect(nextBox).toBeTruthy();
    expect(nextBox!.height).toBeGreaterThanOrEqual(44);
    const close = sheet.getByTestId("figure-rows-close");
    const closeBox = await close.boundingBox();
    expect(closeBox).toBeTruthy();
    expect(closeBox!.height).toBeGreaterThanOrEqual(44);
  });
});
