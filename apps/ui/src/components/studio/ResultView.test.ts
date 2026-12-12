import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { ResultView, type StudioAskEnvelope } from "./ResultView";
import type { AskStageEvent } from "./AskStages";
import { STAMP_SLOTS } from "./stamps";

const here = dirname(fileURLToPath(import.meta.url));

function html(envelope: StudioAskEnvelope | null): string {
  return renderToStaticMarkup(createElement(ResultView, { envelope }));
}

function stamp(markup: string, id: string): string {
  const m = markup.match(new RegExp(`data-stamp="${id}"[^>]*>([^<]*)<`));
  return m?.[1] ?? "";
}

function answered(over: Partial<StudioAskEnvelope> = {}): StudioAskEnvelope {
  return {
    badge: "L2_VALIDATED",
    abstained: false,
    text: "Spend is higher in MY.\n\nInsights:\n- Check the KL lane",
    sql_used: "SELECT country, spend FROM sales",
    assumptions: ["live Cortex ask"],
    rows: [
      { country: "MY", spend: 10 },
      { country: "SG", spend: 4 },
    ],
    ...over,
  };
}

describe("Studio result view", () => {
  it("answered category and numeric renders a bar chart, SQL, rows, and insight", () => {
    const rows = Array.from({ length: 12 }, (_, i) => ({
      country: `C${i}`,
      spend: i + 1,
    }));
    const markup = html(
      answered({
        rows,
        served_provider: "groq",
        served_model: "openai/gpt-oss-120b",
      }),
    );
    expect(markup).toContain('data-testid="studio-sql"');
    expect(markup).toContain("SELECT country, spend FROM sales");
    expect(markup).toContain('data-testid="studio-sql-copy"');
    expect(markup).toContain(">Copy<");
    expect(markup).toContain("font-mono");
    expect(markup).not.toContain("<textarea");
    expect(markup).not.toContain("studio-adjust-open");
    expect(markup).not.toContain("Adjust SQL");
    expect(markup).not.toContain('data-testid="feedback-bar"');
    expect(markup).not.toContain("Fix it");
    expect(markup).not.toContain("Request review");
    expect(markup).not.toContain("Report a problem");
    expect(markup).toContain('data-testid="studio-insight"');
    expect(markup).toContain("Spend is higher in MY.");
    expect(markup).toContain("Check the KL lane");
    expect(markup).toContain('data-testid="studio-chart"');
    expect(markup).toContain('data-chart-kind="bar"');
    expect(markup).toContain("<svg");
    expect(markup).not.toContain('data-testid="studio-chart-adjust"');
    expect(markup).not.toContain("data-chart-shape");
    expect(markup).toContain('data-testid="studio-rows"');
    expect(markup).toContain("Showing 1-10 of 12 rows");
    expect(markup).toContain(">Next<");
    expect(markup).not.toContain("<select");
    expect(stamp(markup, "served_provider")).toBe("groq");
    expect(stamp(markup, "served_model")).toBe("openai/gpt-oss-120b");
    expect(markup).not.toContain('data-stamp="cortex-pin"');
    expect(markup).not.toContain('data-stamp="contract-version"');
    expect(markup).not.toContain('data-stamp="timings"');
    expect(markup).not.toContain("not stamped");
  });

  it("answered date and numeric renders a line chart", () => {
    const markup = html(
      answered({
        text: "Quantity by day.",
        sql_used: "SELECT day, qty FROM movements",
        rows: [
          { day: "2026-01-01", qty: 1 },
          { day: "2026-01-02", qty: 3 },
        ],
      }),
    );
    expect(markup).toContain('data-chart-kind="line"');
    expect(markup).toContain("<svg");
    expect(markup).not.toContain('data-testid="studio-no-chart"');
  });

  it("answered rows with no chartable shape say so", () => {
    const markup = html(
      answered({
        text: "Two measures, no category.",
        sql_used: "SELECT a, b FROM dual",
        rows: [{ a: 1, b: 2 }],
      }),
    );
    expect(markup).toContain('data-testid="studio-no-chart"');
    expect(markup).toContain("no chartable shape");
    expect(markup).not.toContain('data-testid="studio-chart"');
    expect(markup).toContain('data-testid="studio-rows"');
    expect(markup).toContain('data-testid="studio-insight"');
    expect(markup).not.toContain('data-testid="studio-abstain"');
  });

  it("abstain shows the named reason and no rows", () => {
    const markup = html({
      badge: "ABSTAIN",
      abstained: true,
      abstain_reason: "reserved_param:as_of",
      text: "A longer sentence that is not the stamp.",
      assumptions: ["GEN-01: validate:ungranted:alerts", "live Cortex ask"],
      sql_used: null,
      rows: [{ sku: "FAKE_ROW_SHOULD_NOT_RENDER", spend: 999 }],
    });
    expect(markup).toContain('data-testid="studio-abstain"');
    expect(markup).toContain('data-testid="studio-abstain-reason"');
    expect(markup).toContain("That question uses a reserved date setting, so no figure was given.");
    expect(markup).not.toContain("reserved_param:as_of");
    expect(markup).not.toContain("FAKE_ROW_SHOULD_NOT_RENDER");
    expect(markup).not.toContain('data-testid="studio-rows"');
    expect(markup).not.toContain('data-testid="studio-chart"');
    expect(markup).not.toContain('role="alert"');
    expect(markup).not.toContain('data-testid="studio-insight"');
    expect(markup).toContain("no SQL");
  });

  it("omits stamps the envelope does not carry", () => {
    const markup = html(answered());
    expect(markup).not.toContain('data-testid="studio-stamps"');
    expect(markup).not.toContain("not stamped");
    for (const slot of STAMP_SLOTS) {
      expect(markup).not.toContain(`data-stamp="${slot.id}"`);
    }
  });

  it("reconfirm shows the reason, the suggestion, and Yes and No", () => {
    const markup = html({
      badge: "ABSTAIN",
      abstained: true,
      text: "would abstain",
      reconfirm: {
        reason_code: "unknown_measure",
        reason_text: "no measure matched",
        suggested_question: "closest stock question",
        token: "rcfexample",
      },
    });
    expect(markup).toContain('data-testid="studio-reconfirm"');
    expect(markup).toContain("no measure matched");
    expect(markup).toContain("closest stock question");
    expect(markup).toContain('data-testid="studio-reconfirm-yes"');
    expect(markup).toContain(">Yes<");
    expect(markup).toContain('data-testid="studio-reconfirm-no"');
    expect(markup).toContain(">No<");
    expect(markup).not.toContain('data-testid="studio-abstain"');
    expect(markup).not.toContain('data-testid="studio-rows"');
  });

  it("seeds the ladder while the envelope is empty and no SSE has arrived", () => {
    const markup = renderToStaticMarkup(
      createElement(ResultView, {
        envelope: null,
        stages: [],
        onCancel: () => undefined,
      }),
    );
    expect(markup).toContain('data-testid="ask-stages"');
    expect(markup).toContain("Understanding your question");
    expect(markup).toContain('data-testid="ask-breath"');
    expect(markup).toContain('data-testid="ask-stages-cancel"');
    const idle = renderToStaticMarkup(createElement(ResultView, { envelope: null, stages: [] }));
    expect(idle).toBe("");
  });

  it("shows ask stages and cancel while the envelope is still empty", () => {
    const stages: AskStageEvent[] = [
      { stage: "retrieve", t_ms: 1500, status: "done" },
      { stage: "generate", t_ms: 4000, status: "started" },
    ];
    const markup = renderToStaticMarkup(
      createElement(ResultView, {
        envelope: null,
        stages,
        onCancel: () => undefined,
      }),
    );
    expect(markup).toContain('data-testid="ask-stages"');
    expect(markup).toContain("Retrieve");
    expect(markup).toContain("Generate");
    expect(markup).toContain(">1s<");
    expect(markup).toContain('data-testid="ask-stages-cancel"');
    expect(markup).not.toContain('data-testid="studio-sql"');
  });

  it("an empty stage list leaves the answered view unchanged", () => {
    const plain = html(answered());
    const withEmpty = renderToStaticMarkup(
      createElement(ResultView, { envelope: answered(), stages: [] }),
    );
    expect(withEmpty).toBe(plain);
    expect(withEmpty).not.toContain("ask-stages");
  });

  it("a valid chart spec replaces the column-type chart", () => {
    const markup = html(
      answered({
        chart_spec: { kind: "pie", x: "country", y: ["spend"], series: null },
        chart_adjust: {
          kinds: ["bar", "pie"],
          x: ["country"],
          y: ["spend"],
          series: [],
        },
      }),
    );
    expect(markup).toContain('data-chart-kind="pie"');
    expect(markup).toContain('data-chart-shape="pie"');
    expect(markup).toContain('data-testid="studio-chart-adjust"');
    expect(markup).toContain('data-testid="studio-chart-kind-pie"');
    expect(markup).toContain('data-testid="studio-chart-x-country"');
    expect(markup).toContain('data-testid="studio-chart-y-spend"');
    expect(markup).not.toContain("<select");
  });

  it("a Netie spec draws from the full result and carries result_id", () => {
    const markup = html(
      answered({
        result_id: "res_studio",
        chart_spec: {
          type: "bar",
          x: "country",
          y: ["spend"],
          title: "MY is the larger market",
          result_id: "res_studio",
          insights: [{ text: "Check KL.", owner: "Ops", action: "Review fill" }],
        },
      }),
    );
    expect(markup).toContain('data-testid="netie-chart"');
    expect(markup).toContain('data-result-id="res_studio"');
    expect(markup).toContain("MY is the larger market");
    expect(markup).toContain("Check KL.");
    expect(markup).toContain("Ops");
    expect(markup).toContain("Review fill");
    expect(markup).not.toContain('data-testid="studio-chart-adjust"');
  });

  it("an invalid Netie spec is refused with a clear message", () => {
    const markup = html(
      answered({
        result_id: "res_studio",
        chart_spec: { type: "bar", x: "missing", y: ["spend"], title: "Must not draw" },
      }),
    );
    expect(markup).toContain('data-testid="netie-chart-error"');
    expect(markup).toContain("missing");
    expect(markup).toContain("not in the result");
    expect(markup).not.toContain('data-testid="netie-chart"');
    expect(markup).not.toContain('data-chart-kind="bar"');
  });

  it("a spec that names a missing column falls back to today's chart", () => {
    const markup = html(
      answered({
        chart_spec: { kind: "pie", x: "missing", y: ["spend"] },
      }),
    );
    expect(markup).toContain('data-chart-kind="bar"');
    expect(markup).not.toContain('data-chart-shape="pie"');
    expect(markup).not.toContain('data-testid="studio-chart-adjust"');
  });

  it("Chat answer card mounts ResultView", () => {
    const card = readFileSync(join(here, "../AnswerMessage.tsx"), "utf8");
    expect(card).toContain("ResultView");
    const studio = readFileSync(join(here, "../../pages/StudioPage.tsx"), "utf8");
    expect(studio).not.toContain("ResultView");
    expect(studio).not.toContain("studioEnvelope");
  });
});
