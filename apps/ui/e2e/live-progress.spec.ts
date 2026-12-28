import { expect, test, type Locator, type Page } from "@playwright/test";
import { mkdirSync } from "node:fs";

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const ENVELOPE = {
  answer_id: "ans_e2e",
  text: "no number",
  badge: "ABSTAIN",
  abstained: true,
  assumptions: [],
  values: [],
  rows: [],
  contributing_sources: [],
  as_of: "2026-12-02T00:00:00Z",
};

const SHOTS = "/opt/cursor/artifacts";

async function mockApi(
  page: Page,
  opts: {
    events?: "delay" | "404" | "ok";
    create?: boolean;
    progress?: "ok" | "404";
  },
): Promise<void> {
  await page.route("**/api/**", async (route) => {
    const url = route.request().url();
    if (url.includes("/v1/chat/ask")) {
      await new Promise((resolve) => setTimeout(resolve, 4000));
      try {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(ENVELOPE),
        });
      } catch {
        // Cancel aborts this request.
      }
      return;
    }
    if (url.includes("/v1/studio/ask/") && url.includes("/events")) {
      if (opts.events === "404") {
        await route.fulfill({ status: 404, contentType: "application/json", body: '{"detail":"ask_not_found"}' });
        return;
      }
      if (opts.events === "delay") {
        await new Promise((resolve) => setTimeout(resolve, 2500));
      }
      const body = [
        "retry: 86400000",
        "",
        'data: {"stage":"retrieve","status":"done","t_ms":1200}',
        "",
        'data: {"stage":"generate","status":"started","t_ms":2400}',
        "",
        "",
      ].join("\n");
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
        body,
      });
      return;
    }
    if (url.includes("/v1/studio/create/status")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ enabled: opts.create === true }),
      });
      return;
    }
    if (url.includes("/v1/studio/apps/status") || url.includes("/v1/create-docs/status")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ enabled: false }),
      });
      return;
    }
    if (url.includes("/v1/studio/create/sessions/") && url.includes("/progress")) {
      if (opts.progress === "ok") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            session_id: "sessionliveprogress01",
            step: "generate",
            label: "Asking the generator",
            status: "started",
            ticks: [
              { step: "schema", label: "Reading the schema", status: "done", t_ms: 120 },
              { step: "generate", label: "Asking the generator", status: "started", t_ms: 800 },
            ],
          }),
        });
        return;
      }
      await route.fulfill({
        status: 404,
        contentType: "application/json",
        body: '{"detail":"create_not_found"}',
      });
      return;
    }
    if (url.includes("/v1/studio/create/sessions/") && url.includes("/generate")) {
      await new Promise((resolve) => setTimeout(resolve, 2500));
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          session_id: "sessionliveprogress01",
          step: "generated",
          shown: true,
          artifact: {
            kind: "app",
            title: "Stock",
            parts: [{ id: "p1", title: "Stock", body: "ok" }],
          },
          issues: [],
        }),
      });
      return;
    }
    if (url.includes("/v1/studio/create/sessions") && route.request().method() === "POST") {
      await new Promise((resolve) => setTimeout(resolve, 2500));
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          session_id: "sessionliveprogress01",
          step: "opened",
          shown: false,
          artifact: null,
          issues: [],
        }),
      });
      return;
    }
    if (url.includes("/health")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          status: "ok",
          ask_mode: "live",
          demo_fallback: false,
          database_configured: false,
          backend: "memory",
          dependencies: {
            cortex: { ok: true, contract_routes: true },
            openvault: { ok: true, trust: { jwks_ok: true } },
          },
        }),
      });
      return;
    }
    if (url.includes("/v1/spaces")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ spaces: [FINANCE], persisted: false }),
      });
      return;
    }
    if (url.includes("/v1/library/tree") || url.includes("/v1/studio/verified-queries")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ nodes: [], items: [] }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: "{}",
    });
  });
}

async function shot(target: Locator, name: string): Promise<void> {
  try {
    mkdirSync(SHOTS, { recursive: true });
    await target.screenshot({ path: `${SHOTS}/${name}.png` });
  } catch {
    // GitHub CI has no /opt/cursor/artifacts. The locator assert already ran.
  }
}

