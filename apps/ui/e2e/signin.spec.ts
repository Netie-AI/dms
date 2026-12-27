import { expect, test, type Page, type Route } from "@playwright/test";

/**
 * STUDIO-SIGNIN-01: Studio with sign-in on (DMS_SSO=1, DMS_CONNECT_AUTH=1).
 *
 * The stub server below behaves like the SSO middleware: every /api call but
 * login is 401 without a live session bearer. The test proves the UI signs a
 * person in, carries that person's session on the SQL connect and on chat,
 * and drops back to the sign-in screen when the session ends.
 */

const TOKEN = "tok-aunty";
const EMAIL = "aunty@example.com";
const PASSWORD = "correct-horse-12";
const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 1,
  member_count: 1,
};

type Seen = { method: string; path: string; auth: string | null };

function json(route: Route, status: number, body: unknown) {
  return route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
}

async function install(page: Page) {
  const seen: Seen[] = [];
  // endOnConnect: the session dies when the SQL connect arrives (e.g. a server restart).
  const server = { live: false, endOnConnect: false };
  await page.route("**/api/**", async (route: Route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname;
    const auth = req.headers()["authorization"] ?? null;
    seen.push({ method: req.method(), path, auth });
    if (server.endOnConnect && path === "/api/v1/studio/sources/sql") server.live = false;
    const signedIn = server.live && auth === `Bearer ${TOKEN}`;

    if (path === "/api/v1/auth/providers") {
      return json(route, 200, { sso: true, providers: [], guest_demo: { enabled: false, missing: [] } });
    }
    if (path === "/api/v1/auth/login") {
      const body = JSON.parse(req.postData() || "{}") as { email?: string; password?: string };
      if (body.email === EMAIL && body.password === PASSWORD) {
        server.live = true;
        return json(route, 200, {
          token: TOKEN,
          token_type: "bearer",
          role: "steward",
          tenant_id: "t1",
          user_id: "u-aunty",
        });
      }
      return json(route, 401, { detail: { code: "auth_required" } });
    }
    if (!signedIn) return json(route, 401, { detail: { code: "auth_required" } });

    if (path === "/api/v1/auth/me") {
      return json(route, 200, {
        user_id: "u-aunty",
        email: EMAIL,
        role: "steward",
        tenant_id: "t1",
        kind: "user",
      });
    }
    if (path === "/api/v1/auth/logout") {
      server.live = false;
      return json(route, 200, { ok: true });
    }
    if (path === "/api/v1/studio/sources/sql") {
      return json(route, 200, {
        source: "sqlserver://db.internal/sales",
        tables: [
          {
            bronze_table: "bronze_sales_orders",
            source: "dbo.orders",
            row_count: 12,
            truncated: false,
            extracted_at: "2026-12-02T00:00:00Z",
          },
        ],
        skipped: [],
        declared_primary_keys: 1,
        declared_foreign_keys: 0,
        links: { verified: true, measured: true, links: [], violations: [] },
      });
    }
    if (path.startsWith("/api/v1/chat/ask")) {
      return json(route, 200, {
        answer_id: "ans_signin",
        text: "I cannot answer that from your data without inventing a number.",
        badge: "ABSTAIN",
        abstained: true,
        assumptions: [],
        values: [],
        rows: [],
        contributing_sources: [],
        as_of: "2026-12-02T00:00:00Z",
      });
    }
    if (path === "/api/health") {
      return json(route, 200, {
        status: "ok",
        ask_mode: "live",
        demo_fallback: false,
        database_configured: false,
        backend: "memory",
        dependencies: { cortex: { ok: true }, openvault: { ok: true } },
      });
    }
    if (path === "/api/v1/spaces") return json(route, 200, { spaces: [FINANCE], persisted: false });
    if (path === "/api/v1/library/tree") {
      return json(route, 200, { space_id: FINANCE.id, space_name: FINANCE.name, nodes: [] });
    }
    return json(route, 200, {});
  });
  return { seen, server };
}

async function signIn(page: Page, password = PASSWORD) {
  await page.getByTestId("sign-in-email").fill(EMAIL);
  await page.getByTestId("sign-in-password").fill(password);
  await page.getByTestId("sign-in-submit").click();
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    if (!sessionStorage.getItem("e2e-seeded")) {
      sessionStorage.setItem("e2e-seeded", "1");
      localStorage.setItem("dms-theme", "graphite");
      sessionStorage.removeItem("dms-session");
    }
  });
});

