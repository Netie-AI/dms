import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { RuleCitation } from "@/components/studio/RuleCitation";
import {
  pagesWithoutText,
  ruleConflict,
  type ProposedRule,
  type RuleConflictDetail,
} from "@/lib/companyRules";
import { ConflictChoice, laterWords, PagesChoice, ReplacesPicker } from "@/pages/RuleChoices";
import { RuleRow } from "@/pages/RulesPage";

const rule = (over: Partial<ProposedRule> = {}): ProposedRule => ({
  rule_id: "cr_new",
  file: "sales.docx",
  location: "paragraph 2",
  quote: "Refunded orders count as sales until the refund settles.",
  doc_id: "rd_2",
  passage: 1,
  href: "/v1/studio/rules/documents/rd_2/file?space_id=sp",
  status: "proposed",
  version: 1,
  ...over,
});

const conflict = (canKeepBoth: boolean): RuleConflictDetail => ({
  message: "An approved rule on the same subject says something different. Choose which one counts, and from when.",
  newRule: rule(),
  live: [rule({ rule_id: "cr_old", file: "finance.docx", quote: "Refunded orders do not count as sales." })],
  canKeepBoth,
});

const conflictHtml = (canKeepBoth: boolean) =>
  renderToStaticMarkup(
    createElement(ConflictChoice, {
      conflict: conflict(canKeepBoth),
      busy: false,
      onChoose: () => undefined,
      onClose: () => undefined,
    }),
  );

describe("ConflictChoice (COMPANY-RULES-02)", () => {
  it("shows both texts and buttons that say what they do", () => {
    const out = conflictHtml(true);
    expect(out).toContain('role="dialog"');
    expect(out).toContain("The rule you are approving");
    expect(out).toContain("“Refunded orders count as sales until the refund settles.”");
    expect(out).toContain("The approved rule now");
    expect(out).toContain("“Refunded orders do not count as sales.”");
    expect(out).toContain("The new rule counts from");
    expect(out).toContain('type="date"');
    expect(out).toContain("Use the new rule from today and stop the old one");
    expect(out).toContain("Keep the old rule and drop the new one");
    expect(out).toContain("Keep both: they are about different things");
    expect(out).toContain("Cancel, change nothing");
    expect(out).not.toContain(">Approve<");
  });

  it("never offers to keep two wordings of one rule", () => {
    expect(conflictHtml(false)).not.toContain("Keep both");
  });

  it("reads a 409 conflict from the API", () => {
    const parsed = ruleConflict({
      ok: false,
      error: "An approved rule on the same subject says something different. Choose which one counts, and from when.",
      status: 409,
      detail: { code: "rule_conflict", new: rule(), live: [rule({ rule_id: "cr_old" })], can_keep_both: false },
    });
    expect(parsed?.live.map((r) => r.rule_id)).toEqual(["cr_old"]);
    expect(parsed?.canKeepBoth).toBe(false);
    expect(ruleConflict({ ok: false, error: "x", detail: { code: "rule_not_found" } })).toBeNull();
  });
});

describe("PagesChoice", () => {
  it("names the pages and asks before leaving them out", () => {
    const sentence =
      "Pages 2–4 of mixed.pdf have no text we can read; they look scanned. Rules on those pages would be left out. Upload a PDF with selectable text, or confirm that they are left out.";
    const out = renderToStaticMarkup(
      createElement(PagesChoice, { sentence, busy: false, onLeaveOut: () => undefined, onClose: () => undefined }),
    );
    expect(out).toContain("Pages 2–4 of mixed.pdf have no text we can read");
    expect(out).toContain("Leave out these pages and upload the rest");
    expect(out).toContain("Cancel, upload nothing");
    expect(
      pagesWithoutText({ ok: false, error: sentence, detail: { code: "document_pages_without_text", pages: [2, 3, 4] } }),
    ).toEqual([2, 3, 4]);
  });
});

describe("ReplacesPicker", () => {
  it("asks whether the file replaces an earlier one", () => {
    const out = renderToStaticMarkup(
      createElement(ReplacesPicker, {
        files: [{ doc_id: "rd_1", file: "policy.docx", version: 1 }],
        value: "",
        disabled: false,
        onChange: () => undefined,
      }),
    );
    expect(out).toContain("Does this file replace an earlier one?");
    expect(out).toContain("No, it is a new file");
    expect(out).toContain("Yes, it replaces policy.docx (version 1)");
  });

  it("is not shown before any file exists", () => {
    const out = renderToStaticMarkup(
      createElement(ReplacesPicker, { files: [], value: "", disabled: false, onChange: () => undefined }),
    );
    expect(out).toBe("");
  });
});

describe("RuleRow context and dates", () => {
  it("shows the passages around the rule before it is approved", () => {
    const out = renderToStaticMarkup(
      createElement(RuleRow, {
        rule: rule({ before: "Sales policy", after: "Credit limits: Retail RM 5,000" }),
        busy: false,
        canChange: true,
        onApprove: () => undefined,
        onWithdraw: () => undefined,
        onRevise: () => undefined,
      }),
    );
    expect(out).toContain("Before: Sales policy");
    expect(out).toContain("After: Credit limits: Retail RM 5,000");
  });

  it("says from when a rule counts", () => {
    expect(laterWords({ starts_at: "2027-01-05T00:00:00+00:00" })).toBe("Counts from 5 January 2027");
    expect(laterWords({ ends_at: "2027-01-05T00:00:00+00:00" })).toBe("Stops counting on 5 January 2027");
    expect(laterWords({})).toBe("");
  });
});

describe("RuleCitation not used", () => {
  it("says which named rule the query did not apply", () => {
    const out = renderToStaticMarkup(
      createElement(RuleCitation, {
        envelope: {
          rules: [],
          rules_note: "No approved company rule was used for this answer.",
          rules_not_used: [
            {
              rule_id: "cr_1",
              file: "handbook.docx",
              location: "paragraph 2",
              quote: "Refunded orders do not count as sales.",
              doc_id: "rd_1",
              passage: 1,
              href: "/v1/studio/rules/documents/rd_1/file?space_id=sp",
            },
          ],
        },
        spaceId: "sp",
      }),
    );
    expect(out).toContain(
      "Not used in this answer: “Refunded orders do not count as sales.” (handbook.docx, paragraph 2)",
    );
    expect(out).not.toContain("rule-citation-open");
  });
});
