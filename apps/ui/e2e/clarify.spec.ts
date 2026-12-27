import { expect, test, type Page, type Route } from "@playwright/test";

const FINANCE = {
  id: "cccccccc-cccc-cccc-cccc-cccccccccccc",
  name: "Finance",
  source_count: 3,
  member_count: 1,
};

const OPS = {
  id: "dddddddd-dddd-dddd-dddd-dddddddddddd",
  name: "Warehouse Ops",
  source_count: 2,
  member_count: 1,
};

type AskHandler = (body: Record<string, unknown>) => unknown;

function envelope(over: Record<string, unknown>) {
  return {
    answer_id: "ans_e2e",
    text: "no number",
    badge: "ABSTAIN",
    abstained: true,
    assumptions: [],
    values: [],
    rows: [],
    contributing_sources: [],
    as_of: "2026-11-27T00:00:00Z",
    ...over,
  };
}

const CLARIFY = envelope({
  answer_id: "ans_clarify",
  text: "Which reading?",
  clarify: {
    clarify_id: "c1",
    question: "Which reading?",
    readings: [
      { reading_id: "r_month", label: "Revenue by month" },
      { reading_id: "r_country", label: "Revenue by country" },
    ],
  },
});

const SERVED = envelope({
  answer_id: "ans_done",
  text: "Reading served",
  badge: "L2_VALIDATED",
  abstained: false,
});

async function install(
  page: Page,
  asks: AskHandler[],
  accessStatus = 200,
  spaces: { id: string; name: string; source_count: number; member_count: number }[] = [
    FINANCE,
    OPS,
  ],
): Promise<Record<string, unknown>[]> {
  const seen: Record<string, unknown>[] = [];
  let n = 0;
  await page.route("**/api/**", async (route: Route) => {
    const url = route.request().url();
    const method = route.request().method();
    const isAsk = url.includes("/v1/chat/ask") && !url.includes("/confirm");
    const isPick = url.includes("/v1/chat/clarify/pick");
    if (method === "POST" && (isAsk || isPick)) {
      const body = JSON.parse(route.request().postData() || "{}") as Record<string, unknown>;
      // _route records which endpoint the UI called: a pick sent to /ask is dropped by the server.
      seen.push({ ...body, _route: isPick ? "pick" : "ask" });
      const handler = asks[Math.min(n, asks.length - 1)];
      n += 1;
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(handler(body)),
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
    if (url.includes("access-requests")) {
      await route.fulfill({
        status: accessStatus,
        contentType: "application/json",
        body: accessStatus === 200 ? "{}" : "secret-row",
      });
      return;
    }
    if (url.includes("/v1/spaces")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ spaces, persisted: false }),
      });
      return;
    }
    if (url.includes("/v1/library/tree")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          space_id: FINANCE.id,
          space_name: FINANCE.name,
          nodes: [],
        }),
      });
      return;
    }
    if (url.includes("/v1/studio/chat/plan")) {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          plan: { provided: true, text: "plan", query_plan: { metric: "spend" } },
          ontology: {
            tables: { provided: true, text: null, items: ["orders"] },
            joins: { provided: true, text: null, items: [] },
            metrics: { provided: true, text: null, items: ["spend"] },
          },
          clarify: { provided: false, text: null, blocks: false },
        }),
      });
      return;
    }
    if (url.includes("/v1/studio/chat/confirm")) {
      const body = JSON.parse(route.request().postData() || "{}") as { question?: string };
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ execute: true, question: body.question || "" }),
      });
      return;
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  return seen;
}

