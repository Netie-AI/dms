import { expect, test, type Page } from "@playwright/test";

/**
 * The chat Forecast block on a phone (390 px) and a laptop (1440 px), with a mocked API.
 * The answer carries forecast_request; the block starts one run and reads the record the
 * server wrote. Asserts what the person sees: no label on another, a value scale, no
 * sideways scroll, the keyboard readout, and the plain wording.
 */

const SPACE = {
  id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
  name: "Sales",
  source_count: 1,
  member_count: 1,
};

function month(i: number): string {
  return `${2022 + Math.floor(i / 12)}-${String((i % 12) + 1).padStart(2, "0")}`;
}

const HISTORY = Array.from({ length: 36 }, (_, i) => ({
  month: `${month(i)}-01`,
  net_goods_revenue: Math.round((1_000_000 + 25_000 * i + 180_000 * Math.sin((2 * Math.PI * (i + 1)) / 12)) * 100) / 100,
}));

const SQL =
  "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, SUM(amount) AS net_goods_revenue FROM bronze.sales GROUP BY 1 ORDER BY 1";

const ENVELOPE = {
  answer_id: "ans_forecast_e2e",
  text: "Monthly history, 36 rows. The forecast block is below.",
  badge: "AI_SQL_RAN",
  abstained: false,
  assumptions: [],
  values: [],
  rows: HISTORY,
  sql_used: SQL,
  space_id: SPACE.id,
  contributing_sources: [],
  as_of: "2026-12-27T00:00:00Z",
  forecast_request: { month_column: "month", value_column: "net_goods_revenue", months_ahead: 3, sql: SQL },
};

const HELD = ["2024-10", "2024-11", "2024-12"];

const RUN = {
  run_id: "f".repeat(32),
  status: "succeeded",
  sql: SQL,
  sql_author: "model",
  script: { file: "ml_forecast_script.py", author: "netie", sha256: "ab12cd", source: "def forecast(rows):\n    ...\n" },
  call: "forecast(rows, month='month', value='net_goods_revenue', months_ahead=3, first_day='2022-01-01', last_day='2024-12-29')",
  dates: { column: "sold_on", first_day: "2022-01-01", last_day: "2024-12-29" },
  steps: [
    { name: "read_history", status: "done", ms: 12, result: { rows_read: 36 } },
    { name: "read_dates", status: "done", ms: 3, result: { column: "sold_on", first_day: "2022-01-01", last_day: "2024-12-29" } },
    { name: "clean", status: "done", ms: 1, result: { full_months: 36, first: "2022-01", last: "2024-12", part_months: [{ month: "2024-12", used: true }] } },
    { name: "pick", status: "done", ms: 0.2, result: { why: "Straight trend line was less off than the best simple guess." } },
  ],
  output: {
    status: "forecast",
    rows_read: 36,
    months: { first: "2022-01", last: "2024-12", count: 36 },
    part_months: [{ month: "2024-12", edge: "end", day: "2024-12-29", missing_days: 2, used: true }],
    days_known: true,
    baseline: "same_month_last_year",
    winner: "trend_line",
    why: "Straight trend line was off by 40,000.00 on average on the months used to test it, Oct to Dec 2024, less than the best simple guess's 90,000.00.",
    range_rule: "forecast plus or minus 1.96 x the root mean square miss on the test months",
  },
  sentence: "Net goods revenue is likely to be about 1,950,000 in Jan 2025, 1,975,000 in Feb and 2,000,000 in Mar.",
  range_sentence: "The likely range is 1,870,000 to 2,030,000 in Jan 2025, 1,895,000 to 2,055,000 in Feb and 1,920,000 to 2,080,000 in Mar.",
  sure: ["Tested on Oct to Dec 2024: it was off by 40,000.00 on average.", "The best simple guess was off by 90,000.00."],
  rows: [
    ...HISTORY.map((r) => {
      const m = r.month.slice(0, 7);
      const held = HELD.includes(m);
      return { month: m, part: held ? "held_out" : "history", actual: r.net_goods_revenue, forecast: held ? r.net_goods_revenue + 30_000 : null, low: null, high: null };
    }),
    { month: "2025-01", part: "forecast", actual: null, forecast: 1_950_000, low: 1_870_000, high: 2_030_000 },
    { month: "2025-02", part: "forecast", actual: null, forecast: 1_975_000, low: 1_895_000, high: 2_055_000 },
    { month: "2025-03", part: "forecast", actual: null, forecast: 2_000_000, low: 1_920_000, high: 2_080_000 },
  ],
  model_rows: [
    { model: "Simple guess: same month last year", name: "same_month_last_year", role: "baseline", status: "ran", held_out_miss: 90_000, held_out_months: "Oct to Dec 2024", picked: false },
    { model: "Straight trend line", name: "trend_line", role: "candidate", status: "ran", held_out_miss: 40_000, held_out_months: "Oct to Dec 2024", picked: true },
  ],
  notes: ["Dec 2024 may be a part month: its data ends on 29 Dec 2024, 2 days before the month ends. It was used as a full month."],
  score_note: "The model was picked on these same 3 months, so it may be further off than this on new months.",
};

