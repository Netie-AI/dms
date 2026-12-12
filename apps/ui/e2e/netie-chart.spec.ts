import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const NETIE_CHART_TYPES = [
  "bar",
  "line",
  "area",
  "stacked",
  "scatter",
  "heatmap",
  "waterfall",
  "funnel",
  "kpi",
  "table_sparkline",
] as const;

/**
 * VIZ-01: every Netie chart type renders at 390 and 1440. Screenshots are
 * evidence. Assertions are on result_id, the finding title, and ready state.
 */

const SHOTS = process.env.NETIE_CHART_SHOTS || "/opt/cursor/artifacts/netie-chart";
mkdirSync(SHOTS, { recursive: true });

const WIDTHS = [390, 1440] as const;

async function openHarness(page: Page, query: string) {
  await page.route("**/api/v1/auth/me", (route) => route.fulfill({ status: 404, body: "" }));
  await page.route("**/api/health", (route) =>
    route.fulfill({ json: { status: "ok", ask_mode: "demo", demo_fallback: false } }),
  );
  await page.route("**/api/v1/features", (route) => route.fulfill({ json: { netie_chart: true } }));
  await page.goto(`/e2e/netie-chart?${query}`);
}

test.describe("Netie chart types", () => {
  for (const type of NETIE_CHART_TYPES) {
    for (const width of WIDTHS) {
      test(`${type} at ${width}px carries result_id and a finding title`, async ({ page }) => {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
        await openHarness(page, `type=${type}`);
        const chart = page.getByTestId("netie-chart");
        await expect(chart).toBeVisible();
        await expect(chart).toHaveAttribute("data-result-id", "res_viz01_demo");
        await expect(chart).toHaveAttribute("data-chart-type", type);
        await expect(page.getByTestId("netie-chart-title")).not.toHaveText(/^$/);
        await expect(page.getByTestId("netie-kpi-strip")).toBeVisible();
        await expect(page.getByTestId("netie-insight-cards")).toBeVisible();
        await expect(page.getByTestId("netie-insight-owner").first()).toHaveText("Ops");
        await expect(page.getByTestId("netie-insight-action").first()).toHaveText("Review the KL lane");
        await expect(chart).toHaveAttribute("data-chart-ready", "1", { timeout: 15_000 });
        const file = `${SHOTS}/${type}-${width}.png`;
        await page.screenshot({ path: file, fullPage: true });
      });
    }
  }

  test("a missing column is refused with a clear message at 390 and 1440", async ({ page }) => {
    for (const width of WIDTHS) {
      await page.setViewportSize({ width, height: 844 });
      await openHarness(page, "case=missing-column");
      const err = page.getByTestId("netie-chart-error");
      await expect(err).toBeVisible();
      await expect(err).toContainText("column 'missing' is not in the result");
      await expect(page.getByTestId("netie-chart")).toHaveCount(0);
      await page.screenshot({ path: `${SHOTS}/refuse-${width}.png`, fullPage: true });
    }
  });
});
