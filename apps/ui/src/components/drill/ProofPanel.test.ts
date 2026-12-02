import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { FAKE_FIGURE_DRILL } from "@/lib/proofPathFixtures";
import { ProofPanel, proofInspectorJson, queryTabSql } from "./ProofPanel";

describe("ProofPanel", () => {
  it("opens on the Data tab with figure buttons", () => {
    const html = renderToStaticMarkup(
      createElement(ProofPanel, {
        envelope: {
          values: [{ id: "v_spend", value: 10, label: "MY spend" }],
          figure_drill: FAKE_FIGURE_DRILL,
          sql_used: "SELECT 1",
          rows: [{ a: 1 }],
          contributing_sources: [{ ref_id: "s1" }],
        },
        onFigure: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="proof-panel"');
    expect(html).toContain('data-testid="proof-tab-data"');
    expect(html).toContain('data-testid="proof-data-tab"');
    expect(html).toContain('data-testid="figure-drill"');
  });

  it("Query tab markup redacts a planted DSN and password literal", () => {
    const planted = "PLANTED_DSN_PASS";
    const html = renderToStaticMarkup(
      createElement(ProofPanel, {
        envelope: {
          sql_used: `SELECT month FROM sales -- postgres://reader:${planted}@db.example.test/PLANTED_HIDDEN_TABLE password=${planted}`,
          rows: [{ month: "Jan" }],
        },
        onFigure: () => undefined,
        initialTab: "query",
      }),
    );
    expect(html).toContain('data-testid="proof-query"');
    expect(html).toContain("SELECT month FROM sales");
    expect(html).toContain("[redacted]");
    expect(html).not.toContain(planted);
    expect(html).not.toContain("postgres://");
    expect(html).not.toContain("PLANTED_HIDDEN_TABLE");
  });

  it("queryTabSql is displaySql, not raw sql_used", () => {
    const planted = "PLANTED_DSN_PASS";
    const raw = `SELECT token FROM sales -- postgres://reader:${planted}@db/secret_employees password='${planted}' token='PLANTED_COL_VALUE'`;
    const out = queryTabSql(raw);
    expect(out).toContain("SELECT token FROM sales");
    expect(out).not.toContain(planted);
    expect(out).not.toContain("secret_employees");
    expect(out).not.toContain("PLANTED_COL_VALUE");
    expect(queryTabSql(null)).toBe("");
  });

  it("inspector JSON omits drillthrough and permalink tokens", () => {
    const body = JSON.stringify(proofInspectorJson(FAKE_FIGURE_DRILL, 2, 1));
    expect(body).toContain("v_spend");
    expect(body).not.toContain("token");
    expect(body).not.toContain("dt_fig_spend");
    expect(body).not.toContain("permalink");
  });
});
