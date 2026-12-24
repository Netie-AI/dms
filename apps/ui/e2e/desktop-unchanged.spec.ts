import { expect, test, type Page } from "@playwright/test";

/**
 * The phone work (IPHONE-PWA-01..03) is scoped below lg. A comparison of this
 * branch against main at 1280px found desktop changes that had slipped in; each
 * one is pinned here on the rendered page so it cannot come back.
 */

test.use({ viewport: { width: 1280, height: 800 } });

const UNAVAILABLE = { ok: false, error: "unreachable: ConnectError", hint: "Start the engine, then Refresh." };

async function stubOntologyDown(page: Page) {
  await page.route("**/api/v1/ontology**", (route) =>
    route.fulfill({ json: { ...UNAVAILABLE, section: "summary" } }),
  );
}

async function operate(page: Page, route: string) {
  await page.goto("/");
  await page.getByRole("button", { name: "Switch to operator mode" }).click();
  await page.evaluate((r) => {
    history.pushState({}, "", r);
    dispatchEvent(new PopStateEvent("popstate"));
  }, route);
  await page.waitForLoadState("networkidle");
}

test("the scope chip spans the composer, like the question field under it", async ({ page }) => {
  await page.goto("/");
  await page.waitForLoadState("networkidle");
  const chip = (await page.getByTestId("scope-chip").boundingBox())!;
  const form = (await page.locator("form").boundingBox())!;
  expect(Math.round(chip.x)).toBe(Math.round(form.x));
  expect(Math.round(chip.width)).toBe(Math.round(form.width));
});

test("desktop has no phone chrome: no tab bar, no install hint, hamburger present", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.getByTestId("tab-bar")).toHaveCount(0);
  await expect(page.getByTestId("install-hint")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Toggle sidebar" })).toBeVisible();
  await expect(page.getByTestId("source-panel")).not.toHaveAttribute("role", "dialog");
  await expect(page.locator("main").first()).not.toHaveAttribute("inert", "");
});

test("Spaces shows no derived-ontology card (it is a phone screen for now)", async ({ page }) => {
  await page.goto("/spaces");
  await expect(page.getByRole("heading", { name: "Spaces", level: 1 })).toBeVisible();
  await page.waitForLoadState("networkidle");
  await expect(page.getByTestId("space-ontology-card")).toHaveCount(0);
});

test("Ontology with the engine down shows main's honest card, not tiles or tabs", async ({ page }) => {
  await stubOntologyDown(page);
  await operate(page, "/ontology");
  // origin/main (R1-UI-COPY-01, ontologyHonestCard): an ok:false store is one named card.
  const card = page.getByTestId("ontology-honest-card");
  await expect(card).toBeVisible();
  await expect(card).toHaveAttribute("data-reason", "store_unreadable");
  await expect(card).toContainText("Ontology store could not be read");
  // The phone-only card is not rendered at lg.
  await expect(page.getByTestId("ontology-unavailable")).toHaveCount(0);
  await expect(page.getByText("Object types")).toHaveCount(0);
  await expect(page.getByRole("tab")).toHaveCount(0);
});

/** A healthy, empty store: the tiles and tabs render, so their desktop layout can be measured. */
async function stubOntologyHealthy(page: Page) {
  await page.route("**/api/v1/ontology**", (route) => {
    const section = new URL(route.request().url()).pathname.split("/").pop() ?? "";
    const bodies: Record<string, unknown> = {
      ontology: {
        ok: true,
        pack: "test",
        counts: { object_types: 0, properties: 0, sensitive_properties: 0, link_types: 0, action_types: 0, action_tools: 0, action_events: 0, functions: 0, metrics: 0 },
        objects_without_metrics: [],
      },
      objects: { ok: true, object_types: [] },
      links: { ok: true, link_types: [] },
      actions: { ok: true, action_types: [] },
      functions: { ok: true, functions: [] },
      metrics: { ok: true, metrics: [] },
      graph: { ok: true, nodes: [], edges: [] },
    };
    return route.fulfill({ json: bodies[section] ?? { ok: true } });
  });
}