test.describe("R1-UI-CLARIFY-01", () => {
  test("vague question shows chips and the pick runs that reading", async ({ page }) => {
    const seen = await install(page, [() => CLARIFY, () => SERVED]);
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("clarify-card")).toBeVisible();
    const month = page.getByRole("button", { name: "Revenue by month" });
    await expect(month).toBeVisible();
    await month.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByText("Reading served").first()).toBeVisible();
    await expect(page.getByTestId("clarify-card")).toHaveCount(0);
    expect(seen[0]).toMatchObject({ _route: "ask" });
    expect(seen[0]).not.toHaveProperty("clarify_id");
    expect(seen[0]).not.toHaveProperty("reading_id");
    // The pick goes to /clarify/pick. The server holds the question and the SQL.
    // session_id and space_id name the owner; they are the same ones the ask sent.
    expect(seen[1]).toEqual({
      _route: "pick",
      clarify_id: "c1",
      reading_id: "r_month",
      session_id: seen[0].session_id,
      space_id: FINANCE.id,
    });
    expect(seen[1]).not.toHaveProperty("question");
    expect(seen[1]).not.toHaveProperty("sql");
  });

  test("ungranted table switches Space and re-asks", async ({ page }) => {
    const seen = await install(page, [
      () =>
        envelope({
          answer_id: "ans_access",
          text: "That table is not in this Space.",
          access_needed: {
            table: "orders",
            granted_in_spaces: [{ id: OPS.id, name: OPS.name }],
            can_request: true,
          },
        }),
      () => SERVED,
    ]);
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("access-card")).toBeVisible();
    await expect(page.getByTestId("access-card").getByText("Warehouse Ops")).toBeVisible();
    await expect(page.getByRole("button", { name: "Ask the steward for access" })).toBeVisible();
    await page.getByRole("button", { name: "Switch to that Space" }).click();
    await expect(page.locator("#space-switcher")).toHaveValue(OPS.id);
    await expect(page.getByText("Reading served").first()).toBeVisible();
    expect(seen[1]).toMatchObject({ question: "How are sales", space_id: OPS.id });
    expect(seen[1]).not.toHaveProperty("clarify_id");
  });

  test("does not offer Switch to a Space the server did not return", async ({ page }) => {
    await install(
      page,
      [
        () =>
          envelope({
            answer_id: "ans_access",
            text: "That table is not in this Space.",
            access_needed: {
              table: "orders",
              granted_in_spaces: [
                { id: OPS.id, name: OPS.name },
                { id: "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee", name: "Restricted" },
              ],
              can_request: false,
            },
          }),
      ],
      200,
      [FINANCE],
    );
    await page.goto("/");
    await expect(page.locator("#space-switcher option", { hasText: "Warehouse Ops" })).toHaveCount(0);
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("access-card")).toBeVisible();
    await expect(page.getByTestId(`access-switch-${OPS.id}`)).toHaveCount(0);
    await expect(page.getByTestId("access-switch-eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Switch to that Space" })).toHaveCount(0);
    await expect(page.locator("#space-switcher")).not.toHaveValue(OPS.id);
  });

  test("Ask the steward is hidden until the route exists", async ({ page }) => {
    await install(
      page,
      [
        () =>
          envelope({
            text: "That table is not in this Space.",
            access_needed: {
              table: "orders",
              granted_in_spaces: [{ id: OPS.id, name: OPS.name }],
              can_request: false,
            },
          }),
      ],
    );
    await page.goto("/");
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("access-card")).toBeVisible();
    await expect(page.getByRole("button", { name: "Switch to that Space" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Ask the steward for access" })).toHaveCount(0);

    await install(
      page,
      [
        () =>
          envelope({
            text: "That table is not in this Space.",
            access_needed: {
              table: "orders",
              granted_in_spaces: [{ id: OPS.id, name: OPS.name }],
              can_request: true,
            },
          }),
      ],
      404,
    );
    await page.goto("/");
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const request = page.getByRole("button", { name: "Ask the steward for access" });
    await expect(request).toBeVisible();
    await request.click();
    await expect(request).toHaveCount(0);
    await expect(page.getByText("secret-row")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Switch to that Space" })).toBeVisible();
  });

  test("Studio confirm shows the same chips and the pick runs", async ({ page }) => {
    const seen = await install(page, [() => CLARIFY, () => SERVED]);
    await page.goto("/studio");
    await expect(page.getByTestId("studio-chat-turn")).toBeVisible();
    await page.getByTestId("studio-chat-question").fill("How are sales");
    await page.getByTestId("studio-chat-plan").click();
    await expect(page.getByTestId("studio-chat-confirm")).toBeEnabled();
    await page.getByTestId("studio-chat-confirm").click();
    await expect(page.getByTestId("clarify-card")).toBeVisible();
    await page.getByRole("button", { name: "Revenue by country" }).click();
    await expect(page.getByTestId("studio-chat-result").getByText("Reading served")).toBeVisible();
    expect(seen[1]).toEqual({
      _route: "pick",
      clarify_id: "c1",
      reading_id: "r_country",
      session_id: seen[0].session_id,
      space_id: FINANCE.id,
    });
    expect(seen[1]).not.toHaveProperty("question");
    expect(seen[1]).not.toHaveProperty("sql");
  });
});

const YES = "Yes — exclude returned lots";
const NO = "No — show top 5 without excluding";
const EXCLUDE = envelope({
  answer_id: "ans_exclude",
  text: "Some lots were returned. Leave them out of the ranking?",
  suggestions: [YES, NO],
});

test.describe("NO-DEAD-END-01 Part B", () => {
  test("a leave-out card waits a minute and asks nothing by itself", async ({ page }) => {
    test.setTimeout(90_000);
    await page.clock.install();
    const seen = await install(page, [() => EXCLUDE, () => SERVED]);
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByPlaceholder(/Ask about your data/i).fill("Top lots by value");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const yes = page.getByRole("button", { name: YES, exact: true });
    const no = page.getByRole("button", { name: NO, exact: true });
    await expect(yes).toBeVisible();
    await expect(no).toBeVisible();
    await page.clock.runFor(60_000);
    expect(seen).toHaveLength(1);
    await expect(page.getByText(/cancels automatically/i)).toHaveCount(0);
    await expect(page.getByText(/\((auto|\d+s)\)/)).toHaveCount(0);
    await expect(yes).toHaveText(YES);
    // The same weight: neither button is drawn as the default.
    expect(await yes.getAttribute("class")).toBe(await no.getAttribute("class"));
    await yes.focus();
    await page.keyboard.press("Enter");
    await expect(page.getByText("Reading served").first()).toBeVisible();
    expect(seen).toHaveLength(2);
    expect(seen[1]).toMatchObject({ _route: "ask", question: YES });
  });
});

// Part C: invented tables. Each gets a plain starter, "What is in <label>, and what stands out?".
const MAP = {
  tables: ["press_lots", "press_machines", "press_shifts", "press_orders"].map((name, i) => ({
    name,
    label: name,
    rows: 400 - i * 100,
    columns: [{ name: "code", type: "VARCHAR", key: true }],
    definitions: false,
  })),
  links: [],
  terms: [],
  spellings: [],
};
const ASK_LOTS = "What is in lots, and what stands out?";
const REFUSED = envelope({
  answer_id: "ans_refused",
  text:
    "I could not find an answer I can stand behind, so I did not give a figure. " +
    "Try asking again in other words, naming what to measure and any filter you want.",
});

async function nextAfterRefusal(page: Page, on: boolean, map: "ok" | "fails" = "ok") {
  await page.route("**/api/v1/features", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ next_after_refusal: on }),
    }),
  );
  await page.route("**/api/v1/context/map**", (route) =>
    map === "ok"
      ? route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(MAP) })
      : route.fulfill({ status: 404, contentType: "application/json", body: '{"detail":"Not Found"}' }),
  );
}

