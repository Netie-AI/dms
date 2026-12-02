import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { AppProvider } from "@/context/AppContext";
import { parseExplain, readExplainAskback } from "@/lib/explain";
import { EXPLAIN_V1_ANSWER_JSON, EXPLAIN_V1_JSON } from "@/lib/explainFixture";
import type { AnswerEnvelope } from "@/lib/types";
import { AskStages, explainStageDetail, stageLabel } from "./AskStages";
import { ChatTurn } from "./ChatTurn";
import { HowIGotHere } from "./HowIGotHere";
import { SellAnswerCard } from "./SellAnswerCard";

function envelope(over: Partial<AnswerEnvelope> = {}): AnswerEnvelope {
  return {
    answer_id: "ans_explain",
    text: "I cannot certify that join yet.",
    values: [],
    badge: "ABSTAIN",
    abstained: true,
    assumptions: [],
    as_of: "2026-12-02T00:00:00Z",
    contributing_sources: [],
    ...over,
  };
}

describe("explain v1 fixture", () => {
  it("parses the spec JSON and ignores a missing block", () => {
    expect(parseExplain(EXPLAIN_V1_JSON)).toEqual(EXPLAIN_V1_JSON);
    expect(parseExplain(EXPLAIN_V1_ANSWER_JSON)?.understood).toBe(EXPLAIN_V1_ANSWER_JSON.understood);
    expect(parseExplain(undefined)).toBeNull();
    expect(parseExplain(null)).toBeNull();
    expect(parseExplain({ version: 1 })).toBeNull();
    expect(parseExplain({ version: 2, understood: "x" })).toBeNull();
  });
});

describe("HowIGotHere", () => {
  it("renders understood, chips, tables, attempt, stop, missing, and hidden text", () => {
    const explain = parseExplain(EXPLAIN_V1_JSON);
    expect(explain).not.toBeNull();
    const html = renderToStaticMarkup(createElement(HowIGotHere, { explain: explain! }));
    expect(html).toContain('data-testid="how-i-got-here"');
    expect(html).toContain('role="region"');
    expect(html).toContain("How I got here");
    expect(html).toContain("Total stock value per product category, current snapshot.");
    expect(html).toContain("Stock value");
    expect(html).toContain("Inventory");
    expect(html).toContain("inventory, products");
    expect(html).toContain("Attempt 1");
    expect(html).toContain("join verifier");
    expect(html).toContain("The query joins inventory to products inside a WITH block");
    expect(html).toContain("Why I stopped:");
    expect(html).toContain("A confirmed link between inventory.product_id and products.id");
    expect(html).toContain("1 ungranted table name hidden");
    expect(html).toContain("WITH ... SELECT ...");
    expect(html).not.toContain("<details open");
    expect(html).toContain("min-h-[44px]");
    expect(html).toContain("focus-visible:outline");
  });

  it("shows the panel for an answer as well as an abstain", () => {
    const answer = parseExplain(EXPLAIN_V1_ANSWER_JSON);
    expect(answer).not.toBeNull();
    const html = renderToStaticMarkup(createElement(HowIGotHere, { explain: answer! }));
    expect(html).toContain("How I got here");
    expect(html).toContain("4 rows");
    expect(html).toContain("SELECT category, SUM(stock_value)");
    expect(html).not.toContain("Why I stopped:");
  });

  it("renders nothing new when the envelope has no explain", () => {
    const idle = renderToStaticMarkup(
      createElement(
        MemoryRouter,
        null,
        createElement(AppProvider, null, createElement(ChatTurn, { spaceId: "sp" })),
      ),
    );
    expect(idle).toContain('data-testid="studio-chat-turn"');
    expect(idle).not.toContain("how-i-got-here");
    expect(idle).not.toContain("How I got here");
    const plain = renderToStaticMarkup(createElement(SellAnswerCard, { envelope: envelope() }));
    const nulled = renderToStaticMarkup(
      createElement(SellAnswerCard, { envelope: envelope({ explain: null }) }),
    );
    expect(nulled).toBe(plain);
    expect(plain).not.toContain("how-i-got-here");
  });
});

describe("explain.next ask-back", () => {
  it("feeds the existing card from explain.next.options, not the generic labels", () => {
    const env = envelope({
      clarify: {
        clarify_id: "c1",
        question: "Which reading?",
        readings: [
          { reading_id: "a", label: "Reading A" },
          { reading_id: "b", label: "Reading B" },
        ],
      },
      explain: EXPLAIN_V1_JSON,
    });
    const block = readExplainAskback(env);
    expect(block?.clarify_id).toBe("c1");
    expect(block?.readings.map((row) => row.reading_id)).toEqual(["a", "b"]);
    expect(block?.readings[0]?.label).toContain("inventory.product_id = products.id");
    expect(block?.readings[0]?.label).not.toBe("Reading A");
    expect(readExplainAskback(envelope())).toBeNull();
    expect(readExplainAskback(envelope({ explain: EXPLAIN_V1_ANSWER_JSON }))).toBeNull();
  });
});

describe("AskStages explain.stages detail", () => {
  it("shows live explain text with animated progress and never a silent wait", () => {
    expect(
      stageLabel({
        stage: "check",
        t_ms: 800,
        status: "failed",
        detail: "join check could not verify inventory to products",
      }),
    ).toBe("Checking result: join check could not verify inventory to products");
    expect(explainStageDetail("DROP TABLE t")).toBeNull();
    expect(explainStageDetail("WITH x AS (SELECT 1)")).toBeNull();
    expect(stageLabel({ stage: "write", t_ms: 1, status: "started", detail: "DROP TABLE t" })).toBe(
      "Writing SQL",
    );
    const html = renderToStaticMarkup(
      createElement(AskStages, {
        stages: [
          { stage: "understand", t_ms: 120, status: "done" },
          {
            stage: "check",
            t_ms: 800,
            status: "started",
            detail: "join check could not verify inventory to products",
          },
        ],
        inFlight: true,
        onCancel: () => undefined,
      }),
    );
    expect(html).toContain("Understanding your question");
    expect(html).toContain("Checking result: join check could not verify inventory to products");
    expect(html).toContain('data-testid="ask-breath"');
    expect(html).toContain('data-testid="ask-stage-progress"');
    expect(html).toContain("choice-progress");
    expect(html).toContain('aria-live="polite"');
    expect(html).toContain("min-h-[44px]");
  });
});
