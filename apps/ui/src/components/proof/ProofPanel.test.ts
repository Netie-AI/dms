import { createElement } from "react";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";
import { AnswerMessage } from "@/components/AnswerMessage";
import { AppProvider } from "@/context/AppContext";
import { publishFeatures } from "@/lib/features";
import type { AnswerEnvelope } from "@/lib/types";
import { ProofPanel } from "./ProofPanel";
import { defaultProofTab, tabFromKey, type ProofTab } from "./tabs";
import { sourceGroups } from "./sources";
import { PROOF_PAGE_SIZE } from "./ProofTable";

const here = dirname(fileURLToPath(import.meta.url));

const TEXT = "UNIQUE_PROOF_ANSWER_TEXT";

function envelope(over: Partial<AnswerEnvelope> = {}): AnswerEnvelope {
  return {
    answer_id: "ans_proof",
    text: TEXT,
    values: [],
    badge: "L2_VALIDATED",
    abstained: false,
    assumptions: ["live Cortex ask"],
    as_of: "2026-12-02T00:00:00Z",
    sql_used: "SELECT month, rev FROM sales",
    rows: [
      { month: "Jan", rev: 10 },
      { month: "Feb", rev: 4 },
    ],
    contributing_sources: [
      {
        ref_id: "src_sales",
        container: "sales",
        kind: "sql",
        row_count: 2,
        contribution: 1,
      },
    ],
    chart: { kind: "bar", x: "month", y: "rev", title: "Revenue" },
    served_model: "fixture",
    route: "ai",
    ...over,
  };
}

function panel(over: Record<string, unknown> = {}, showChart = true): string {
  return renderToStaticMarkup(
    createElement(ProofPanel, { envelope: { ...envelope(), ...over }, showChart }),
  );
}

function message(env: AnswerEnvelope): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      null,
      createElement(AppProvider, null, createElement(AnswerMessage, { envelope: env })),
    ),
  );
}

afterEach(() => {
  publishFeatures({});
});

