import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fileHref, refusalSentence, ruleCitations, ruleLine, type RuleCitationItem } from "@/lib/companyRules";
import { RuleCitation, RuleViewer } from "./RuleCitation";
import { RuleRow } from "@/pages/RulesPage";

const cite = (over: Partial<RuleCitationItem> = {}): RuleCitationItem => ({
  rule_id: "cr_1",
  file: "handbook.docx",
  location: "section “Sales”",
  quote: "Refunded orders do not count as sales.",
  doc_id: "rd_1",
  passage: 1,
  page: null,
  section: "Sales",
  href: "/v1/studio/rules/documents/rd_1/file?space_id=sp",
  ...over,
});

const html = (env: Record<string, unknown> | null) =>
  renderToStaticMarkup(createElement(RuleCitation, { envelope: env, spaceId: "sp" }));

describe("RuleCitation", () => {
  it("shows the rule beside the figure as file, place and quoted line", () => {
    const out = html({ rules: [cite()] });
    expect(out).toContain(
      "Rule: handbook.docx, section “Sales”, “Refunded orders do not count as sales.”",
    );
    expect(out).toContain('data-testid="rule-citation-open"');
    expect(out).toContain('type="button"');
  });

  it("says so when no rule was found", () => {
    const out = html({ rules: [], rules_note: "No approved company rule was found for this question." });
    expect(out).toContain("No approved company rule was found for this question.");
    expect(out).not.toContain("rule-citation-open");
  });

  it("renders nothing when the envelope carries no rules (flag off)", () => {
    expect(html({ text: "Sales were 170.", rows: [{ sales: 170 }] })).toBe("");
    expect(html(null)).toBe("");
  });

  it("labels two rules that disagree", () => {
    const out = html({
      rules: [cite(), cite({ rule_id: "cr_2", file: "finance.pdf", location: "page 2", page: 2 })],
      rules_conflict: true,
    });
    expect(out).toContain("Rules that disagree");
    expect(out).toContain("Rule: finance.pdf, page 2,");
  });

  it("keeps Chinese and Malay text as written", () => {
    const zh = "退款订单不计入销售额。";
    const ms = "Pesanan yang dibayar balik tidak dikira sebagai jualan.";
    const out = html({
      rules: [
        cite({ quote: zh, location: "section “销售规则”" }),
        cite({ rule_id: "cr_3", quote: ms, location: "section “Peraturan jualan”" }),
      ],
    });
    expect(out).toContain(`Rule: handbook.docx, section “销售规则”, “${zh}”`);
    expect(out).toContain(ms);
    expect(out).toContain('dir="auto"');
  });

  it("drops a citation that does not point at a rules document", () => {
    expect(ruleCitations({ rules: [cite({ href: "https://elsewhere.example/x" })] })).toEqual([]);
    expect(ruleCitations({ rules: [{ file: "a.pdf" }, "junk", null] })).toEqual([]);
    expect(ruleCitations({ rules: "not a list" })).toEqual([]);
  });
});

describe("RuleViewer", () => {
  const doc = {
    doc_id: "rd_1",
    file: "handbook.pdf",
    version: 1,
    kind: "pdf",
    current: true,
    passages: [
      { passage: 0, location: "page 1", text: "Introduction." },
      { passage: 1, location: "page 2", text: "Policy. Refunded orders do not count as sales. End." },
    ],
  };

  it("opens the file at the cited place with the line marked", () => {
    const out = renderToStaticMarkup(
      createElement(RuleViewer, {
        rule: cite({ file: "handbook.pdf", location: "page 2", page: 2, href: "/v1/studio/rules/documents/rd_1/file?space_id=sp#page=2" }),
        spaceId: "sp",
        onClose: () => undefined,
        initial: { state: "ready", doc },
      }),
    );
    expect(out).toContain('role="dialog"');
    expect(out).toContain('aria-current="true"');
    expect(out).toContain("Policy. <mark>Refunded orders do not count as sales.</mark> End.");
    expect(out).toContain("Open the original file at page 2");
    expect(out).toContain('href="/api/v1/studio/rules/documents/rd_1/file?space_id=sp#page=2"');
  });

  it("says plainly when the file cannot be opened", () => {
    const out = renderToStaticMarkup(
      createElement(RuleViewer, {
        rule: cite(),
        spaceId: "sp",
        onClose: () => undefined,
        initial: { state: "failed", error: "That file was not found in this Space. Upload it again." },
      }),
    );
    expect(out).toContain('role="alert"');
    expect(out).toContain("That file was not found in this Space. Upload it again.");
  });

  it("says a newer version exists when the cited file was replaced", () => {
    const out = renderToStaticMarkup(
      createElement(RuleViewer, {
        rule: cite(),
        spaceId: "sp",
        onClose: () => undefined,
        initial: { state: "ready", doc: { ...doc, current: false } },
      }),
    );
    expect(out).toContain("This is version 1. A newer version of the file has been uploaded.");
  });
});

describe("RuleRow", () => {
  const row = (status: string) =>
    renderToStaticMarkup(
      createElement(RuleRow, {
        rule: { ...cite(), status, version: 1, file_version: 2, approved_by: "steward-a" },
        busy: false,
        canChange: true,
        onApprove: () => undefined,
        onWithdraw: () => undefined,
        onRevise: () => undefined,
      }),
    );

  it("shows file, place and quote, and Approve while proposed", () => {
    const out = row("proposed");
    expect(out).toContain("handbook.docx (version 2), section “Sales”");
    expect(out).toContain("“Refunded orders do not count as sales.”");
    expect(out).toContain("Waiting for approval");
    expect(out).toContain(">Approve</button>");
  });

  it("offers a new wording and withdraw once approved", () => {
    const out = row("approved");
    expect(out).toContain("Approved by steward-a");
    expect(out).toContain("Change the wording");
    expect(out).toContain(">Withdraw</button>");
    expect(out).not.toContain(">Approve</button>");
  });
});

describe("companyRules helpers", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("writes the citation line and the file link", () => {
    expect(ruleLine(cite({ location: "" }))).toBe("Rule: handbook.docx, “Refunded orders do not count as sales.”");
    expect(fileHref(cite())).toBe("/api/v1/studio/rules/documents/rd_1/file?space_id=sp");
  });

  it("reads the plain sentence from a refusal", async () => {
    const res = new Response(
      JSON.stringify({ detail: { code: "document_password", message: "locked.pdf is password-protected." } }),
      { status: 422 },
    );
    expect(await refusalSentence(res, "fallback")).toBe("locked.pdf is password-protected.");
    expect(await refusalSentence(new Response("nope", { status: 500 }), "Try again.")).toBe("Try again.");
  });
});
