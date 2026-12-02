import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * STUDIO-UI-02: named targets meet 32px on desktop and 44px on phone widths.
 * Body micro-labels are at least 12px.
 */

const DEMO_ANSWER = {
  answer_id: "ans_size",
  text: "Total stock is 12.",
  values: [{ id: "v1", value: 12, label: "n" }],
  badge: "L0_CERTIFIED",
  assumptions: [],
  as_of: "2026-12-02T00:00:00Z",
  ask_mode: "demo",
  contributing_sources: [
    {
      ref_id: "ref_erp_inv",
      container: "erp.public.invoices",
      kind: "sql",
      row_count: 40,
      contribution: 1,
    },
  ],
  rows: [{ category: "A", stock: 12 }],
};

async function stubStudio(page: Page) {
  await page.route("**/api/**", async (route: Route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path.endsWith("/v1/features")) return route.fulfill({ json: {} });
    if (path.endsWith("/health")) {
      return route.fulfill({ json: { status: "ok", ask_mode: "demo", demo_fallback: false } });
    }
    if (path.endsWith("/v1/library/tree")) {
      return route.fulfill({
        json: {
          space_id: "space-1",
          space_name: "Finance",
          nodes: [
            { id: "folder-sales", label: "Sales", kind: "folder", children: [] },
            { id: "src:stock", label: "stock.xlsx", kind: "leaf" },
          ],
        },
      });
    }
    if (path.endsWith("/v1/chat/ask") && route.request().method() === "POST") {
      return route.fulfill({ json: DEMO_ANSWER });
    }
    if (path.endsWith("/v1/spaces")) {
      return route.fulfill({ json: { spaces: [], persisted: true } });
    }
    return route.fulfill({ status: 200, json: {} });
  });
}

async function toStudio(page: Page) {
  await page.goto("/");
  const mode = page.getByRole("button", { name: "Switch to operator mode" });
  if (await mode.isVisible()) await mode.click();
  await page.goto("/studio");
  await expect(page.getByTestId("studio-files")).toBeVisible();
}

test("desktop Studio tree rows, radios, and pager are at least 32px", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await stubStudio(page);
  await toStudio(page);
  const row = page.getByTestId("studio-tree-row").first();
  await expect(row).toBeVisible();
  const rowBox = (await row.boundingBox())!;
  expect(rowBox.height).toBeGreaterThanOrEqual(32);

  const radioLabel = page.locator("label").filter({ has: page.getByTestId("sql-source-kind-sqlserver") });
  await expect(radioLabel).toBeVisible();
  const radioBox = (await radioLabel.boundingBox())!;
  expect(radioBox.height).toBeGreaterThanOrEqual(32);
  const sample = await row.evaluate((el) => getComputedStyle(el).fontSize);
  expect(Number.parseFloat(sample)).toBeGreaterThanOrEqual(12);

  await page.goto("/");
  await page.getByPlaceholder(/Ask about your data/).fill("What is total stock?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByRole("button", { name: "12", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "12", exact: true }).click();
  await expect(page.getByTestId("source-panel")).toBeVisible();
  const sourceRow = page.getByRole("button", { name: /^▸/ }).first();
  await expect(sourceRow).toBeVisible();
  expect(((await sourceRow.boundingBox())!).height).toBeGreaterThanOrEqual(32);
  const prev = page.getByTestId("preview-prev");
  await expect(prev).toBeVisible();
  expect(((await prev.boundingBox())!).height).toBeGreaterThanOrEqual(32);
  expect(((await page.getByTestId("preview-next").boundingBox())!).height).toBeGreaterThanOrEqual(32);
});

test("phone Studio targets are at least 44px at 390x844", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await stubStudio(page);
  await page.goto("/");
  const mode = page.getByRole("button", { name: "Switch to operator mode" });
  if (await mode.isVisible()) await mode.click();
  await page.goto("/studio");
  const open = page.getByTestId("studio-sources-toggle");
  if (await open.isVisible()) await open.click();
  const row = page.getByTestId("studio-tree-row").first();
  await expect(row).toBeVisible();
  expect(((await row.boundingBox())!).height).toBeGreaterThanOrEqual(44);
  const radioLabel = page.locator("label").filter({ has: page.getByTestId("sql-source-kind-mysql") });
  await expect(radioLabel).toBeVisible();
  expect(((await radioLabel.boundingBox())!).height).toBeGreaterThanOrEqual(44);
});
