import { expect, test } from "@playwright/test";

const QUESTIONS = [
  "How much stock is in each warehouse?",
  "Who are the suppliers?",
  "What are the warehouse names?",
];

const SQL = ["inventory", "suppliers", "locations"];
const ROW = ["WH-A", "SUP-01", "Warehouse A"];

test.describe("sell profile demo warehouse", () => {
  test("three asks stream steps, SQL, and rows", async ({ page }) => {
    await page.goto("/studio");
    const ask = page.getByTestId("studio-sell-ask");
    await expect(ask).toBeVisible({ timeout: 30_000 });
    const box = page.getByTestId("studio-chat-question");
    for (let i = 0; i < QUESTIONS.length; i += 1) {
      await box.fill(QUESTIONS[i]);
      await ask.click();
      const steps = page.getByTestId("ask-stages");
      // Crew issue #13: one line says the step it is on; every step is in the folded list under it.
      await expect(steps.getByTestId("ask-now")).toBeVisible();
      const step = (name: string) => steps.getByTestId("ask-stage").filter({ hasText: new RegExp(`^${name}\\d+s$`) });
      await expect(step("Understanding your question")).toBeAttached();
      await expect(step("Finding tables")).toBeAttached();
      await expect(step("Writing SQL")).toBeAttached();
      await expect(step("Running")).toBeAttached();
      await expect(step("Checking result")).toBeAttached();
      await expect(step("Answer")).toBeAttached();
      const card = page.getByTestId("sell-answer").last();
      await expect(card).toBeVisible();
      await card.getByTestId("sell-see-sql").click();
      await expect(card.getByTestId("sell-sql")).toContainText(SQL[i]);
      await card.getByTestId("sell-see-rows").click();
      await expect(card.getByTestId("sell-rows")).toContainText(ROW[i]);
    }
  });
});