async function mockApi(page: Page, starts: string[]): Promise<void> {
  await page.route("**/api/**", async (route) => {
    const url = route.request().url();
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (url.includes("/v1/chat/ask")) return json(ENVELOPE);
    if (url.includes("/v1/studio/ml/forecasts")) {
      starts.push(route.request().postData() ?? "");
      return json({ run_id: RUN.run_id, status: "queued" }, 202);
    }
    if (url.includes("/v1/studio/ml/runs/")) return json(RUN);
    if (url.includes("/v1/studio/ask/") && url.includes("/events")) {
      return route.fulfill({ status: 404, contentType: "application/json", body: '{"detail":"ask_not_found"}' });
    }
    if (url.includes("/health")) {
      return json({
        status: "ok",
        ask_mode: "live",
        demo_fallback: false,
        database_configured: false,
        backend: "memory",
        dependencies: { cortex: { ok: true, contract_routes: true }, openvault: { ok: true, trust: { jwks_ok: true } } },
      });
    }
    if (url.includes("/v1/spaces")) return json({ spaces: [SPACE], persisted: false });
    if (url.includes("/v1/library/tree") || url.includes("/v1/studio/verified-queries")) {
      return json({ nodes: [], items: [] });
    }
    if (url.includes("/status")) return json({ enabled: false });
    return json({});
  });
}

for (const width of [390, 1440]) {
  test(`the Forecast block at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ reducedMotion: "reduce" });
    const starts: string[] = [];
    await mockApi(page, starts);
    await page.goto("/");
    const ask = page.getByRole("button", { name: "Top 5 selling SKUs by revenue" });
    await expect(ask).toBeVisible();
    await ask.click();
    const card = page.getByTestId("forecast-card").first();
    await expect(card).toBeVisible();
    await expect(card.getByTestId("forecast-sentence")).toHaveText(RUN.sentence);
    await expect(card.getByTestId("forecast-note")).toHaveText(RUN.notes[0]);
    await expect(card.getByTestId("forecast-range")).toHaveText(RUN.range_sentence);
    await expect(card.getByTestId("forecast-sure")).toContainText(`How sure is this?${RUN.sure[0]}${RUN.sure[1]}`);
    await expect(card.getByTestId("forecast-score-note")).toHaveText(RUN.score_note);
    // The order a person reads: sentence, chart, how sure, then "How it was made", folded.
    const tops = await Promise.all(
      ["forecast-sentence", "forecast-chart", "forecast-sure", "forecast-made"].map(async (id) =>
        (await card.getByTestId(id).boundingBox())?.y ?? -1,
      ),
    );
    for (let i = 1; i < tops.length; i += 1) expect(tops[i]).toBeGreaterThan(tops[i - 1]);
    await expect(card.getByTestId("ml-steps")).toBeHidden();
    await expect(card).not.toContainText("Held-ou");
    await expect(card).not.toContainText("fit last month value");
    // One run only, without a last-day column from the model.
    expect(starts.length).toBe(1);
    expect(JSON.parse(starts[0])).not.toHaveProperty("last_day_column");

    // No sideways scroll on the block.
    const sideways = await card.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(sideways).toBeLessThanOrEqual(1);

    // Month labels: none sits on another. The value scale is drawn.
    const chart = card.getByTestId("forecast-chart");
    const boxes = await chart.locator('[data-mark="month-label"]').evaluateAll((els) =>
      els.map((el) => el.getBoundingClientRect()).map((r) => ({ left: r.left, right: r.right })),
    );
    expect(boxes.length).toBeGreaterThan(1);
    for (let i = 1; i < boxes.length; i += 1) expect(boxes[i].left).toBeGreaterThanOrEqual(boxes[i - 1].right);
    await expect(chart.locator('[data-mark="value-scale"] text').first()).toBeVisible();
    // No text in the chart is drawn smaller than 12 px.
    const heights = await chart.locator("svg text").evaluateAll((els) => {
      const svg = els[0]?.ownerSVGElement;
      const k = svg ? svg.getBoundingClientRect().width / svg.viewBox.baseVal.width : 1;
      return els.map((el) => Number(el.getAttribute("font-size")) * k);
    });
    for (const h of heights) expect(h).toBeGreaterThanOrEqual(11.99);
    expect(await chart.locator('[data-mark="value-scale"] text').count()).toBeGreaterThan(1);

    await chart.screenshot({ path: test.info().outputPath(`forecast-chart-${width}.png`) });

    // Keyboard: focus the chart, step back one month, the readout states its figures.
    await chart.locator("svg").focus();
    await page.keyboard.press("End");
    await expect(chart).toContainText("Mar 2025 · Forecast");
    await page.keyboard.press("ArrowLeft");
    await expect(chart).toContainText("Feb 2025 · Forecast");
    await expect(chart).toContainText("forecast 1,975,000.00, range 1,895,000.00 to 2,055,000.00");

    // "How it was made" opens by keyboard: the steps, the models, then the code with the plain label.
    await card.locator('[data-testid="forecast-made"] > summary').focus();
    await page.keyboard.press("Enter");
    await expect(card.getByTestId("ml-steps")).toBeVisible();
    await expect(card.getByTestId("forecast-models")).toContainText("Months used to test it");
    await card.getByTestId("forecast-show-code").focus();
    await page.keyboard.press("Enter");
    await expect(card.getByTestId("forecast-code")).toContainText(
      "Netie's fitting code, shipped with the app. The AI does not write or change it while you ask.",
    );
    await card.screenshot({ path: test.info().outputPath(`forecast-${width}.png`) });
  });
}
