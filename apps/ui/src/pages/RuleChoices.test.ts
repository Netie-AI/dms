import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RuleCitation } from "@/components/studio/RuleCitation";
import {
  approveWithChoice,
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
  // The steward sees cr_old. cr_credit was compared too and does not disagree, so it is not shown.
  shown: ["cr_old"],
  compared: ["cr_credit", "cr_old"],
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

  it("shows exactly the approved rules the choice will act on", () => {
    const shown = conflict(true);
    const out = conflictHtml(true);
    expect(out.split("The approved rule now").length - 1).toBe(shown.shown.length);
    expect(shown.live.map((r) => r.rule_id)).toEqual(shown.shown);
    // A rule only compared, not in conflict, is not put in front of the steward.
    expect(shown.compared).toContain("cr_credit");
    expect(out).not.toContain("cr_credit");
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

  it("keeps which rules were shown and compared, and sends them back with the choice", async () => {
    const parsed = ruleConflict({
      ok: false,
      error: "Choose which one counts.",
      status: 409,
      detail: {
        code: "rule_conflict",
        new: rule(),
        live: [rule({ rule_id: "cr_old" })],
        can_keep_both: false,
        shown: ["cr_old"],
        compared: ["cr_credit", "cr_old"],
      },
    });
    expect(parsed?.shown).toEqual(["cr_old"]);
    expect(parsed?.compared).toEqual(["cr_credit", "cr_old"]);

    const sent: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        sent.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify(rule({ status: "approved" })), { status: 200 });
      }),
    );
    const res = await approveWithChoice("cr_new", "use_new", "2027-01-05", parsed!);
    expect(res.ok).toBe(true);
    expect(sent).toEqual([
      { resolve: "use_new", starts: "2027-01-05", shown: ["cr_old"], compared: ["cr_credit", "cr_old"] },
    ]);
  });

  it("an older 409 without the lists counts the rules it shows as shown", () => {
    const parsed = ruleConflict({
      ok: false,
      error: "Choose which one counts.",
      status: 409,
      detail: { code: "rule_conflict", new: rule(), live: [rule({ rule_id: "cr_old" })], can_keep_both: false },
    });
    expect(parsed?.shown).toEqual(["cr_old"]);
    expect(parsed?.compared).toEqual([]);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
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