describe("ProofPanel", () => {
  it("opens on Data with table, chart, query tab, sources tab, and no answer text", () => {
    const html = panel();
    expect(html).toContain('data-testid="proof-panel"');
    expect(html).toContain('role="tablist"');
    expect(html).toContain('role="tab"');
    expect(html).toContain('role="tabpanel"');
    expect(html).toContain('data-testid="proof-tab-data"');
    expect(html).toContain('data-testid="proof-tab-query"');
    expect(html).toContain('data-testid="proof-tab-stats"');
    expect(html).toContain('data-testid="proof-tab-sources"');
    expect(html).toContain('aria-selected="true"');
    expect(html).toContain('data-testid="proof-data"');
    expect(html).toContain('data-testid="proof-chart"');
    expect(html).toContain("SELECT month, rev FROM sales");
    expect(html).toContain("sales");
    expect(html).not.toContain("<details");
    expect(html).not.toContain(TEXT);
    expect(html.match(new RegExp(TEXT, "g"))).toBeNull();
  });

  it("main chart kind matches the panel chart kind for a conflicting envelope", () => {
    publishFeatures({ proof_panel: true });
    const env = envelope({
      chart: { kind: "line", x: "month", y: "rev" },
      chart_spec: { kind: "bar", x: "month", y: ["rev"], series: null },
    });
    const html = message(env);
    const mainTag = html.match(/<div[^>]*data-testid="answer-chart-main"[^>]*>/);
    const panelTag = html.match(/<section[^>]*data-testid="proof-panel"[^>]*>/);
    const mainKind = mainTag?.[0].match(/data-chart-kind="([^"]+)"/)?.[1];
    const panelKind = panelTag?.[0].match(/data-chart-kind="([^"]+)"/)?.[1];
    expect(mainKind).toBe("line");
    expect(panelKind).toBe("line");
    expect(html).toContain('data-testid="proof-panel"');
    expect(html).not.toContain('data-testid="answer-details"');
    expect(html).not.toContain("<details");
  });

  it("tabs expose aria roles and keyboard mapping", () => {
    const html = panel();
    expect(html).toContain('aria-label="Proof"');
    expect(html).toContain("aria-controls");
    expect(html).toContain("aria-labelledby");
    const order: ProofTab[] = ["data", "query", "stats", "sources"];
    expect(tabFromKey("data", "ArrowRight")).toBe("query");
    expect(tabFromKey("sources", "ArrowRight")).toBe("data");
    expect(tabFromKey("data", "ArrowLeft")).toBe("sources");
    expect(tabFromKey("query", "Home")).toBe("data");
    expect(tabFromKey("data", "End")).toBe("sources");
    expect(tabFromKey("data", "Enter")).toBe("data");
    expect(defaultProofTab(true, true)).toBe("data");
    expect(defaultProofTab(false, true)).toBe("query");
    expect(order).toHaveLength(4);
  });

  it("pages at 25 and lists sources as given when the envelope does not split them", () => {
    expect(PROOF_PAGE_SIZE).toBe(25);
    const many = Array.from({ length: 30 }, (_, i) => ({ month: `M${i}`, rev: i }));
    const html = panel({ rows: many });
    expect(html).toContain("Rows 1 to 25 of 30");
    expect(html).toContain('data-testid="proof-page-next"');
    expect(html).toContain('data-testid="proof-csv"');
    expect(html).toContain('data-testid="proof-sources"');
    expect(html).not.toContain("proof-sources-looked");
  });

  it("splits used vs only looked at when the envelope names both", () => {
    const html = panel({
      looked_at_sources: [
        {
          ref_id: "src_notes",
          container: "notes",
          kind: "xlsx",
          row_count: 0,
          contribution: 0,
        },
      ],
    });
    expect(html).toContain('data-testid="proof-sources-used"');
    expect(html).toContain('data-testid="proof-sources-looked"');
    expect(html).toContain("notes");
    expect(sourceGroups({ contributing_sources: [], looked_at_sources: [] }).looked).toBeNull();
  });

  it("copy button sits on the query that ran", () => {
    const html = panel();
    expect(html).toContain('data-testid="proof-sql-copy"');
    expect(html).toContain(">Copy<");
    expect(html).toContain('data-testid="proof-sql"');
  });

  it("does not dump a planted DSN, password, snippet, origin_uri, or ungranted member", () => {
    const planted = "PLANTED_DSN_PASS";
    const origin = "file:///tmp/PLANTED_ORIGIN_URI.xlsx";
    const ungranted = "PLANTED_UNGRANTED_COL";
    const html = panel({
      sql_used: `SELECT month, rev FROM sales -- postgres://reader:${planted}@db.example.test/sales password=${planted}`,
      contributing_sources: [
        {
          ref_id: "src_sales",
          container: "sales",
          member: ungranted,
          kind: "sql",
          row_count: 2,
          contribution: 1,
          origin_uri: origin,
          snippet: `password=${planted} secret chunk`,
        },
      ],
    });
    expect(html).toContain("[redacted]");
    expect(html).toContain("SELECT month, rev FROM sales");
    expect(html).toContain("sales");
    expect(html).not.toContain(planted);
    expect(html).not.toContain("postgres://");
    expect(html).not.toContain(origin);
    expect(html).not.toContain("origin_uri");
    expect(html).not.toContain("secret chunk");
    expect(html).not.toContain("snippet");
    expect(html).not.toContain(ungranted);
    expect(html).toContain('data-testid="proof-sql"');
    expect(html).toContain('data-testid="proof-sources"');
  });
});

describe("flag off byte identity", () => {
  it("AnswerMessage keeps closed Details and no proof panel", () => {
    publishFeatures({ proof_panel: false });
    const html = message(envelope());
    const off = message(envelope());
    publishFeatures({});
    const unset = message(envelope());
    expect(html).toBe(off);
    expect(html).toBe(unset);
    expect(html).toContain('data-testid="answer-details"');
    expect(html).not.toMatch(/<details[^>]*\sopen[\s>]/);
    expect(html).not.toContain('data-testid="proof-panel"');
    expect(html).toContain(TEXT);
  });

  it("sell card source is untouched", () => {
    const sell = readFileSync(join(here, "../studio/SellAnswerCard.tsx"), "utf8");
    expect(sell).not.toContain("ProofPanel");
    expect(sell).not.toContain("proof_panel");
    expect(sell).not.toContain("resolveChart");
  });
});
