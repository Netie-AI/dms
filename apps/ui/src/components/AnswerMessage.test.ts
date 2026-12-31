import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, expectTypeOf, it } from "vitest";
import { AnswerMessage, layerCopy } from "@/components/AnswerMessage";
import { AppProvider } from "@/context/AppContext";
import { type AnswerStatus, type UncheckedKind } from "@/lib/badgeCopy";
import { rowsToCsv } from "@/lib/rowsToCsv";
import type { AnswerEnvelope } from "@/lib/types";

function markup(envelope: AnswerEnvelope): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      null,
      createElement(AppProvider, null, createElement(AnswerMessage, { envelope })),
    ),
  );
}

function envelope(reconfirm: AnswerEnvelope["reconfirm"]): AnswerEnvelope {
  return {
    answer_id: "ans_reconfirm",
    text: "The query needs a definition.",
    values: [],
    badge: "ABSTAIN",
    abstained: true,
    assumptions: [],
    as_of: "2026-10-28T00:00:00Z",
    contributing_sources: [],
    reconfirm,
  };
}

describe("Chat reconfirm card", () => {
  it("shows Yes without opening Details when a definition is present", () => {
    const html = markup(
      envelope({
        reason_code: "undeclared_join",
        reason_text: "That join is not in the approved ontology.",
        suggested_question: "",
        definition: "orders.customer_id = customers.id",
        token: "rcfexample",
      }),
    );
    const yesAt = html.indexOf('data-testid="chat-reconfirm-yes"');
    const detailsAt = html.indexOf("<details");
    expect(yesAt).toBeGreaterThan(-1);
    expect(detailsAt).toBeGreaterThan(yesAt);
    expect(html).toContain('data-testid="chat-reconfirm-no"');
    expect(html).toContain(">Yes<");
    expect(html).toContain(">No<");
    expect(html).toContain("That join is not in the approved ontology.");
    expect(html).toContain("orders.customer_id = customers.id");
    expect(html).not.toMatch(/<details[^>]*\sopen[\s>]/);
  });

  it("shows Yes for a suggestion when there is no definition", () => {
    const html = markup(
      envelope({
        reason_code: "unknown_measure",
        reason_text: "no measure matched",
        suggested_question: "closest stock question",
        token: "rcfexample",
      }),
    );
    const yesAt = html.indexOf('data-testid="chat-reconfirm-yes"');
    const detailsAt = html.indexOf("<details");
    const studioAt = html.indexOf('data-testid="studio-reconfirm-yes"');
    expect(yesAt).toBeGreaterThan(-1);
    expect(detailsAt).toBeGreaterThan(yesAt);
    expect(studioAt).toBeGreaterThan(detailsAt);
    expect(html).toContain('data-testid="studio-reconfirm-no"');
    expect(html).toContain("closest stock question");
    expect(html).toContain("no measure matched");
  });

  it("stays byte-identical when clarify and access_needed are absent", () => {
    const base = envelope(null);
    const html = markup(base);
    const withNulls = markup({ ...base, clarify: null, access_needed: null });
    const junk = markup({
      ...base,
      clarify: { question: "Which one?" } as AnswerEnvelope["clarify"],
      access_needed: { table: "orders" } as AnswerEnvelope["access_needed"],
    });
    expect(withNulls).toBe(html);
    expect(junk).toBe(html);
    expect(html).not.toContain("clarify-card");
    expect(html).not.toContain("access-card");
    expect(html).not.toContain("Ask the steward for access");
  });

  it("shows a grant ask-back on the one access card and no result figure", () => {
    const text = "Sales by month needs sales.amount from erp, which this Space can't see yet.";
    const html = markup({
      ...envelope(null),
      text,
      rows: [],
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
        token: "gakexample",
      },
    });
    expect(html.match(/data-testid="access-card"/g)).toHaveLength(1);
    expect(html).not.toContain("grant-askback-card");
    expect(html).toContain("sales.amount from erp is not shared with this Space.");
    expect(html).toContain('data-testid="access-allow-sales.amount"');
    expect(html).toContain('data-testid="access-pick-ledger.net_total"');
    expect(html).not.toContain('data-testid="access-pick-sales.amount"');
    expect(html).not.toContain('data-testid="access-allow-ledger.net_total"');
    expect(html).toContain("SUM(sales.amount)");
    expect(html).not.toContain("Ask the steward for access");
    expect(html).not.toContain("12345");
  });

  it("hides the card when the offer has no suggestion and no definition", () => {
    const html = markup(
      envelope({
        reason_code: "unknown_measure",
        reason_text: "no measure matched",
        suggested_question: "   ",
        token: "rcfexample",
      }),
    );
    expect(html).not.toContain('data-testid="chat-reconfirm-yes"');
  });
});