async function askRefused(page: Page, question: string) {
  await page.goto("/");
  await page.getByPlaceholder(/Ask about your data/i).fill(question);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  await expect(page.getByText("I could not find an answer", { exact: false }).first()).toBeVisible();
}

test.describe("NO-DEAD-END-01 Part C", () => {
  test.describe.configure({ timeout: 60_000 });
  test("a refusal offers up to three questions this Space can answer, not the one refused", async ({ page }) => {
    const seen = await install(page, [() => REFUSED, () => SERVED]);
    await nextAfterRefusal(page, true);
    await askRefused(page, ASK_LOTS);
    const line = page.getByTestId("ask-instead");
    await expect(line).toBeVisible();
    await expect(line.getByText("You can ask:", { exact: true })).toBeVisible();
    const offered = line.getByRole("button");
    await expect(offered).toHaveCount(3);
    await expect(offered).toHaveText([
      "What is in machines, and what stands out?",
      "What is in shifts, and what stands out?",
      "What is in orders, and what stands out?",
    ]);
    await expect(page.getByTestId("next-steps")).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Create slides|Word report/ })).toHaveCount(0);
    await expect(page.getByRole("link", { name: /Crew/ })).toHaveCount(0);
    await offered.first().focus();
    await page.keyboard.press("Enter");
    await expect(page.getByText("Reading served").first()).toBeVisible();
    expect(seen[1]).toMatchObject({ _route: "ask", question: "What is in machines, and what stands out?" });
  });

  for (const [why, text] of [
    ["a missing right", "That data is not shared with this Space, so I did not give a figure. Ask the steward who manages this Space to grant it in Studio, then ask again."],
    ["a busy AI service", "The AI service is busy, retry in 5 s. No figure was returned."],
    ["an administrator's setup", "The model for this Space could not be loaded, so I did not give a figure. Ask your administrator to check the setup for this Space, then ask again."],
  ]) {
    test(`a refusal for ${why} keeps its own next step alone`, async ({ page }) => {
      await install(page, [() => envelope({ text })]);
      await nextAfterRefusal(page, true);
      await page.goto("/");
      await expect(page.getByText("Connected")).toBeVisible();
      await page.getByPlaceholder(/Ask about your data/i).fill("Scrap by shift");
      await page.getByRole("button", { name: "Ask", exact: true }).click();
      await expect(page.getByText(text).first()).toBeVisible();
      await expect(page.getByTestId("ask-instead")).toHaveCount(0);
    });
  }

  test("no table list, or the flag off: no line and no empty box", async ({ page }) => {
    await install(page, [() => REFUSED]);
    await nextAfterRefusal(page, true, "fails");
    await askRefused(page, "Scrap by shift");
    await expect(page.getByTestId("ask-instead")).toHaveCount(0);
    await expect(page.getByText("You can ask:")).toHaveCount(0);

    await install(page, [() => REFUSED]);
    await nextAfterRefusal(page, false);
    await askRefused(page, "Scrap by shift");
    await expect(page.getByTestId("ask-instead")).toHaveCount(0);
  });

  test("a choice card keeps the card and adds no line", async ({ page }) => {
    await install(page, [() => CLARIFY]);
    await nextAfterRefusal(page, true);
    await page.goto("/");
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("clarify-card")).toBeVisible();
    await expect(page.getByTestId("ask-instead")).toHaveCount(0);
  });

  for (const width of [390, 1440]) {
    test(`the line fits at ${width} px and a tap target is big enough`, async ({ page }) => {
      // The answer glides in: measure it at rest.
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.setViewportSize({ width, height: 900 });
      await install(page, [() => REFUSED]);
      await nextAfterRefusal(page, true);
      await askRefused(page, "Scrap by shift");
      const first = page.getByTestId("ask-instead").getByRole("button").first();
      await expect(first).toBeVisible();
      const box = await first.boundingBox();
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(width < 1024 ? 43.5 : 37.5);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(1);
    });
  }
});

