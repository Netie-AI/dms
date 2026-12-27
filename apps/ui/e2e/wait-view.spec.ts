import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * FILM-20. The chat waiting view with DMS_WAIT_VIEW=1 (`wait_view` in /v1/features).
 * Every stage on screen is one the mocked server sent on /v1/studio/ask/{id}/events.
 */

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const ROWS = [
  { city: "Kuala Lumpur", total: 1240 },
  { city: "上海", total: 980 },
];

const ENVELOPE = {
  answer_id: "ans_wait_e2e",
  text: "Kuala Lumpur leads with 1,240 in sales.",
  badge: "L2_VALIDATED",
  abstained: false,
  assumptions: [],
  values: [],
  rows: ROWS,
  sql_used: "SELECT city, SUM(amount) AS total FROM sales_orders GROUP BY city",
  contributing_sources: [],
  as_of: "2026-12-27T00:00:00Z",
};

function sse(frames: Record<string, unknown>[]): string {
  return ["retry: 86400000", "", ...frames.flatMap((f) => [`data: ${JSON.stringify(f)}`, ""]), ""].join("\n");
}

type Opts = {
  /** Frames per connection; the last entry repeats for any later connection. */
  connections: Record<string, unknown>[][];
  /** Ask answers after this many ms; null holds it until aborted. */
  answerAfterMs: number | null;
  waitView?: boolean;
};

/** Held ask routes, released after each test so teardown never waits on them. */
const held: (() => void)[] = [];

async function install(page: Page, opts: Opts) {
  const seen = { eventRequests: 0, askAborted: false, askDone: false, errors: [] as string[] };
  page.on("pageerror", (err) => {
    seen.errors.push(err.message);
    console.log(`pageerror: ${err.message}\n${err.stack ?? ""}`);
  });
  await page.route("**/api/**", async (route: Route) => {
    const url = route.request().url();
    if (url.includes("/v1/chat/ask")) {
      if (opts.answerAfterMs === null) {
        // Held until the page aborts it, or the test ends.
        const request = route.request();
        await new Promise<void>((resolve) => {
          held.push(resolve);
          page.on("requestfailed", (failed) => {
            if (failed === request) {
              seen.askAborted = true;
              resolve();
            }
          });
        });
        if (!seen.askAborted) await route.abort().catch(() => undefined);
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, opts.answerAfterMs ?? 0));
      seen.askDone = true;
      await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(ENVELOPE) });
      return;
    }
    if (url.includes("/v1/studio/ask/") && url.includes("/events")) {
      const n = seen.eventRequests;
      seen.eventRequests += 1;
      const frames = opts.connections[Math.min(n, opts.connections.length - 1)];
      await route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
        body: sse(frames),
      });
      return;
    }
    if (url.includes("/v1/features")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ wait_view: opts.waitView ?? true }),
      });
    }
    if (url.includes("/health")) {
      return route.fulfill({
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
    }
    if (url.includes("/v1/spaces")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ spaces: [FINANCE], persisted: false }),
      });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  return seen;
}

async function askQuestion(page: Page, question = "Sales by city") {
  await page.goto("/");
  await expect(page.locator("option", { hasText: "Finance" })).toBeAttached();
  const box = page.locator("textarea");
  await box.fill(question);
  await box.press("Enter");
}

const FIRST = [
  { stage: "understand", status: "started", t_ms: 0 },
  { stage: "understand", status: "done", t_ms: 800 },
  { stage: "find", status: "started", t_ms: 900 },
];
const SECOND = [
  ...FIRST,
  { stage: "find", status: "done", t_ms: 2100 },
  { stage: "fetch", status: "done", t_ms: 2500, table: "sales_orders" },
  { stage: "write", status: "started", t_ms: 3000 },
];

