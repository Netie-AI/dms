import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * STUDIO-UI-04: with GET /v1/features all false, first load must not probe
 * unmounted routes (those 404). When a key is true, that probe still fires.
 */

const ROUTES = [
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
];

const PROBE_PREFIXES = [
  "/api/v1/auth/me",
  "/api/v1/feedback/status",
  "/api/v1/studio/skills/status",
  "/api/v1/catalog",
];

function isProbe(path: string): boolean {
  return PROBE_PREFIXES.some((p) => path === p || path.startsWith(`${p}?`) || path.startsWith(`${p}/`));
}

async function stubApi(page: Page, features: Record<string, boolean>) {
  await page.route("**/api/**", async (route: Route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/v1/features" || path === "/api/features") {
      return route.fulfill({ json: features });
    }
    if (isProbe(path)) {
      return route.fulfill({ status: 404, json: { detail: "not_mounted" } });
    }
    if (path === "/api/health") {
      return route.fulfill({
        json: { status: "ok", ask_mode: "live", demo_fallback: false },
      });
    }
    if (path === "/api/v1/spaces") {
      return route.fulfill({ json: { spaces: [], persisted: true } });
    }
    return route.fulfill({ status: 200, json: {} });
  });
}

test.describe("no 404 probes", () => {
  for (const route of ROUTES) {
    test(`no 404 probes on ${route}`, async ({ page }) => {
      const bad: string[] = [];
      const probes: string[] = [];
      page.on("response", (r) => {
        const url = r.url();
        if (!url.includes("/api/")) return;
        const path = new URL(url).pathname;
        if (isProbe(path)) probes.push(path);
        if (r.status() === 404) bad.push(url);
      });
      await stubApi(page, {
        ready_guide: false,
        sign: false,
        insight_proof: false,
        gov_console: false,
        actions: false,
      });
      await page.goto(route);
      await page.waitForLoadState("networkidle");
      expect(probes).toEqual([]);
      expect(bad).toEqual([]);
    });
  }

  test("sso true still probes /auth/me", async ({ page }) => {
    const probes: string[] = [];
    page.on("request", (req) => {
      const url = req.url();
      if (!url.includes("/api/")) return;
      const path = new URL(url).pathname;
      if (isProbe(path)) probes.push(path);
    });
    await stubApi(page, { sso: true });
    await page.goto("/");
    await page.waitForLoadState("networkidle");
    expect(probes.filter((p) => p === "/api/v1/auth/me").length).toBeGreaterThan(0);
  });

  test("feedback true still probes status", async ({ page }) => {
    const probes: string[] = [];
    page.on("request", (req) => {
      const url = req.url();
      if (!url.includes("/api/")) return;
      const path = new URL(url).pathname;
      if (isProbe(path)) probes.push(path);
    });
    await stubApi(page, { feedback: true });
    await page.goto("/");
    await page.waitForLoadState("networkidle");
    expect(probes.filter((p) => p === "/api/v1/feedback/status").length).toBeGreaterThan(0);
  });

  test("skills and catalog true still probe on Studio", async ({ page }) => {
    const probes: string[] = [];
    page.on("request", (req) => {
      const url = req.url();
      if (!url.includes("/api/")) return;
      const path = new URL(url).pathname;
      if (isProbe(path)) probes.push(path);
    });
    await stubApi(page, { skills: true, estate_catalog: true });
    await page.goto("/");
    const mode = page.getByRole("button", { name: "Switch to operator mode" });
    if (await mode.isVisible()) await mode.click();
    await page.goto("/studio");
    await page.waitForLoadState("networkidle");
    expect(probes.some((p) => p === "/api/v1/studio/skills/status")).toBe(true);
    expect(probes.some((p) => p === "/api/v1/catalog" || p.startsWith("/api/v1/catalog"))).toBe(
      true,
    );
  });
});
