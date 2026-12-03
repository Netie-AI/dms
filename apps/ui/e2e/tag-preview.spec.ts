import { expect, test, type Page } from "@playwright/test";

/**
 * 124c TAG-PREVIEW P5: before a steward marks a column as not personal, the screen
 * shows every value the tag releases and what the tag does, and Confirm stays off
 * until those values are on screen. One column per confirm: no bulk control.
 *
 * The case is the known limit (#318): a `manager_name` column of people's names passes
 * the value check, so the steward's eyes are the check. The API is stubbed so the data
 * is exact; every assertion is on what renders.
 */

const NAMES = ["Aisyah Rahman", "Lim Wei Ming", "Ravi Kumar"];
const DIGEST = "b".repeat(64);
const CONSEQUENCE =
  "These values will be shown to anyone who asks in this Space, and sent to the model that writes the answer.";

const BRANCH = {
  id: "branch",
  description: "One row per branch",
  primary_key: "branch_id",
  relation: "branches",
  properties: [
    { name: "branch_id", type: "string", agent_visible: true, column: "branch_id" },
    { name: "city", type: "string", agent_visible: true, column: "city" },
    { name: "manager_name", type: "string", agent_visible: true, column: "manager_name" },
  ],
  property_count: 3,
  sensitive_count: 0,
  metric_ids: [],
};

async function stub(page: Page, previewDelayMs: number, posts: unknown[], flag = true) {
  await page.route("**/api/health", (r) =>
    r.fulfill({ json: { status: "ok", ask_mode: "demo", demo_fallback: false } }),
  );
  await page.route("**/api/v1/features", (r) => r.fulfill({ json: { onto_review_ui: flag } }));
  await page.route("**/api/v1/ontology**", (route) =>
    route.fulfill({
      json: {
        ok: true,
        pack: "test",
        counts: { object_types: 1, properties: 3, sensitive_properties: 0, link_types: 0, action_types: 0, action_tools: 0, action_events: 0, functions: 0, metrics: 0 },
        objects_without_metrics: ["branch"],
        object_types: [BRANCH],
        link_types: [],
        action_types: [],
        functions: [],
        metrics: [],
        nodes: [],
        edges: [],
      },
    }),
  );
  // Registered last, so it wins over the ontology route for the tag paths.
  await page.route("**/api/v1/ontology/data/tags/non-personal**", async (route) => {
    const req = route.request();
    if (req.method() === "POST") {
      posts.push(req.postDataJSON());
      return route.fulfill({ json: { ok: true } });
    }
    await new Promise((r) => setTimeout(r, previewDelayMs));
    return route.fulfill({ json: { column: "branches.manager_name", values: NAMES, digest: DIGEST } });
  });
}

async function openOntology(page: Page) {
  await page.goto("/");
  const mode = page.getByRole("button", { name: "Switch to operator mode" });
  if (await mode.isVisible()) await mode.click();
  await page.evaluate(() => {
    history.pushState({}, "", "/ontology");
    dispatchEvent(new PopStateEvent("popstate"));
  });
  await page.getByRole("button", { name: /^branch/ }).click();
}

test("manager_name: the names and the consequence show before Confirm is enabled", async ({ page }) => {
  const posts: unknown[] = [];
  await stub(page, 800, posts);
  await openOntology(page);

  await page.getByTestId("tag-open-manager_name").click();
  const screen = page.getByTestId("tag-confirm");
  await expect(screen).toBeVisible();

  // While the values are being read there is nothing to confirm.
  await expect(page.getByTestId("tag-confirm-loading")).toBeVisible();
  await expect(page.getByTestId("tag-confirm-submit")).toHaveCount(0);

  const values = page.getByTestId("tag-confirm-values");
  for (const name of NAMES) await expect(values).toContainText(name);
  await expect(page.getByTestId("tag-confirm-consequence")).toHaveText(CONSEQUENCE);

  const confirm = page.getByTestId("tag-confirm-submit");
  await expect(confirm).toBeEnabled();
  // Every name was on screen at the moment Confirm became clickable.
  expect(await values.locator("li").allTextContents()).toEqual(NAMES);

  // No bulk control: one confirm button, no checkbox, no select-all.
  await expect(page.getByTestId("tag-confirm-submit")).toHaveCount(1);
  await expect(screen.locator('input[type="checkbox"]')).toHaveCount(0);
  await expect(page.getByText(/select all/i)).toHaveCount(0);

  await confirm.click();
  await expect(page.getByTestId("tag-confirm-done")).toBeVisible();
  expect(posts).toEqual([
    { space_id: expect.any(String), table: "branches", column: "manager_name", digest: DIGEST },
  ]);
});

test("Confirm is never enabled while the values are still loading", async ({ page }) => {
  await stub(page, 1500, []);
  await openOntology(page);
  await page.getByTestId("tag-open-manager_name").click();
  await expect(page.getByTestId("tag-confirm-loading")).toBeVisible();
  // Poll through the loading window: no enabled Confirm exists without the values.
  for (let i = 0; i < 5; i++) {
    const loading = await page.getByTestId("tag-confirm-loading").isVisible();
    if (!loading) break;
    await expect(page.getByTestId("tag-confirm-submit")).toHaveCount(0);
    await page.waitForTimeout(200);
  }
  await expect(page.getByTestId("tag-confirm-values")).toContainText(NAMES[0]);
  await expect(page.getByTestId("tag-confirm-submit")).toBeEnabled();
});

test("with DMS_ONTO_REVIEW_UI off there is no way to mark a column", async ({ page }) => {
  await stub(page, 0, [], false);
  await openOntology(page);
  await expect(page.getByText("manager_name", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Not personal?" })).toHaveCount(0);
});
