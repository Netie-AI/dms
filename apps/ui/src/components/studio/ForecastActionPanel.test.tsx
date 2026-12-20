import { createElement, isValidElement, type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  DECK_RUNS_PATH,
  ForecastActionPanelView,
  fetchWorkflowsEnabled,
  hasExecutedRows,
  postBoardDeck,
  type ActionCard,
  type WorkflowsStatus,
} from "./ForecastActionPanel";

type AnyProps = Record<string, unknown> & { children?: ReactNode };

function find(node: ReactNode, testId: string): ReactElement<AnyProps> | null {
  if (Array.isArray(node)) {
    for (const child of node) {
      const hit = find(child, testId);
      if (hit) return hit;
    }
    return null;
  }
  if (!isValidElement(node)) return null;
  const el = node as ReactElement<AnyProps>;
  if (typeof el.type === "function") {
    return find((el.type as (props: AnyProps) => ReactNode)(el.props), testId);
  }
  if (el.props["data-testid"] === testId) return el;
  return find(el.props.children, testId);
}

const FLAGS: WorkflowsStatus = {
  enabled: true,
  ml_studio: true,
  create_docs: true,
  llm_direct: true,
};

const CARD: ActionCard = {
  id: "c1",
  title: "Investigate the larger series",
  priority: "high",
  summary: "North is 1200 against South at 800.",
  rationale_numbers: ["1200", "800"],
  estimated_impact: "A 400 gap between the two groups.",
  assumptions: ["The grouping stays the same."],
  suggested_next_step: "deck",
};

function view(overrides: Partial<Parameters<typeof ForecastActionPanelView>[0]> = {}) {
  return ForecastActionPanelView({
    question: "What next?",
    onQuestion: () => undefined,
    flags: FLAGS,
    forecast: {
      question: "totals by group",
      text: "North was 1200.",
      sql: "SELECT region, SUM(amount) AS amount FROM t GROUP BY region",
      columns: ["region", "amount"],
      rows: [{ region: "North", amount: 1200 }],
      as_of: "2026-12-18",
      summary: "North 1200, South 800.",
    },
    recommend: { status: "ok", cards: [CARD] },
    deck: null,
    busy: "idle",
    error: null,
    verified: true,
    forecastStages: [
      { id: "plan", label: "Plan", status: "done" },
      { id: "fit", label: "Fit", status: "done" },
      { id: "insight", label: "Insight", status: "done" },
    ],
    onRunForecast: () => undefined,
    onUseLatest: () => undefined,
    onBuildDeck: () => undefined,
    enabled: true,
    ...overrides,
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ForecastActionPanel", () => {
  it("renders nothing when disabled", () => {
    const html = renderToStaticMarkup(createElement(() => view({ enabled: false })));
    expect(html).toBe("");
  });

  it("renders animated forecast stages and action cards when enabled", () => {
    const tree = view();
    const html = renderToStaticMarkup(createElement(() => tree));
    expect(html).toContain('data-testid="forecast-action-panel"');
    expect(html).toContain('data-testid="fap-action-card"');
    expect(html).toContain("Investigate the larger series");
    expect(html).toContain("high");
    expect(html).toContain("1200");
    expect(html).toContain("Verified evidence");
    expect(html).toContain('class="fap-card"');
    expect(html).toContain('data-testid="fap-forecast-stages"');
    expect(html).toContain("What should I do?");
  });

  it("one-click deck button dispatches to /api/v1/studio/create/docs/runs", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          run_id: "deck1",
          stages: [
            { id: "outline", label: "Outline", status: "done" },
            { id: "verify", label: "Data Verify", status: "done" },
            { id: "render", label: "Slide Render", status: "done" },
          ],
          artifacts: [{ kind: "pptx", label: "PPTX", href: "/api/v1/studio/workflows/decks/deck1/pptx" }],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    const onBuildDeck = vi.fn(() => {
      void postBoardDeck({ answers: [{ question: "totals by group", text: "North was 1200." }] });
    });
    const tree = view({ onBuildDeck });
    const button = find(tree, "fap-build-deck");
    expect(button).not.toBeNull();
    (button?.props.onClick as () => void)();
    expect(onBuildDeck).toHaveBeenCalledOnce();
    expect(fetchMock).toHaveBeenCalledWith(
      DECK_RUNS_PATH,
      expect.objectContaining({ method: "POST" }),
    );
    expect(DECK_RUNS_PATH).toBe("/api/v1/studio/create/docs/runs");
    await postBoardDeck({ answers: [{ question: "totals by group" }] });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("status 404 hides the feature", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("missing", { status: 404 })),
    );
    const flags = await fetchWorkflowsEnabled();
    expect(flags.enabled).toBe(false);
  });

  it("verified badge needs executed rows, not SQL alone", () => {
    const sqlOnly = {
      question: "totals",
      text: "",
      sql: "SELECT 1",
      columns: [],
      rows: [] as Record<string, unknown>[],
      as_of: "",
    };
    expect(hasExecutedRows(sqlOnly)).toBe(false);
    const html = renderToStaticMarkup(
      createElement(() => view({ verified: false, forecast: sqlOnly, recommend: { status: "ok", cards: [] } })),
    );
    expect(html).not.toContain("Verified evidence");
    expect(hasExecutedRows({ ...sqlOnly, rows: [{ n: 12 }] })).toBe(true);
  });
});
