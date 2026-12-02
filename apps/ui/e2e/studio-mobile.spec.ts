import { expect, test, type Page } from "@playwright/test";

async function mainWidth(page: Page): Promise<number> {
  const box = await page.locator("main").boundingBox();
  return box?.width ?? 0;
}

async function documentOverflowX(page: Page): Promise<number> {
  return page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
}

test.describe("STUDIO-MOBILE-01 live 390px repro", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("open Sources must not zero main; no horizontal page scroll", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTestId("source-panel")).toHaveCount(0);
    expect(await mainWidth(page)).toBeGreaterThan(200);
    expect(await documentOverflowX(page)).toBeLessThanOrEqual(1);

    await page.getByTestId("source-panel-open").click();
    await expect(page.getByTestId("source-panel")).toBeVisible();
    const slot = page.getByTestId("source-panel-slot");
    const slotBox = await slot.boundingBox();
    expect(slotBox?.width ?? 0).toBeLessThan(8);
    expect(await mainWidth(page)).toBeGreaterThan(200);
    await expect(page.getByRole("heading", { name: /Ask (about your|your company's) data/ })).toBeVisible();
    expect(await documentOverflowX(page)).toBeLessThanOrEqual(1);
    await expect(page.getByRole("button", { name: "New", exact: true })).toBeVisible();
    await expect(page.getByTestId("topbar-title")).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Manage Spaces" })).toBeHidden();
    await expect(page.getByText("Operate", { exact: true })).toBeVisible();
    await expect(page.getByText("Switch to Operate")).toBeHidden();
    await expect(page.getByText("+ New")).toBeHidden();
  });

  test("graphite composer typed text uses ink, not a transparent UA color", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByRole("button", { name: "Switch to operator mode" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "graphite");
    const composer = page.getByPlaceholder(/Ask about your data/);
    await composer.fill("typed");
    const { color, caret } = await composer.evaluate((el) => {
      const s = getComputedStyle(el);
      return { color: s.color, caret: s.caretColor };
    });
    expect(color).toBe("rgb(229, 229, 229)");
    expect(caret).toBe("rgb(229, 229, 229)");
  });
});

test.describe("STUDIO-MOBILE-01 phone-width", () => {
  test.use({ viewport: { width: 375, height: 812 } });

  test("chat ask stays on screen while Sources starts closed", async ({ page }) => {
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: /Ask (about your|your company's) data/ }),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeVisible();
    await expect(page.getByTestId("source-panel")).toHaveCount(0);
    const open = page.getByTestId("source-panel-open");
    await expect(open).toBeVisible();
    const box = await open.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    await open.click();
    await expect(page.getByTestId("source-panel")).toBeVisible();
    await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Collapse sources" }).click();
    await expect(page.getByTestId("source-panel")).toHaveCount(0);
  });

  test("studio files and SQLSRC start collapsed with an explicit control", async ({
    page,
  }) => {
    await page.goto("/studio");
    await expect(page.getByRole("heading", { name: "Studio", level: 1 })).toBeVisible();
    await expect(page.getByTestId("studio-files")).toBeHidden();
    await expect(page.getByTestId("sql-source-panel")).toBeHidden();
    const toggle = page.getByTestId("studio-sources-toggle");
    await expect(toggle).toBeVisible();
    const box = await toggle.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect((box?.y ?? 999) + (box?.height ?? 0)).toBeLessThanOrEqual(812);
    await toggle.click();
    await expect(page.getByTestId("studio-files")).toBeVisible();
    await expect(page.getByTestId("sql-source-panel")).toBeVisible();
    const preview = page.getByTestId("studio-preview");
    const previewBox = await preview.boundingBox();
    expect(previewBox?.width ?? 0).toBeGreaterThan(200);
    await page.getByTestId("studio-sources-close").click();
    await expect(page.getByTestId("studio-files")).toBeHidden();
    await expect(page.getByTestId("sql-source-panel")).toBeHidden();
  });
});

test.describe("STUDIO-MOBILE-01 phone-width 640", () => {
  test.use({ viewport: { width: 640, height: 800 } });

  test("sources start closed and do not cover the ask surface", async ({ page }) => {
    await page.goto("/studio");
    await expect(page.getByRole("heading", { name: "Studio", level: 1 })).toBeVisible();
    await expect(page.getByTestId("studio-files")).toBeHidden();
    await expect(page.getByTestId("sql-source-panel")).toBeHidden();

    const toggle = page.getByTestId("studio-sources-toggle");
    await expect(toggle).toBeVisible();
    const box = await toggle.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect((box?.y ?? 999) + (box?.height ?? 0)).toBeLessThanOrEqual(800);

    const ask = page.getByRole("button", {
      name: "What is our total spend by supplier country?",
    });
    await expect(ask).toBeVisible();
    const askBox = await ask.boundingBox();
    expect(askBox?.width ?? 0).toBeGreaterThan(200);
    const askHit = await page.evaluate(
      ({ x, y }) => document.elementFromPoint(x, y)?.closest("button")?.textContent?.trim() ?? "",
      { x: askBox!.x + 12, y: askBox!.y + askBox!.height / 2 },
    );
    expect(askHit).toContain("total spend");

    await toggle.click();
    await expect(page.getByTestId("studio-files")).toBeVisible();
    await expect(page.getByTestId("sql-source-panel")).toBeVisible();
    const previewBox = await page.getByTestId("studio-preview").boundingBox();
    expect(previewBox?.width ?? 0).toBeGreaterThan(200);
    const close = page.getByTestId("studio-sources-close");
    const closeBox = await close.boundingBox();
    expect(closeBox?.height ?? 0).toBeGreaterThanOrEqual(44);
    await close.click();
    await expect(page.getByTestId("studio-files")).toBeHidden();
    const askBoxAfter = await ask.boundingBox();
    const askHitAfter = await page.evaluate(
      ({ x, y }) => document.elementFromPoint(x, y)?.closest("button")?.textContent?.trim() ?? "",
      { x: askBoxAfter!.x + 12, y: askBoxAfter!.y + askBoxAfter!.height / 2 },
    );
    expect(askHitAfter).toContain("total spend");
  });
});

test.describe("STUDIO-MOBILE-02 operate 390px", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("Operate LeftNav is a closed drawer; chat and TopBar stay usable", async ({
    page,
  }) => {
    await page.goto("/");
    await page.getByRole("button", { name: "Switch to operator mode" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", "graphite");

    await expect(page.getByTestId("left-nav")).toBeHidden();
    const slot = page.getByTestId("left-nav-slot");
    const slotBox = await slot.boundingBox();
    expect(slotBox?.width ?? 0).toBeLessThan(8);
    expect(await mainWidth(page)).toBeGreaterThan(200);
    await expect(page.getByRole("heading", { name: "Ask about your data" })).toBeVisible();
    expect(await documentOverflowX(page)).toBeLessThanOrEqual(1);

    const headerOverflow = await page.locator("header").evaluate(
      (el) => el.scrollWidth - el.clientWidth,
    );
    expect(headerOverflow).toBeLessThanOrEqual(1);
    await expect(page.getByTestId("topbar-title")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "New", exact: true })).toBeVisible();
    await expect(page.getByLabel("Space", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Switch to ask mode" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Manage Spaces" })).toBeHidden();

    // IPHONE-PWA-03: below lg the drawer opens from the tab bar; the hamburger is desktop only.
    await page.getByRole("button", { name: "More pages" }).click();
    await expect(page.getByTestId("left-nav")).toBeVisible();
    await expect(page.getByTestId("left-nav-backdrop")).toBeVisible();
    await expect(page.getByRole("link", { name: "Studio" })).toBeVisible();
    expect(await mainWidth(page)).toBeGreaterThan(200);

    await page.getByRole("link", { name: "Chat", exact: true }).click();
    await expect(page.getByTestId("left-nav")).toBeHidden();
    await expect(page.getByRole("heading", { name: "Ask about your data" })).toBeVisible();

    await expect(page.getByTestId("source-panel")).toHaveCount(0);
    await page.getByTestId("source-panel-open").click();
    await expect(page.getByTestId("source-panel")).toBeVisible();
    const sourceSlot = page.getByTestId("source-panel-slot");
    const sourceBox = await sourceSlot.boundingBox();
    expect(sourceBox?.width ?? 0).toBeLessThan(8);
    expect(await mainWidth(page)).toBeGreaterThan(200);
    expect(await documentOverflowX(page)).toBeLessThanOrEqual(1);
  });
});