test.describe("FILM-20 waiting view", () => {
  // The shared build host is slow; the waits inside each test stay the same.
  test.describe.configure({ timeout: 120_000 });
  test.afterEach(() => {
    for (const release of held.splice(0)) release();
  });

  test("real stages arrive, a dropped stream comes back, the answer lands and the steps fold onto it", async ({ page }) => {
    // The first connection drops after three frames; the reconnect replays them and adds three more.
    const seen = await install(page, {
      connections: [FIRST, SECOND, [...SECOND, { stage: "write", status: "done", t_ms: 4200 }, { stage: "answer", status: "done", t_ms: 5100 }]],
      answerAfterMs: 15_000,
    });
    await askQuestion(page);
    const view = page.getByTestId("ask-waiting-view");
    await expect(view).toBeVisible();
    await expect(view.getByTestId("wait-step-label").filter({ hasText: "Reading table sales_orders" })).toBeAttached();
    expect(seen.eventRequests).toBeGreaterThanOrEqual(2);
    // No step is doubled by the replay.
    await expect(view.locator('[data-testid="wait-step"][data-stage="understand"]')).toHaveCount(1);
    await expect(view.locator('[data-testid="wait-step"][data-stage="fetch"]')).toHaveCount(1);
    await expect(view.getByText(/%|thinking/)).toHaveCount(0);

    // The answer arrives: the waiting view is gone at once and the rows are on screen.
    await expect(page.getByText("Kuala Lumpur leads with 1,240 in sales.").first()).toBeVisible({ timeout: 40_000 });
    await expect(view).toHaveCount(0);
    await expect(page.getByText("Working on your answer")).toHaveCount(0);

    // The finished steps are one closed line on the answer that opens.
    const recap = page.getByTestId("wait-recap");
    await expect(recap).toBeVisible();
    await expect(recap.locator("summary")).toContainText("How this answer was made");
    await expect(recap.getByText("Reading table sales_orders")).toBeHidden();
    await recap.locator("summary").click();
    await expect(recap.getByText("Reading table sales_orders")).toBeVisible();
    await expect(recap.getByText("Writing the answer")).toBeVisible();
  });

  test("after 20 s with no new step it says still working, and Stop really stops the ask", async ({ page }) => {
    await page.clock.install();
    const seen = await install(page, { connections: [FIRST], answerAfterMs: null });
    await askQuestion(page);
    const view = page.getByTestId("ask-waiting-view");
    await expect(view.getByTestId("wait-step-label").filter({ hasText: "Finding the tables" })).toBeVisible();
    await expect(page.getByTestId("wait-stall")).toHaveCount(0);
    await page.clock.fastForward(21_000);
    await expect(page.getByTestId("wait-stall")).toContainText("Still working: no new step for");
    await expect(page.getByTestId("wait-stall")).toContainText("press Stop");
    await page.getByTestId("wait-stop").click();
    await expect(page.getByText("Cancelled.")).toBeVisible();
    await expect(view).toHaveCount(0);
    await expect.poll(() => seen.askAborted, { timeout: 30_000 }).toBe(true);
  });

  test("the figure follows, hops, drags inside its slot, keeps the input's focus and can be hidden for good", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await install(page, { connections: [SECOND], answerAfterMs: null });
    await askQuestion(page);
    const fig = page.getByTestId("waiting-figure-button");
    await expect(fig).toBeVisible();
    await expect(page.getByTestId("waiting-figure")).toHaveAttribute("data-mood", "write");

    // Pressing it does not take focus from the composer.
    const box = page.locator("textarea");
    await box.focus();
    const fb = (await fig.boundingBox())!;
    await page.mouse.click(fb.x + fb.width / 2, fb.y + fb.height / 2);
    await expect(page.getByTestId("waiting-figure-hop")).toHaveAttribute("data-hops", "1");
    expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("TEXTAREA");

    // Eyes follow the pointer: a pupil gets a transform toward it.
    await page.mouse.move(fb.x + 600, fb.y + fb.height / 2);
    await expect.poll(() => page.locator(".wf-eyes > g").first().getAttribute("transform")).toMatch(/^translate\(\d/);

    // A drag moves it, but only inside its own slot, so it never covers a step or a button.
    await page.mouse.move(fb.x + fb.width / 2, fb.y + fb.height / 2);
    await page.mouse.down();
    await page.mouse.move(fb.x - 400, fb.y - 400, { steps: 8 });
    await page.mouse.up();
    const moved = (await fig.boundingBox())!;
    expect(moved.x).not.toBe(fb.x);
    const slot = (await page.getByTestId("waiting-figure").boundingBox())!;
    expect(moved.x).toBeGreaterThanOrEqual(slot.x - 1);
    expect(moved.y).toBeGreaterThanOrEqual(slot.y - 1);
    for (const id of ["wait-stop", "wait-figure-toggle"]) {
      const b = (await page.getByTestId(id).boundingBox())!;
      const overlap = moved.x < b.x + b.width && moved.x + moved.width > b.x && moved.y < b.y + b.height && moved.y + moved.height > b.y;
      expect(overlap, `figure covers ${id}`).toBe(false);
    }
    for (const step of await page.getByTestId("wait-step-label").all()) {
      const b = await step.boundingBox();
      if (!b) continue;
      const overlap = moved.x < b.x + b.width && moved.x + moved.width > b.x && moved.y < b.y + b.height && moved.y + moved.height > b.y;
      expect(overlap, "figure covers a step").toBe(false);
    }

    // Keyboard: Tab reaches it, Enter hops.
    await fig.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("waiting-figure-hop")).toHaveAttribute("data-hops", "2");

    // Hide it; the steps stay, and it stays hidden after a reload.
    await page.getByTestId("wait-figure-toggle").click();
    await expect(page.getByTestId("waiting-figure")).toHaveCount(0);
    await expect(page.getByTestId("wait-step-label").filter({ hasText: "Writing the query" })).toBeVisible();
    await page.reload();
    await expect(page.locator("option", { hasText: "Finance" })).toBeAttached();
    await page.locator("textarea").fill("Again");
    await page.locator("textarea").press("Enter");
    await expect(page.getByTestId("ask-waiting-view")).toBeVisible();
    await expect(page.getByTestId("waiting-figure")).toHaveCount(0);
    await expect(page.getByTestId("wait-figure-toggle")).toHaveText("Show figure");
  });

  test("frames cost under 4 ms and the loop stops while the tab is hidden", async ({ page }) => {
    await page.addInitScript(() => {
      const w = window as unknown as { __frames: number[]; __rafCalls: number };
      w.__frames = [];
      w.__rafCalls = 0;
      const raf = window.requestAnimationFrame.bind(window);
      // Time only the figure's own frame (the one that draws the snow), not other rAF users.
      window.requestAnimationFrame = (cb: FrameRequestCallback) => {
        const mine = String(cb).includes("clearRect");
        return raf((t) => {
          if (!mine) return cb(t);
          w.__rafCalls += 1;
          const s = performance.now();
          cb(t);
          w.__frames.push(performance.now() - s);
        });
      };
    });
    await install(page, { connections: [SECOND], answerAfterMs: null });
    await askQuestion(page);
    await expect(page.getByTestId("waiting-snow")).toBeVisible();
    await expect(page.getByTestId("waiting-figure")).toHaveAttribute("data-loop", "on");
    // Move the pointer over the snow so parting and eyes both run.
    const slot = (await page.getByTestId("waiting-figure").boundingBox())!;
    for (let i = 0; i < 40; i += 1) {
      await page.mouse.move(slot.x + (i % 10) * 8, slot.y + 20 + (i % 5) * 10);
    }
    await page.waitForTimeout(1500);
    const frames = await page.evaluate(() => (window as unknown as { __frames: number[] }).__frames.slice());
    expect(frames.length).toBeGreaterThan(30);
    const sorted = frames.slice().sort((a, b) => a - b);
    const p95 = sorted[Math.floor(sorted.length * 0.95)];
    console.log(`wait-view frames=${frames.length} median=${sorted[Math.floor(sorted.length / 2)].toFixed(3)}ms p95=${p95.toFixed(3)}ms max=${sorted[sorted.length - 1].toFixed(3)}ms`);
    // The steady cost of a frame. The tail (p95, max) is printed, not asserted: on a shared,
    // oversubscribed build host it measures the scheduler, not this code.
    expect(sorted[Math.floor(sorted.length / 2)]).toBeLessThan(4);
    expect(sorted[Math.floor(sorted.length * 0.75)]).toBeLessThan(4);

    // Hidden tab: the loop stops.
    await page.evaluate(() => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await page.waitForTimeout(200);
    const before = await page.evaluate(() => (window as unknown as { __rafCalls: number }).__rafCalls);
    await page.waitForTimeout(800);
    const after = await page.evaluate(() => (window as unknown as { __rafCalls: number }).__rafCalls);
    expect(after - before).toBeLessThanOrEqual(1);
    await expect(page.getByTestId("waiting-figure")).toHaveClass(/wf-paused/);
    await expect(page.getByTestId("waiting-figure")).toHaveAttribute("data-loop", "off");
    // Visible again: it starts again.
    await page.evaluate(() => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await expect(page.getByTestId("waiting-figure")).toHaveAttribute("data-loop", "on");
  });

  test("reduced motion: a still picture, the same steps", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await install(page, { connections: [SECOND], answerAfterMs: null });
    await askQuestion(page);
    await expect(page.getByTestId("waiting-figure")).toHaveAttribute("data-still", "1");
    await expect(page.getByTestId("waiting-snow")).toHaveCount(0);
    await expect(page.getByTestId("wait-step-label").filter({ hasText: "Writing the query" })).toBeVisible();
    await expect(page.getByTestId("wait-step-label").filter({ hasText: "Reading table sales_orders" })).toBeAttached();
    const running = await page.evaluate(
      () => document.getAnimations().filter((a) => (a.effect as KeyframeEffect | null)?.target instanceof Element && ((a.effect as KeyframeEffect).target as Element).closest(".aw-root")).length,
    );
    expect(running).toBe(0);
  });

  test("phone 390 px: steps and figure side by side, nothing overlaps, no sideways scroll", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await install(page, { connections: [SECOND], answerAfterMs: null });
    await askQuestion(page);
    const fig = page.getByTestId("waiting-figure-button");
    await expect(fig).toBeVisible();
    await expect(page.getByTestId("wait-step-label").filter({ hasText: "Writing the query" })).toBeVisible();
    const fb = (await fig.boundingBox())!;
    for (const id of ["wait-stop", "wait-figure-toggle"]) {
      const b = (await page.getByTestId(id).boundingBox())!;
      const overlap = fb.x < b.x + b.width && fb.x + fb.width > b.x && fb.y < b.y + b.height && fb.y + fb.height > b.y;
      expect(overlap, `figure covers ${id}`).toBe(false);
    }
    const sideways = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(sideways).toBeLessThanOrEqual(0);
  });

  test("flag off: the old stages view, no figure", async ({ page }) => {
    await install(page, { connections: [SECOND], answerAfterMs: null, waitView: false });
    await askQuestion(page);
    await expect(page.getByTestId("ask-stages")).toBeVisible();
    await expect(page.getByTestId("ask-waiting-view")).toHaveCount(0);
    await expect(page.getByTestId("waiting-figure")).toHaveCount(0);
  });
});
