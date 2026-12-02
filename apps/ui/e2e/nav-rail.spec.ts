import { expect, test } from "@playwright/test";

/**
 * STUDIO-UI-01: collapsed rail is an icon plus an accessible name, not a letter.
 * Screenshots are not committed (the repo does not store e2e PNG fixtures).
 */

const CREAM = ["Chat", "Spaces", "Library", "Trust"] as const;
const OPERATE = [
  "Chat",
  "Spaces",
  "Library",
  "Studio",
  "Ontology",
  "Amend",
  "Audit",
  "Trust",
  "Runs",
] as const;

async function collapseRail(page: import("@playwright/test").Page) {
  const toggle = page.getByRole("button", { name: "Toggle sidebar" });
  await expect(toggle).toBeVisible();
  if ((await toggle.getAttribute("aria-expanded")) === "true") {
    await toggle.click();
  }
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
}

test("collapsed cream rail uses icons with names", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  const rail = page.getByTestId("left-nav");
  await expect(rail).toBeVisible();
  for (const name of CREAM) {
    const link = rail.getByRole("link", { name, exact: true });
    await expect(link).toBeVisible();
    expect(await link.locator("svg").count()).toBe(1);
    const box = (await link.boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(40);
    expect(box.height).toBeGreaterThanOrEqual(40);
  }
  await expect(rail.getByRole("link", { name: "Studio", exact: true })).toHaveCount(0);
});

test("collapsed operate rail names every destination and keeps order", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.getByRole("button", { name: "Switch to operator mode" }).click();
  await page.getByRole("banner").getByLabel("Role").selectOption("admin");
  await collapseRail(page);
  const rail = page.getByTestId("left-nav");
  const names = [...OPERATE, "Admin"];
  const hrefs: string[] = [];
  for (const name of names) {
    const link = rail.getByRole("link", { name, exact: true });
    await expect(link).toBeVisible();
    expect(await link.locator("svg").count()).toBe(1);
    const box = (await link.boundingBox())!;
    expect(box.width).toBeGreaterThanOrEqual(40);
    expect(box.height).toBeGreaterThanOrEqual(40);
    hrefs.push((await link.getAttribute("href")) ?? "");
  }
  expect(hrefs).toEqual([
    "/",
    "/spaces",
    "/library",
    "/studio",
    "/ontology",
    "/amend",
    "/audit",
    "/trust",
    "/runs",
    "/admin",
  ]);
  await rail.getByRole("link", { name: "Studio", exact: true }).click();
  await expect(page).toHaveURL(/\/studio/);
});

test("phone tabs list names at 390x844", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const tabs = page.getByTestId("tab-bar");
  await expect(tabs).toBeVisible();
  for (const name of CREAM) {
    const link = tabs.getByRole("link", { name, exact: true });
    await expect(link).toBeVisible();
    const box = (await link.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(44);
  }
  await page.getByRole("button", { name: "Switch to operator mode" }).click();
  await page.getByRole("button", { name: "More pages" }).click();
  const rail = page.getByTestId("left-nav");
  await expect(rail.getByRole("link", { name: "Studio", exact: true })).toBeVisible();
  const studio = (await rail.getByRole("link", { name: "Studio", exact: true }).boundingBox())!;
  expect(studio.height).toBeGreaterThanOrEqual(44);
});
