import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SellAnswerCard } from "./SellAnswerCard";
import type { AnswerEnvelope } from "@/lib/types";

function envelope(): AnswerEnvelope {
  return {
    answer_id: "ans_sell",
    text: "Here is stock by warehouse.",
    values: [],
    badge: "L2_VALIDATED",
    abstained: false,
    assumptions: [],
    as_of: "2026-11-28T00:00:00Z",
    contributing_sources: [],
    sql_used: "SELECT location_id, quantity_kg FROM inventory",
    rows: [
      { location_id: "WH-A", quantity_kg: 1200 },
      { location_id: "WH-B", quantity_kg: 3400 },
    ],
    sell_profile: true,
    sell_checks: ["grant", "read_only", "explain", "shape"],
    sell_row_cap: 20,
    chart_spec: { kind: "bar", x: "location_id", y: ["quantity_kg"], series: null },
  };
}

describe("SellAnswerCard", () => {
  it("shows one serving-status chip, not a second verified chip", () => {
    const env = envelope();
    env.badge = "AI_SQL_RAN";
    env.confidence = {
      label: "verified",
      score: 24 / 30,
      measured: "24/30",
      reasons: ["self_consistency"],
    };
    const markup = renderToStaticMarkup(createElement(SellAnswerCard, { envelope: env }));
    expect(markup).toContain('data-testid="verification-badge"');
    expect(markup).toContain("generated, not reviewed");
    expect(markup).toContain("measured 24/30 correct");
    expect(markup).not.toMatch(/AI SQL/i);
    expect(markup).not.toMatch(/data-confidence="verified"/);
    expect(markup).not.toMatch(/>verified</);
  });

  it("keeps generated answers on the serving badge", () => {
    const env = envelope();
    env.confidence = {
      label: "verified",
      score: null,
      measured: null,
      reasons: ["verified_query_rerun", "uncalibrated"],
    };
    const markup = renderToStaticMarkup(createElement(SellAnswerCard, { envelope: env }));
    expect(markup).toContain("generated");
    expect(markup).toContain("check sources");
    expect(markup).not.toMatch(/data-confidence="verified"/);
  });

  it("puts the answer first and keeps SQL and rows behind buttons", () => {
    const markup = renderToStaticMarkup(createElement(SellAnswerCard, { envelope: envelope() }));
    expect(markup.indexOf("Here is stock by warehouse.")).toBeGreaterThan(-1);
    expect(markup.indexOf("Here is stock by warehouse.")).toBeLessThan(markup.indexOf("See SQL"));
    expect(markup).toContain("See SQL");
    expect(markup).toContain("See rows");
    expect(markup).toContain("How I checked");
    expect(markup).toContain('data-testid="sell-chart"');
    expect(markup).toContain("answer-landed");
    expect(markup).not.toContain("SELECT location_id");
    expect(markup).not.toContain('data-testid="sell-rows"');
    expect(markup).not.toContain('data-testid="sell-sql"');
  });

  it("shows a clarifying question and its options", () => {
    const env = envelope();
    env.abstained = true;
    env.badge = "ABSTAIN";
    env.text = "Which warehouse should I use?";
    env.sql_used = undefined;
    env.rows = [];
    env.chart_spec = undefined;
    env.clarify = {
      clarify_id: "sell",
      question: "Which warehouse should I use?",
      readings: [
        { reading_id: "r1", label: "Warehouse A" },
        { reading_id: "r2", label: "Warehouse B" },
      ],
    };
    const markup = renderToStaticMarkup(createElement(SellAnswerCard, { envelope: env }));
    expect(markup).toContain("Which warehouse should I use?");
    expect(markup).toContain("Warehouse A");
    expect(markup).toContain("Warehouse B");
    expect(markup).toContain('data-testid="clarify-card"');
  });
});
