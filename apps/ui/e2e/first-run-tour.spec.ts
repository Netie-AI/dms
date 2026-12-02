import { expect, test, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { SUGGESTED_QUESTIONS } from "../src/lib/fixtures";

const SHOTS = "/opt/cursor/artifacts";

async function shot(page: Page, name: string) {
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
}

async function waitForChrome(page: Page) {
  await expect(page.getByRole("navigation", { name: "Primary" })).toBeVisible();
  const chat = page.getByRole("link", { name: "Chat", exact: true });
  if (!(await chat.isVisible())) {
    await page.getByRole("button", { name: "Toggle sidebar" }).click();
  }
  await expect(chat).toBeVisible();
}

test.describe("first-run tour", () => {
  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/features", (route) => route.fulfill({ status: 200, json: {} }));
  });

  test("first visit shows the tour, Skip stays gone, Replay brings it back", async ({ page }) => {
    const posts: string[] = [];
    page.on("request", (req) => {
      if (req.method() === "POST") posts.push(req.url());
    });

    await page.goto("/");
    await waitForChrome(page);
    const tour = page.getByTestId("first-run-tour");
    await expect(tour).toBeVisible();
    await expect(page.getByTestId("tour-progress")).toHaveText("Step 1 of 4");
    await expect(tour).toContainText("Ask a question");
    await expect(page.locator("html")).toHaveAttribute("data-theme", "cream");
    await shot(page, "tour-step-ask");

    const composer = page.getByTestId("chat-composer");
    await expect(composer).toBeEnabled();
    await composer.fill("hello from the box");
    await expect(composer).toHaveValue("hello from the box");

    await page.getByTestId("tour-fill-example").click();
    await expect(composer).toHaveValue(SUGGESTED_QUESTIONS[0]);
    await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeEnabled();

    await page.getByTestId("tour-skip").click();
    await expect(tour).toHaveCount(0);
    await page.reload();
    await expect(page.getByRole("heading", { name: /Ask (about your|your company's) data/ })).toBeVisible();
    await expect(page.getByTestId("first-run-tour")).toHaveCount(0);

    await page.getByTestId("replay-tour").first().click();
    await expect(page.getByTestId("first-run-tour")).toBeVisible();
    await expect(page.getByTestId("tour-progress")).toHaveText("Step 1 of 4");

    expect(posts.some((u) => /\/v1\/chat\/ask|\/studio\/create|\/create-docs|\/studio\/apps/.test(u))).toBe(
      false,
    );
  });

  test("Next walks Chat, Library, Trust, and Create without hidden cream targets", async ({
    page,
  }) => {
    await page.goto("/");
    await waitForChrome(page);
    await expect(page.getByTestId("first-run-tour")).toBeVisible();

    await expect(page.getByRole("link", { name: "Chat", exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: "Library" }).first()).toBeVisible();
    await expect(page.getByRole("link", { name: "Spaces" }).first()).toBeVisible();
    await expect(page.getByRole("link", { name: "Trust", exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: "Studio" })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Ontology" })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Admin" })).toHaveCount(0);

    await page.getByTestId("tour-next").click();
    await expect(page.getByTestId("first-run-tour")).toHaveAttribute("data-tour-step", "data");
    await expect(page).toHaveURL(/\/library/);
    await expect(page.getByRole("heading", { name: "Library", level: 1 })).toBeVisible();
    await shot(page, "tour-step-data");

    await page.getByTestId("tour-next").click();
    await expect(page.getByTestId("first-run-tour")).toHaveAttribute("data-tour-step", "trust");
    await expect(page).toHaveURL(/\/trust/);
    await expect(page.getByRole("heading", { name: "Trust", level: 1 })).toBeVisible();
    await shot(page, "tour-step-trust");

    await page.getByTestId("tour-next").click();
    await expect(page.getByTestId("first-run-tour")).toHaveAttribute("data-tour-step", "create");
    await expect(page).toHaveURL(/\/$/);
    await expect(page).not.toHaveURL(/\/studio|\/ontology|\/admin/);
    await expect(page.getByRole("button", { name: "+ New" })).toBeVisible();
    await shot(page, "tour-step-create");

    await page.getByTestId("tour-next").click();
    await expect(page.getByTestId("first-run-tour")).toHaveCount(0);
  });
});

test.describe("first-run tour at 390", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test.beforeEach(async ({ page }) => {
    await page.route("**/api/v1/features", (route) => route.fulfill({ status: 200, json: {} }));
  });

  test("Skip, Next, Back, Put in the box, and Replay are at least 44px", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: /Ask (about your|your company's) data/ })).toBeVisible();
    await expect(page.getByTestId("first-run-tour")).toBeVisible();

    async function assertTap(id: string) {
      const box = await page.getByTestId(id).first().boundingBox();
      expect(box?.height ?? 0, id).toBeGreaterThanOrEqual(44);
    }

    await assertTap("tour-fill-example");
    await assertTap("tour-skip");
    await assertTap("tour-next");
    await shot(page, "tour-step-ask-390");

    await page.getByTestId("tour-next").click();
    await expect(page.getByTestId("first-run-tour")).toHaveAttribute("data-tour-step", "data");
    await assertTap("tour-back");
    await assertTap("tour-next");
    await assertTap("tour-skip");

    await page.getByTestId("tour-back").click();
    await expect(page.getByTestId("first-run-tour")).toHaveAttribute("data-tour-step", "ask");
    await page.getByTestId("tour-skip").click();
    await expect(page.getByTestId("first-run-tour")).toHaveCount(0);
    await assertTap("replay-tour");
  });
});