test("Ontology tabs keep their 8px gap and the filter sits on the same row", async ({ page }) => {
  await stubOntologyHealthy(page);
  await operate(page, "/ontology");
  await expect(page.getByTestId("ontology-honest-card")).toHaveCount(0);
  const tabs = await page.getByRole("tab").all();
  expect(tabs.length, "the tabs render for a healthy store").toBeGreaterThan(1);
  const boxes = await Promise.all(tabs.map(async (t) => (await t.boundingBox())!));
  for (let i = 1; i < boxes.length; i += 1) {
    expect(Math.round(boxes[i].x - (boxes[i - 1].x + boxes[i - 1].width))).toBe(8);
    expect(Math.round(boxes[i].y)).toBe(Math.round(boxes[0].y));
  }
  const filter = (await page.getByPlaceholder(/Filter objects/).boundingBox())!;
  expect(filter.y).toBeLessThan(boxes[0].y + boxes[0].height);
  expect(filter.height).toBe(32);
});

test("the answer comes first, then one row of tools, and More opens the rest", async ({ page }) => {
  await page.goto("/");
  await page.getByPlaceholder(/Ask about your data/).fill("Top 5 selling SKUs by revenue");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const answer = page.getByTestId("answer-message");
  await expect(answer).toBeVisible({ timeout: 20_000 });
  const row = answer.getByTestId("answer-actions").locator("> *");
  expect(await row.allInnerTexts()).toEqual(["Download Excel", "Chart", "View SQL", "Share answer", "More"]);
  // Both read in one frame: the thread may still be scrolling to the new answer.
  const at = await answer.evaluate((card) => {
    const text = card.querySelector('[data-testid="answer-text"]')!.getBoundingClientRect();
    const tools = [...card.querySelector('[data-testid="answer-actions"]')!.children].map((e) => e.getBoundingClientRect().top);
    return { gap: Math.min(...tools) - text.bottom, rows: new Set(tools.map(Math.round)).size };
  });
  expect(at.gap).toBeGreaterThanOrEqual(0);
  expect(at.rows).toBe(1);

  // Nothing is lost: from the keyboard, More opens every other tool by its name.
  const csv = answer.getByRole("button", { name: "Download CSV" });
  await expect(csv).toHaveCount(0);
  const more = answer.getByRole("button", { name: "More tools" });
  await more.focus();
  await page.keyboard.press("Enter");
  await expect(more).toHaveAttribute("aria-expanded", "true");
  for (const name of ["Download CSV", "Download Word", "Download slides", "Insights", "Create app", "Power BI", "Superset", "Check accuracy", "Copilot prompts", "Show me why"]) {
    await expect(answer.getByRole("button", { name })).toBeVisible();
  }
  for (const name of ["Trust runs", "Audit log"]) await expect(answer.getByRole("link", { name })).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(csv).toBeFocused();
});

test("numbers line up on the right with one number of decimals", async ({ page }) => {
  await page.goto("/");
  await page.getByPlaceholder(/Ask about your data/).fill("Top 5 selling SKUs by revenue");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const table = page.getByTestId("answer-message").getByTestId("rows-table").first();
  await expect(table).toBeVisible({ timeout: 20_000 });
  const cells = table.locator("tbody tr td:last-child");
  expect(await cells.allInnerTexts()).toEqual(["8,312.50", "5,670.00", "3,915.00", "2,925.00", "2,640.00"]);
  expect(await cells.first().evaluate((e) => getComputedStyle(e).textAlign)).toBe("right");
});

test("the thread still scrolls to the newest answer's foot, not its top", async ({ page }) => {
  // The phone scrolls a finished answer to its top. Desktop keeps main's behaviour:
  // the end of the thread (the Continue row) is in view.
  await page.goto("/");
  const scroller = page.getByTestId("chat-scroll");
  for (const q of ["Top 5 selling SKUs by revenue", "Show warehouse capacity utilisation"]) {
    await page.getByPlaceholder(/Ask about your data/).fill(q);
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByText("Thinking…")).toHaveCount(0, { timeout: 20_000 });
  }
  await expect(page.getByTestId("answer-message")).toHaveCount(2);
  // Wait until the smooth scroll has stopped, then read one frame.
  const m = await scroller.evaluate(
    (el) =>
      new Promise<{ top: number; height: number; client: number }>((resolve) => {
        let last = -1;
        let still = 0;
        const tick = () => {
          still = el.scrollTop === last ? still + 1 : 0;
          last = el.scrollTop;
          if (still >= 20) resolve({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });
          else requestAnimationFrame(tick);
        };
        tick();
      }),
  );
  expect(m.height).toBeGreaterThan(m.client); // the thread is long enough to scroll
  // scrollIntoView(end) stops above the scroller's 24px bottom padding, as on main.
  expect(m.top + m.client).toBeGreaterThanOrEqual(m.height - 40);
});
