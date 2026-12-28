import fs from "node:fs";
import path from "node:path";
import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * APP-SWITCHER-01: the Netie tile at the top left opens the other apps of this install. The element
 * is Netie Crew's own (src/netie-bar, tested there in depth); here is what DMS does with it: it asks
 * for nothing while the server has no list, it keeps its own mark while there is nothing to switch
 * to, it works by keyboard and by touch, it follows the look that was pinned here, nothing beside it
 * jumps, and "Make it a job" goes to the Crew of the list. Only the UI server is needed. Pictures of
 * the open menu go to test-results/app-switch/.
 */

const SHOTS = path.join(process.cwd(), "test-results", "app-switch");
/** DMS is in the list by the address it has here, so the menu has nothing to rename. */
const HERE = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3000";
const LIST = [
  { id: "crew", name: "Crew", url: "https://apps.example.test:8443/app", about: "Helpers, jobs, mail, tasks", up: true, needs: null },
  { id: "dms", name: "DMS", url: HERE, about: "Ask your business data", up: true, needs: null },
  { id: "airgpt", name: "AirGPT", url: "http://127.0.0.1:8765", about: "Chat on your own computer", up: null, needs: null },
  { id: "deck", name: "Deck Studio", url: "https://apps.example.test:8450", about: "Slides and documents", up: false, needs: null },
];

const ANSWER = {
  answer_id: "ans_switch",
  text: "Revenue in November was RM 48,210.50 in KL.",
  values: [{ id: "v1", value: 48210.5, unit: "MYR", label: "KL revenue" }],
  badge: "L2_VALIDATED",
  abstained: false,
  assumptions: [],
  as_of: "2026-12-24T00:00:00Z",
  contributing_sources: [],
  audit_id: "aud_look",
  ask_mode: "live",
  rows: [{ region: "KL", revenue_myr: 48210.5 }],
};

const SPACES = [
  { id: "sp_shop", name: "Shop", description: "", source_count: 1 },
  { id: "sp_store", name: "Store", description: "", source_count: 1 },
];

type Stub = { apps?: unknown[] | null; look?: "light" | "dark"; spaces?: unknown[] };

/** The API, stubbed. `apps` null: the server has no list, so /v1/features says so. Gives back what was asked. */
async function open(page: Page, { apps = LIST, look = "light", spaces = [] }: Stub = {}): Promise<string[]> {
  const asked: string[] = [];
  page.on("request", (r) => asked.push(new URL(r.url()).pathname));
  await page.emulateMedia({ colorScheme: look });
  await page.route("**/api/**", async (route: Route) => {
    const p = new URL(route.request().url()).pathname;
    if (p === "/api/v1/features") return route.fulfill({ json: { suite: apps !== null } });
    if (p === "/api/v1/suite") return route.fulfill({ json: { here: "dms", apps } });
    if (p === "/api/health") return route.fulfill({ json: { status: "ok", ask_mode: "live", demo_fallback: false } });
    if (p === "/api/v1/spaces") return route.fulfill({ json: { spaces, persisted: true } });
    if (p === "/api/v1/chat/ask") return route.fulfill({ json: ANSWER });
    if (p.includes("/events") || p.includes("/status")) return route.fulfill({ status: 404, json: { detail: "Not Found" } });
    return route.fulfill({ json: {} });
  });
  await page.goto("/");
  await expect(page.getByTestId("netie-switch")).toBeVisible();
  return asked;
}

const tile = (page: Page) => page.getByRole("button", { name: "DMS, Netie apps" });
const menu = (page: Page) => page.getByRole("menu", { name: "Netie apps" });

async function ask(page: Page) {
  const box = page.locator("textarea").first();
  await box.fill("Revenue by region last month");
  await box.press("Enter");
  await expect(page.getByTestId("answer-message").last().getByTestId("answer-text")).toContainText("RM 48,210.50");
}