// NO-DEAD-END-01 repair: invented choices, as the plain path writes them.
const LIMIT_LINE = "The AI chose this limit: 5%. Your data sets none.";
const ASKS = envelope({
  answer_id: "ans_asks",
  text: "Too much by which measure?",
  abstain_reason: "two_readings",
  assumptions: ["two_readings"],
  clarify: {
    clarify_id: "c_scrap",
    question: "Too much by which measure?",
    readings: [
      { reading_id: "r1", label: "Any scrap at all on PRS-03" },
      { reading_id: "r2", label: "More than 5% of the pieces scrapped", uses: LIMIT_LINE },
    ],
  },
});
const PICK_FAILED = envelope({
  answer_id: "ans_pick_failed",
  text: "This choice did not work out: More than 5% of the pieces scrapped.",
  abstain_reason: "two_readings",
  assumptions: ["two_readings", "pick_refused"],
  clarify: {
    clarify_id: "c_again",
    question: "This choice did not work out: More than 5% of the pieces scrapped.",
    readings: [{ reading_id: "r1", label: "Any scrap at all on PRS-03" }],
  },
});

test.describe("NO-DEAD-END-01 repair: the card and the line", () => {
  test.describe.configure({ timeout: 60_000 });
  for (const width of [390, 1440]) {
    test(`a card that asks reads 'Which do you mean?' and names the chosen limit at ${width} px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await install(page, [() => ASKS]);
      await page.goto("/");
      await page.getByPlaceholder(/Ask about your data/i).fill("Is the press line scrapping too much?");
      await page.getByRole("button", { name: "Ask", exact: true }).click();
      const card = page.getByTestId("clarify-card");
      await expect(card).toBeVisible();
      await expect(card.getByRole("heading", { name: "Which do you mean?" })).toBeVisible();
      await expect(page.getByText("one question first").first()).toBeVisible();
      await expect(page.getByText("no answer — on purpose")).toHaveCount(0);
      await expect(page.getByTestId("clarify-uses-r2")).toHaveText(LIMIT_LINE);
      await expect(page.getByTestId("clarify-uses-r1")).toHaveCount(0);
      await expect(page.getByText("Pick a table in Library")).toHaveCount(0);
      await expect(page.getByText("Ask about this table")).toHaveCount(0);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(1);
    });
  }

  test("no line of questions under Access denied", async ({ page }) => {
    await install(page, [
      () =>
        envelope({
          text: "Access denied: you do not have permission to query the press source.",
          abstain_reason: "source_permission_denied",
          assumptions: ["source_permission_denied:src_press"],
        }),
    ]);
    await nextAfterRefusal(page, true);
    await page.goto("/");
    await page.getByPlaceholder(/Ask about your data/i).fill("Scrap by shift");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByText("Access denied", { exact: false }).first()).toBeVisible();
    await expect(page.getByTestId("ask-instead")).toHaveCount(0);
  });

  test("a question already refused in this chat is never offered", async ({ page }) => {
    await install(page, [() => REFUSED]);
    await nextAfterRefusal(page, true);
    await askRefused(page, "What is in machines, and what stands out?");
    await page.getByPlaceholder(/Ask about your data/i).fill(ASK_LOTS);
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const line = page.getByTestId("ask-instead");
    await expect(line.getByRole("button")).toHaveText([
      "What is in shifts, and what stands out?",
      "What is in orders, and what stands out?",
    ]);
  });

  test("a pick that did not work out says so, shows the other choice and a line", async ({ page }) => {
    const seen = await install(page, [() => ASKS, () => PICK_FAILED]);
    await nextAfterRefusal(page, true);
    await page.goto("/");
    await page.getByPlaceholder(/Ask about your data/i).fill("Is the press line scrapping too much?");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await page.getByRole("button", { name: /More than 5% of the pieces/ }).click();
    await expect(page.getByText("This choice did not work out", { exact: false }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Any scrap at all on PRS-03" })).toBeVisible();
    await expect(page.getByTestId("ask-instead")).toBeVisible();
    expect(seen[1]).toMatchObject({ _route: "pick", reading_id: "r2" });
  });

  test("at 390 px every question stands one below the other, nothing cut off", async ({ page }) => {
    // The answer glides in: measure it at rest.
    await page.emulateMedia({ reducedMotion: "reduce" });
    await page.setViewportSize({ width: 390, height: 900 });
    await install(page, [() => REFUSED]);
    await nextAfterRefusal(page, true);
    await askRefused(page, "Scrap by shift");
    const offered = page.getByTestId("ask-instead").getByRole("button");
    await expect(offered).toHaveCount(3);
    // Read in one go: the page may still be scrolling to the answer.
    const boxes = await offered.evaluateAll((buttons) =>
      buttons.map((el) => {
        const { x, y, width, height } = el.getBoundingClientRect();
        return { x, y, width, height, clipped: el.scrollWidth > el.clientWidth + 1 };
      }),
    );
    for (const box of boxes) {
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(390);
      // The whole question is drawn: its text is not clipped inside the button.
      expect(box.clipped).toBe(false);
    }
    for (let i = 1; i < boxes.length; i += 1) {
      expect(boxes[i].y).toBeGreaterThanOrEqual(boxes[i - 1].y + boxes[i - 1].height - 1);
      expect(Math.abs(boxes[i].x - boxes[0].x)).toBeLessThanOrEqual(1);
    }
  });
});

test.describe("R1-UI-CLARIFY-01 phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("chips stay on screen and the tap target is at least 44px", async ({ page }) => {
    await install(page, [() => CLARIFY]);
    await page.goto("/");
    await page.getByPlaceholder(/Ask about your data/i).fill("How are sales");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    const month = page.getByRole("button", { name: "Revenue by month" });
    await expect(month).toBeVisible();
    const box = await month.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(390);
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(1);
  });
});

const GRANT_CARD = envelope({
  answer_id: "ans_grant_askback",
  text: "Sales by month needs sales.amount from erp, which this Space can't see yet.",
  access_needed: {
    table: "sales",
    granted_in_spaces: [],
    can_request: false,
    kind: "grant",
    column: "amount",
    source: "erp",
    measure: "Sales by month",
    formula: "SUM(sales.amount)",
    sql_preview: "SELECT SUM(sales.amount) AS value FROM sales",
    candidates: [
      {
        id: "sales.amount",
        kind: "column",
        name: "amount",
        table: "sales",
        column: "amount",
        source: "erp",
        granted: false,
        can_grant: true,
      },
      {
        id: "ledger.net_total",
        kind: "column",
        name: "net_total",
        table: "ledger",
        column: "net_total",
        source: "this Space",
        granted: true,
        can_grant: false,
      },
    ],
    token: "gakexampletoken",
  },
});

test.describe("UX-GRANT-DATA-01", () => {
  test("one access card lists candidates and a steward allow re-asks", async ({ page }) => {
    await install(page, [() => GRANT_CARD]);
    const sent: Record<string, unknown>[] = [];
    await page.route("**/api/v1/chat/grant-askback", async (route: Route) => {
      sent.push(JSON.parse(route.request().postData() || "{}") as Record<string, unknown>);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(SERVED),
      });
    });
    await page.goto("/");
    await expect(page.getByText("Connected")).toBeVisible();
    await page.getByPlaceholder(/Ask about your data/i).fill("Sales by month last year");
    await page.getByRole("button", { name: "Ask", exact: true }).click();
    await expect(page.getByTestId("access-card")).toHaveCount(1);
    await expect(page.getByTestId("access-table")).toHaveText(
      "sales.amount from erp is not shared with this Space.",
    );
    await expect(page.getByTestId("access-candidate-sales.amount")).toBeVisible();
    await expect(page.getByTestId("access-pick-ledger.net_total")).toBeVisible();
    await expect(page.getByTestId("access-formula")).toContainText("SUM(sales.amount)");
    await expect(page.getByRole("button", { name: "Ask the steward for access" })).toHaveCount(0);
    await page.getByTestId("access-allow-sales.amount").click();
    await expect(page.getByText("Reading served").first()).toBeVisible();
    expect(sent).toEqual([
      { token: "gakexampletoken", action: "grant", allow: true, candidate: "sales.amount" },
    ]);
  });
});
