import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * STUDIO-UI-03: Create app/doc/slides open a visible panel; Spaces has no Mock wording.
 */

async function stubShell(page: Page) {
  await page.route("**/api/**", async (route: Route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/v1/features")) return route.fulfill({ json: {} });
    if (path.endsWith("/health")) {
      return route.fulfill({ json: { status: "ok", ask_mode: "demo", demo_fallback: false } });
    }
    if (path.endsWith("/v1/spaces")) {
      return route.fulfill({
        json: {
          spaces: [
            {
              id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
              name: "Warehouse Ops",
              source_count: 1,
              member_count: 1,
            },
          ],
          persisted: true,
        },
      });
    }
    return route.fulfill({ status: 200, json: {} });
  });
}

for (const item of ["Create app", "Create doc", "Create slides"] as const) {
  test(`${item} opens a visible panel`, async ({ page }) => {
    await stubShell(page);
    await page.goto("/");
    await page.getByRole("button", { name: "+ New" }).click();
    await page.getByRole("menuitem", { name: item }).click();
    const panel = page.getByRole("dialog", { name: new RegExp(item, "i") });
    await expect(panel).toBeVisible();
    await expect(panel.getByRole("heading", { name: item })).toBeVisible();
    expect((await panel.boundingBox())!.height).toBeGreaterThan(200);
  });
}

test("no demo wording on Spaces", async ({ page }) => {
  await stubShell(page);
  await page.goto("/spaces");
  await expect(page.getByRole("heading", { name: "Spaces", level: 1 })).toBeVisible();
  await expect(page.getByText("Mock stock ask")).toHaveCount(0);
  await expect(page.getByText("Mock", { exact: false })).toHaveCount(0);
});