test.describe("STUDIO-MOBILE-03 topbar 390px", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("New menu is hit-testable; Space and Sources do not overlap the h1", async ({
    page,
  }) => {
    await page.goto("/");
    await expect(
      page.getByRole("heading", { name: /Ask (about your|your company's) data/ }),
    ).toBeVisible();

    const headerOverflow = await page.locator("header").evaluate(
      (el) => el.scrollWidth - el.clientWidth,
    );
    expect(headerOverflow).toBeLessThanOrEqual(1);
    expect(await documentOverflowX(page)).toBeLessThanOrEqual(1);

    const space = page.getByLabel("Space", { exact: true });
    await expect(space).toBeVisible();
    const spaceBox = await space.boundingBox();
    expect(spaceBox?.width ?? 0).toBeGreaterThanOrEqual(128);

    const newBtn = page.getByRole("button", { name: "New", exact: true });
    await expect(newBtn).toBeVisible();
    const newBox = await newBtn.boundingBox();
    expect(newBox).toBeTruthy();
    const newHit = await page.evaluate(
      ({ x, y }) => {
        const el = document.elementFromPoint(x, y);
        return el?.closest("button")?.textContent?.trim() ?? "";
      },
      { x: newBox!.x + newBox!.width / 2, y: newBox!.y + newBox!.height / 2 },
    );
    expect(newHit).toContain("New");

    await newBtn.click();
    const menu = page.getByTestId("topbar-new-menu");
    await expect(menu).toBeVisible();
    const item = page.getByRole("menuitem", { name: "New Space" });
    await expect(item).toBeVisible();
    const itemBox = await item.boundingBox();
    expect(itemBox).toBeTruthy();
    expect(itemBox!.height).toBeGreaterThan(16);
    const itemHit = await page.evaluate(
      ({ x, y }) => {
        const el = document.elementFromPoint(x, y);
        return el?.closest("button")?.textContent?.trim() ?? "";
      },
      { x: itemBox!.x + itemBox!.width / 2, y: itemBox!.y + itemBox!.height / 2 },
    );
    expect(itemHit).toBe("New Space");
    await item.click();
    await expect(page.getByRole("heading", { name: "Spaces", level: 1 })).toBeVisible();

    await page.goto("/");
    const h1 = page.getByRole("heading", { level: 1 });
    const sources = page.getByTestId("source-panel-open");
    await expect(h1).toBeVisible();
    await expect(sources).toBeVisible();
    const h1Box = await h1.boundingBox();
    const srcBox = await sources.boundingBox();
    expect(h1Box).toBeTruthy();
    expect(srcBox).toBeTruthy();
    const overlap =
      !(
        h1Box!.x + h1Box!.width <= srcBox!.x ||
        srcBox!.x + srcBox!.width <= h1Box!.x ||
        h1Box!.y + h1Box!.height <= srcBox!.y ||
        srcBox!.y + srcBox!.height <= h1Box!.y
      );
    expect(overlap).toBe(false);
  });
});

test.describe("STUDIO-MOBILE-01 desktop lg", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("chat keeps a docked Sources column", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByTestId("source-panel")).toBeVisible();
    await expect(page.getByTestId("source-panel-open")).toHaveCount(0);
    await expect(page.getByRole("heading", { name: /Ask (about your|your company's) data/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "+ New" })).toBeVisible();
    await expect(page.getByText("Switch to Operate")).toBeVisible();
    await expect(page.getByText("Manage", { exact: true })).toBeVisible();
    await expect(page.getByTestId("topbar-title")).toHaveCount(0);
  });

  test("studio keeps the two-column files grid without a mobile toggle", async ({
    page,
  }) => {
    await page.goto("/studio");
    await expect(page.getByRole("heading", { name: "Studio", level: 1 })).toBeVisible();
    await expect(page.getByTestId("studio-sources-toggle")).toBeHidden();
    await expect(page.getByTestId("studio-sources-close")).toBeHidden();
    await expect(page.getByTestId("studio-files")).toBeVisible();
    await expect(page.getByTestId("sql-source-panel")).toBeVisible();
    const filesBox = await page.getByTestId("studio-files").boundingBox();
    const previewBox = await page.getByTestId("studio-preview").boundingBox();
    const sqlBox = await page.getByTestId("sql-source-panel").boundingBox();
    expect(filesBox).toBeTruthy();
    expect(previewBox).toBeTruthy();
    expect(sqlBox).toBeTruthy();
    expect(filesBox!.x + filesBox!.width).toBeLessThanOrEqual(previewBox!.x + 4);
    expect(Math.abs(filesBox!.y - previewBox!.y)).toBeLessThan(12);
    expect(sqlBox!.y).toBeGreaterThan(previewBox!.y);
    expect(sqlBox!.width).toBeGreaterThan(filesBox!.width);
  });
});