test.describe("the app switcher", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("without a list DMS asks for nothing and shows its own mark", async ({ page }) => {
    const asked = await open(page, { apps: null });
    await page.waitForLoadState("networkidle");
    await expect(page.getByTestId("netie-switch-fallback")).toBeVisible();
    await expect(tile(page)).toHaveCount(0);
    expect(asked.filter((p) => p.includes("suite") || p.includes("netie-bar.js"))).toEqual([]);
  });

  test("with fewer than two apps nothing is drawn", async ({ page }) => {
    for (const apps of [[], [LIST[1]], [LIST[1], { id: "crew", url: "javascript:alert(1)" }]]) {
      const asked = await open(page, { apps });
      await expect.poll(() => asked.filter((p) => p === "/api/v1/suite").length).toBeGreaterThan(0);
      await page.waitForLoadState("networkidle");
      await expect(page.getByTestId("netie-switch-fallback")).toBeVisible();
      await expect(tile(page)).toHaveCount(0);
      await page.unrouteAll();
    }
  });

  test("the keyboard alone is enough", async ({ page }) => {
    await open(page);
    await tile(page).focus();
    await page.keyboard.press("Enter");
    await expect(menu(page)).toBeVisible();
    await expect(page.getByRole("menuitemradio", { name: "DMS" })).toBeFocused();
    await expect(page.getByRole("menuitemradio", { name: "DMS" })).toBeChecked();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("menuitem", { name: "AirGPT" })).toBeFocused();
    await expect(page.getByRole("menuitem", { name: "Deck Studio Not answering" })).toBeVisible();
    await expect(page.getByRole("menuitem", { name: "Crew" })).toHaveAttribute("href", "https://apps.example.test:8443/app");
    await page.keyboard.press("Escape");
    await expect(menu(page)).toBeHidden();
    await expect(tile(page)).toBeFocused();
  });

  test("the menu has the look that was pinned here", async ({ page }) => {
    await open(page, { look: "dark" });
    const ground = async () => {
      await tile(page).click();
      const colour = await menu(page).evaluate((el) => getComputedStyle(el).backgroundColor);
      await page.keyboard.press("Escape");
      await expect(menu(page)).toBeHidden();
      return colour;
    };
    expect(await ground()).toBe("rgb(28, 32, 31)");
    await page.getByTestId("look-switch").click(); // system, then light
    expect(await ground()).toBe("rgb(255, 255, 255)");
  });

  /** What Crew gets with "Make it a job": the text, the app it comes from and the way back. */
  async function handed(page: Page) {
    const href = (await page.getByTestId("answer-make-job").last().getAttribute("href")) ?? "";
    expect(href.startsWith("https://apps.example.test:8443/app#/jobs?new=")).toBe(true);
    return new URLSearchParams(href.slice(href.indexOf("?") + 1));
  }

  test("Make it a job goes to the Crew of the list, with a way back to the question", async ({ page }) => {
    await open(page);
    await ask(page);
    const params = await handed(page);
    expect(params.get("new")).toBe("Revenue by region last month");
    expect(params.get("from")).toBe("dms");
    expect(params.get("ref")).toBe(`${HERE}/#ask=Revenue%20by%20region%20last%20month`);
  });

  test("the way back puts the question in the box, in its Space, and asks nothing by itself", async ({ page }) => {
    const asked = await open(page, { spaces: SPACES });
    await page.locator("#space-switcher").selectOption("sp_store");
    await ask(page);
    const ref = (await handed(page)).get("ref") ?? "";
    asked.length = 0;
    await page.goto("about:blank");
    await page.goto(ref); // as from Crew: the page is opened new, and what was on it is gone
    await expect(page.locator("textarea").first()).toHaveValue("Revenue by region last month");
    await expect(page.locator("#space-switcher")).toHaveValue("sp_store");
    await expect(page.getByTestId("answer-message")).toHaveCount(0);
    expect(page.url(), "a reload does not fill the box again").toBe(`${HERE}/`);
    await page.waitForLoadState("networkidle");
    expect(asked).toContain("/api/v1/spaces");
    expect(asked).not.toContain("/api/v1/chat/ask");
  });

  test("without Crew in the list there is no Make it a job", async ({ page }) => {
    await open(page, { apps: LIST.slice(1) });
    await expect(tile(page)).toBeVisible();
    await ask(page);
    await expect(page.getByTestId("answer-make-job")).toHaveCount(0);
  });
});

for (const width of [347, 360, 390]) {
  test(`everything in the top bar is on a phone of ${width} px, also with the Guide beside it`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    for (const mode of ["cream", "graphite"]) {
      await page.addInitScript((m) => localStorage.setItem("dms-theme", m), mode);
      await open(page, { spaces: SPACES });
      await expect(tile(page)).toBeVisible();
      if (mode === "graphite") await expect(page.getByTestId("studio-guide-replay")).toBeVisible();
      const over = await page.evaluate(() => Math.max(...[...document.querySelectorAll("header > *")].map((el) => el.getBoundingClientRect().right)) - innerWidth);
      expect(over, mode).toBeLessThanOrEqual(0);
    }
  });
}

for (const size of [
  { name: "phone", width: 390, height: 844 },
  { name: "desk", width: 1440, height: 900 },
]) {
  test.describe(size.name, () => {
    test.use({ viewport: { width: size.width, height: size.height }, hasTouch: size.name === "phone" });

    test("nothing beside the tile moves when the list comes", async ({ page }) => {
      await open(page);
      await expect(tile(page)).toBeVisible(); // from now on this browser knows that there is a list
      await page.addInitScript(() => {
        const seen: number[] = ((window as unknown as { seen: number[] }).seen = []);
        const look = () => {
          const at = document.querySelector("#space-switcher")?.getBoundingClientRect().left;
          // When the typeface comes in, a word gets about one pixel wider. The list, when it pushes, moves this by a whole tile.
          if (at !== undefined && !(Math.abs(at - (seen.at(-1) ?? -99)) < 2)) seen.push(at);
          requestAnimationFrame(look);
        };
        requestAnimationFrame(look);
      });
      await page.reload();
      await expect(tile(page)).toBeVisible();
      await page.waitForLoadState("networkidle");
      const seen = await page.evaluate(() => (window as unknown as { seen: number[] }).seen);
      expect(seen, "one place from the first paint on").toHaveLength(1);
    });

    for (const look of ["light", "dark"] as const) {
      test(`the open menu, ${look}`, async ({ page }) => {
        await open(page, { look });
        if (size.name === "phone") await tile(page).tap();
        else await tile(page).click();
        await expect(menu(page)).toBeVisible();
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(400);
        fs.mkdirSync(SHOTS, { recursive: true });
        await page.screenshot({ path: path.join(SHOTS, `menu-${size.name}-${look}.png`) });
        const box = (await menu(page).boundingBox())!;
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(size.width);
        if (size.name === "phone") {
          expect(Math.round(box.y + box.height), "a sheet from below").toBe(size.height);
          for (const row of await menu(page).locator(".row").all()) {
            expect((await row.boundingBox())!.height).toBeGreaterThanOrEqual(44);
          }
        }
        const over = await page.evaluate(() => {
          const ends = [...document.querySelectorAll("header > *")].map((el) => el.getBoundingClientRect().right);
          return Math.max(document.documentElement.scrollWidth, ...ends) - innerWidth;
        });
        expect(over, "everything in the top bar is on the screen").toBeLessThanOrEqual(0);
      });
    }
  });
}