test("signed out, only the sign-in screen shows and no data is asked for", async ({ page }) => {
  const { seen } = await install(page);
  await page.goto("/studio");
  await expect(page.getByRole("heading", { name: "Sign in to Netie" })).toBeVisible();
  await expect(page.getByTestId("sql-source-form")).toHaveCount(0);
  // Dev StrictMode may ask twice; nothing but "who is this" is asked.
  expect(seen.length).toBeGreaterThan(0);
  expect(seen.every((s) => s.path === "/api/v1/auth/me" || s.path === "/api/v1/auth/providers")).toBe(
    true,
  );
});

test("a wrong password is refused in words", async ({ page }) => {
  await install(page);
  await page.goto("/");
  await signIn(page, "not-the-password");
  await expect(page.getByTestId("sign-in-error")).toHaveText(
    "That email and password do not match. Check them and try again.",
  );
});

test("signed in, the SQL connect carries the person's session, and Sign out ends it", async ({
  page,
}) => {
  const { seen } = await install(page);
  await page.goto("/studio#connector");
  await signIn(page);
  await expect(page.getByTestId("signed-in-as")).toHaveText(EMAIL);

  await page.getByTestId("sql-source-host").fill("db.internal");
  await page.getByTestId("sql-source-database").fill("sales");
  await page.getByTestId("sql-source-user").fill("reader");
  await page.getByTestId("sql-source-password").fill("p");
  await page.getByTestId("sql-source-submit").click();
  await expect(page.getByTestId("sql-source-receipt")).toBeVisible();

  const connect = seen.filter((s) => s.path === "/api/v1/studio/sources/sql");
  expect(connect).toEqual([{ method: "POST", path: "/api/v1/studio/sources/sql", auth: `Bearer ${TOKEN}` }]);
  // Every data call after sign-in carried the same person's session.
  const after = seen.slice(seen.findIndex((s) => s.path === "/api/v1/auth/login") + 1);
  expect(after.length).toBeGreaterThan(1);
  expect(after.every((s) => s.auth === `Bearer ${TOKEN}`)).toBe(true);

  await page.getByTestId("sign-out").click();
  await expect(page.getByRole("heading", { name: "Sign in to Netie" })).toBeVisible();
  expect(seen.some((s) => s.path === "/api/v1/auth/logout" && s.auth === `Bearer ${TOKEN}`)).toBe(true);
  expect(await page.evaluate(() => sessionStorage.getItem("dms-session"))).toBeNull();
  expect(await page.evaluate(() => localStorage.getItem("dms-session"))).toBeNull();
});

test("when the server ends the session, a connect is refused and sign-in comes back", async ({
  page,
}) => {
  const { seen, server } = await install(page);
  await page.goto("/studio#connector");
  await signIn(page);
  await expect(page.getByTestId("signed-in-as")).toHaveText(EMAIL);

  server.endOnConnect = true;
  await page.getByTestId("sql-source-host").fill("db.internal");
  await page.getByTestId("sql-source-database").fill("sales");
  await page.getByTestId("sql-source-user").fill("reader");
  await page.getByTestId("sql-source-submit").click();

  await expect(page.getByTestId("sign-in-notice")).toHaveText(
    "You were signed out. Sign in again to carry on.",
  );
  await expect(page.getByTestId("sql-source-receipt")).toHaveCount(0);
  expect(seen.some((s) => s.path === "/api/v1/studio/sources/sql")).toBe(true);
});

test("chat keeps working for a signed-in person", async ({ page }) => {
  const { seen } = await install(page);
  await page.goto("/");
  await signIn(page);
  const box = page.getByPlaceholder(/Ask about your data/);
  await box.fill("What were sales last month?");
  await box.press("Enter");
  await expect(
    page.getByText("I cannot answer that from your data without inventing a number.").first(),
  ).toBeVisible();
  const asks = seen.filter((s) => s.path.startsWith("/api/v1/chat/ask"));
  expect(asks.length).toBeGreaterThan(0);
  expect(asks.every((s) => s.auth === `Bearer ${TOKEN}`)).toBe(true);
});