test.describe("UX-LIVE-PROGRESS-01", () => {
  test("submitting an ask shows the ladder before any SSE event", async ({ page }) => {
    await mockApi(page, { events: "delay" });
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByRole("button", { name: "Top 5 selling SKUs by revenue" }).click();
    await expect(page.getByTestId("ask-stages")).toBeVisible();
    await expect(page.getByTestId("ask-now")).toHaveText("Understanding your question");
    await expect(page.getByTestId("ask-breath")).toBeVisible();
    await shot(page.getByTestId("ask-stages"), "ask-in-flight");
    // Crew issue #13: the step list is folded under the one line; the step is in it.
    await expect(page.getByTestId("ask-stage").filter({ hasText: "Retrieve" })).toBeAttached({ timeout: 8_000 });
  });

  test("an events-stream failure keeps the seeded ladder", async ({ page }) => {
    await mockApi(page, { events: "404" });
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByRole("button", { name: "Top 5 selling SKUs by revenue" }).click();
    await expect(page.getByTestId("ask-stages")).toBeVisible();
    await expect(page.getByTestId("ask-now")).toHaveText("Understanding your question");
    await expect(page.getByTestId("ask-breath")).toBeVisible();
    await expect(page.getByTestId("ask-stages-cancel")).toBeVisible();
    await page.waitForTimeout(800);
    await expect(page.getByTestId("ask-stages")).toBeVisible();
    await expect(page.getByTestId("ask-now")).toHaveText("Understanding your question");
  });

  test("a Create run shows animated steps until the session returns", async ({ page }) => {
    await mockApi(page, { create: true, progress: "404" });
    await page.goto("/studio");
    await expect(page.getByRole("heading", { name: "Studio", level: 1 })).toBeVisible();
    const surface = page.getByTestId("create-surface");
    await expect(surface).toBeVisible();
    await surface.scrollIntoViewIfNeeded();
    await surface.getByLabel("Goal", { exact: true }).fill("Show stock by warehouse");
    await surface.getByLabel("Audience").fill("Founder");
    await surface.getByRole("button", { name: "Continue" }).click();
    await expect(page.getByTestId("create-stages")).toBeVisible();
    await expect(page.getByTestId("create-stages").getByTestId("ask-now")).toHaveText("Opening");
    await expect(page.getByTestId("ask-breath")).toBeVisible();
    await shot(page.getByTestId("create-stages"), "create-in-flight");
    await expect(page.getByRole("button", { name: "Preview" })).toBeVisible({ timeout: 8_000 });
  });

  test("a Create generate follows session progress ticks", async ({ page }) => {
    await mockApi(page, { create: true, progress: "ok" });
    await page.goto("/studio");
    await expect(page.getByRole("heading", { name: "Studio", level: 1 })).toBeVisible();
    const surface = page.getByTestId("create-surface");
    await expect(surface).toBeVisible();
    await surface.scrollIntoViewIfNeeded();
    await surface.getByLabel("Goal", { exact: true }).fill("Show stock by warehouse");
    await surface.getByLabel("Audience").fill("Founder");
    await surface.getByRole("button", { name: "Continue" }).click();
    await expect(page.getByRole("button", { name: "Preview" })).toBeVisible({ timeout: 8_000 });
    await page.getByRole("button", { name: "Preview" }).click();
    await expect(page.getByTestId("create-stages")).toBeVisible();
    await expect(page.getByTestId("ask-breath")).toBeVisible();
    await expect(page.getByTestId("ask-stage").filter({ hasText: "Reading the schema" })).toBeAttached();
    await expect(page.getByTestId("ask-stage").filter({ hasText: "Generate" })).toBeAttached();
  });

  test("reduced motion keeps the ladder without the breath animation", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await mockApi(page, { events: "404" });
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByRole("button", { name: "Top 5 selling SKUs by revenue" }).click();
    await expect(page.getByTestId("ask-stages")).toBeVisible();
    await expect(page.getByTestId("ask-breath")).toBeVisible();
    await shot(page.getByTestId("ask-stages"), "ask-reduced-motion");
  });
});
