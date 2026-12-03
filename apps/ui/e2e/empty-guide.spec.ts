import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

/**
 * UX-EMPTY-GUIDE-01: empty Ontology, Amend, Audit, and Runs say what to do first.
 * APIs are stubbed so a failed load cannot masquerade as these empty states.
 */

const SHOTS = process.env.EMPTY_GUIDE_SHOTS || "/tmp/empty-guide";
mkdirSync(SHOTS, { recursive: true });

async function operate(page: Page, route: string) {
  await page.route("**/api/health", (r) =>
    r.fulfill({ json: { status: "ok", ask_mode: "demo", demo_fallback: false } }),
  );
  await page.route("**/api/v1/features", (r) => r.fulfill({ json: {} }));
  await page.goto("/");
  const mode = page.getByRole("button", { name: "Switch to operator mode" });
  if (await mode.isVisible()) await mode.click();
  await page.evaluate((r) => {
    history.pushState({}, "", r);
    dispatchEvent(new PopStateEvent("popstate"));
  }, route);
}

test.describe("empty first-step copy", () => {
  test("Ontology empty_store links to Studio and is not a failed load", async ({ page }) => {
    await page.route("**/api/v1/ontology**", (route) =>
      route.fulfill({
        json: {
          ok: false,
          reason: "empty_store",
          hint: "This Space has no approved ontology in the store.",
          object_types: [],
          link_types: [],
          action_types: [],
          functions: [],
          metrics: [],
          nodes: [],
          edges: [],
        },
      }),
    );
    await operate(page, "/ontology");
    await expect(page.getByTestId("ontology-honest-card")).toBeVisible();
    await expect(page.getByTestId("ontology-first-step")).toContainText("Ingest a source in");
    await expect(page.getByTestId("ontology-first-step").getByRole("link", { name: "Studio" })).toBeVisible();
    await expect(page.getByText("Loading…")).toHaveCount(0);
    await page.screenshot({ path: `${SHOTS}/empty-ontology.png`, fullPage: true });
  });

  test("Ontology store_unreadable is not the ingest first step", async ({ page }) => {
    await page.route("**/api/v1/ontology**", (route) =>
      route.fulfill({
        json: {
          ok: false,
          reason: "store_unreadable",
          hint: "The ontology store could not be read.",
        },
      }),
    );
    await operate(page, "/ontology");
    await expect(page.getByTestId("ontology-honest-card")).toContainText(
      "Ontology store could not be read",
    );
    await expect(page.getByTestId("ontology-first-step")).toHaveCount(0);
    await expect(page.getByText("Ingest a source")).toHaveCount(0);
  });

  test("Amend empty says how to propose", async ({ page }) => {
    await page.route("**/api/v1/amend/proposals**", (route) => route.fulfill({ json: [] }));
    await operate(page, "/amend");
    await expect(page.getByTestId("amend-empty")).toContainText(
      "Type a correction above and Propose it",
    );
    await expect(page.getByText("Could not load proposals.")).toHaveCount(0);
    await page.screenshot({ path: `${SHOTS}/empty-amend.png`, fullPage: true });
  });

  test("Amend failed load is not the empty first step", async ({ page }) => {
    await page.route("**/api/v1/amend/proposals**", (route) =>
      route.fulfill({ status: 500, json: { detail: "boom" } }),
    );
    await operate(page, "/amend");
    await expect(page.getByText("Could not load proposals.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Try again" })).toBeVisible();
    await expect(page.getByText("Type a correction above")).toHaveCount(0);
  });

  test("Audit empty links to Studio only", async ({ page }) => {
    await page.route("**/api/v1/audit/ledger", (route) => route.fulfill({ json: [] }));
    await operate(page, "/audit");
    const empty = page.getByTestId("audit-empty");
    await expect(empty).toContainText("No audit entries yet.");
    await expect(empty.getByRole("link", { name: "Studio" })).toBeVisible();
    await expect(empty.getByRole("link")).toHaveCount(1);
    await expect(empty.locator('a[href="/amend"]')).toHaveCount(0);
    await page.screenshot({ path: `${SHOTS}/empty-audit.png`, fullPage: true });
  });

  test("Audit failed load is not the empty first step", async ({ page }) => {
    await page.route("**/api/v1/audit/ledger", (route) =>
      route.fulfill({ status: 500, json: { detail: "boom" } }),
    );
    await operate(page, "/audit");
    await expect(page.getByText("The record is unavailable right now.")).toBeVisible();
    await expect(page.getByText("Ingest a file")).toHaveCount(0);
  });

  test("Runs empty links to Studio ingest", async ({ page }) => {
    await page.route("**/api/v1/runs**", (route) =>
      route.fulfill({ json: { runs: [], counts: {}, configured: true } }),
    );
    await operate(page, "/runs");
    await expect(page.getByRole("link", { name: "Ingest a file in Studio" })).toBeVisible();
    await expect(page.getByText("No runs recorded yet.")).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/empty-runs.png`, fullPage: true });
  });
});