describe("Document answer layer copy", () => {
  const doc: AnswerEnvelope = {
    answer_id: "ans_doc",
    text: "Damaged goods may be returned with the original receipt.",
    values: [{ id: "v_count", value: 0, label: "row_count" }],
    badge: "L2_VALIDATED",
    abstained: false,
    sql_used: "-- document retrieval (no SQL)",
    assumptions: [],
    as_of: "2026-10-30T00:00:00Z",
    contributing_sources: [],
    route: "document",
  };

  it("says the documents answered, not generated SQL", () => {
    expect(layerCopy(doc).headline).toBe("Answered from this Space's documents.");
    expect(layerCopy(doc).headline).not.toMatch(/SQL/);
  });

  it("keeps the badge copy for every other route", () => {
    expect(layerCopy({ ...doc, route: "rag" }).headline).toBe(
      "This SQL was generated, then checked.",
    );
  });

  it("renders a 214-row list with 25-row paged preview and full 214-row CSV export", () => {
    const rows = Array.from({ length: 214 }, (_, idx) => ({
      supplier_id: `SUP-${String(idx + 1).padStart(3, "0")}`,
      lead_time_days: idx + 1,
    }));
    const fullList: AnswerEnvelope = {
      answer_id: "ans_214",
      text: "214 suppliers are listed.",
      values: [{ id: "v_count", value: 214, label: "row_count" }],
      badge: "AI_SQL_RAN",
      abstained: false,
      sql_used: "SELECT supplier_id, lead_time_days FROM suppliers ORDER BY lead_time_days",
      assumptions: [],
      as_of: "2026-12-12T00:00:00Z",
      contributing_sources: [],
      rows,
    };
    const html = markup(fullList);
    const tableAt = html.indexOf('data-testid="rows-table"');
    const tableEnd = html.indexOf("</table>", tableAt);
    const firstTable = html.slice(tableAt, tableEnd);
    expect(firstTable).toContain("SUP-001");
    expect(firstTable).toContain("SUP-025");
    expect(firstTable).not.toContain("SUP-026");
    expect(html).toContain("Showing 1-25 of 214 rows - Download CSV for the full set.");
    expect(html).toContain(">Prev<");
    expect(html).toContain(">Next<");
    expect(html).toContain("Download CSV");
    expect(html).toContain("Download Excel");
    const csv = rowsToCsv(rows);
    const lines = csv.trim().split("\r\n");
    expect(lines).toHaveLength(215);
    expect(lines[1]).toContain("SUP-001,1");
    expect(lines[214]).toContain("SUP-214,214");
  });
});

describe("one verification status per answer", () => {
  it("cannot show not checked and verified on the same AI SQL answer", () => {
    const html = markup({
      answer_id: "ans_monthly",
      text: "Monthly total is 42.",
      values: [{ id: "v1", value: 42, label: "total" }],
      badge: "AI_SQL_RAN",
      abstained: false,
      sql_used: "SELECT 42",
      assumptions: [],
      as_of: "2026-12-27T00:00:00Z",
      contributing_sources: [],
      rows: [{ total: 42 }],
      confidence: {
        label: "verified",
        score: 38 / 40,
        measured: "38/40",
        reasons: ["figure_in_rows"],
      },
    });
    const notReviewed = /generated, not reviewed/i.test(html);
    const verifiedChip = /data-confidence="verified"/.test(html) || />verified</.test(html);
    expect(notReviewed && verifiedChip, "one answer showed both not reviewed and verified").toBe(
      false,
    );
    expect(html).toContain("generated, not reviewed");
    expect(html).not.toMatch(/AI SQL/i);
    expect(html).not.toMatch(/data-confidence="verified"/);
    expect(html).not.toMatch(/>verified</);
  });

  it("lowers a certified answer rated unsure to one mute chip", () => {
    const html = markup({
      answer_id: "ans_cert_unsure",
      text: "Stock is 9.",
      values: [{ id: "v1", value: 9, label: "stock" }],
      badge: "L0_CERTIFIED",
      abstained: false,
      sql_used: "SELECT 9",
      assumptions: [],
      as_of: "2026-12-27T00:00:00Z",
      contributing_sources: [],
      rows: [{ stock: 9 }],
      confidence: {
        label: "unsure",
        score: null,
        measured: null,
        reasons: ["unchecked"],
      },
    });
    expect(html).toContain("not sure yet");
    expect(html).not.toMatch(/>certified</);
    expect(html).not.toMatch(/data-confidence=/);
  });

  it("makes verified unrepresentable on an unchecked serving path", () => {
    expectTypeOf<Extract<AnswerStatus["label"], "verified">>().toEqualTypeOf<never>();
    expectTypeOf<
      Extract<AnswerStatus, { kind: UncheckedKind; tone: "ok" }>
    >().toEqualTypeOf<never>();
    expectTypeOf<
      Extract<AnswerStatus, { kind: "AI_SQL_RAN"; label: "verified" | "certified" | "governed" }>
    >().toEqualTypeOf<never>();
    type Dual = AnswerStatus & { label: "verified" };
    expectTypeOf<Extract<Dual, { label: "generated, not reviewed" }>>().toEqualTypeOf<never>();
  });
});
