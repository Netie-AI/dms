import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { askRequestBody } from "@/lib/api";
import {
  answerRuleLine,
  leftOut,
  localToday,
  NO_RULE_LINE,
  shortQuote,
  shownRules,
  type ProposedRule,
  type RuleCitationItem,
} from "@/lib/companyRules";
import { ConflictChoice } from "@/pages/RuleChoices";
import { RuleRow } from "@/pages/RulesPage";
import { RuleUsedLine, RulesLeftOut } from "./RuleCitation";

const cite = (over: Partial<RuleCitationItem> = {}): RuleCitationItem => ({
  rule_id: "cr_1",
  file: "handbook.docx",
  location: "section “Sales”, paragraph 2",
  quote: "Refunded orders do not count as sales.",
  doc_id: "rd_1",
  passage: 1,
  page: null,
  section: "Sales",
  href: "/v1/studio/rules/documents/rd_1/file?space_id=sp",
  ...over,
});

const line = (env: Record<string, unknown>, initialOpen = false) =>
  renderToStaticMarkup(createElement(RuleUsedLine, { envelope: env, spaceId: "sp", initialOpen }));

describe("the rule line under the figure", () => {
  it("names the rule used with its short text, file and place", () => {
    expect(answerRuleLine({ rules: [cite()] })?.text).toBe(
      "Company rule used: Refunded orders do not count as sales., handbook.docx, section “Sales”, paragraph 2",
    );
    const out = line({ rules: [cite()] });
    expect(out).toContain('data-testid="answer-rule-line"');
    expect(out).toContain('aria-expanded="false"');
    expect(out).not.toContain("answer-rule-line-full");
  });

  it("opens to the full text of the rule", () => {
    const long = "Orders 2026010001 to 2026019999 do not count as sales, ".repeat(4).trim();
    const out = line({ rules: [cite({ quote: long })] }, true);
    expect(out).toContain('aria-expanded="true"');
    expect(out).toContain(long);
    expect(answerRuleLine({ rules: [cite({ quote: long })] })?.text).toContain(shortQuote(long));
    expect(shortQuote(long).endsWith("…")).toBe(true);
  });

  it("says no approved company rule was used when none was", () => {
    const env = { rules: [], rules_note: "No approved company rule was used for this answer." };
    expect(answerRuleLine(env)?.text).toBe(NO_RULE_LINE);
    expect(line(env)).toContain("No approved company rule was used.");
  });

  it("never says used for a rule that was sent and not proven", () => {
    const env = { rules: [], rules_unproven: [cite()], rules_note: "A company rule was sent" };
    const got = answerRuleLine(env);
    expect(got?.kind).toBe("unproven");
    expect(got?.text.startsWith("Company rule sent, not proven to be used: ")).toBe(true);
    expect(got?.text).not.toContain("Company rule used");
  });

  it("keeps Chinese and Malay rule text as written", () => {
    for (const quote of ["退款订单不计入销售额。", "Pesanan yang dipulangkan tidak dikira sebagai jualan."]) {
      expect(line({ rules: [cite({ quote })] }, true)).toContain(quote);
    }
  });

  it("wraps at 390 px and keeps 44 px controls on a phone", () => {
    const out = line({ rules: [cite()] });
    expect(out).toContain("break-words");
    expect(out).toContain("min-h-11");
    expect(out).toContain("sm:min-h-0");
  });

  it("renders nothing when the flag is off or there is no figure", () => {
    expect(line({ text: "Sales were 1370." })).toBe("");
    expect(line({ abstained: true, rules: [cite()] })).toBe("");
  });
});

describe("rules left out of the ask", () => {
  const env = {
    rules_left_out: {
      count: 2,
      message: "2 approved rules were not looked at for this answer.",
      rules: [
        { rule_id: "cr_9", file: "many.docx", location: "paragraph 14", short: "Orders 2026010001 to 2026019999 do not count." },
        { rule_id: "cr_8", file: "many.docx", location: "paragraph 13", short: "Branch 12 counts." },
      ],
    },
  };

  it("says how many above the figure, and lets the person name one", () => {
    expect(leftOut(env)?.message).toBe("2 approved rules were not looked at for this answer.");
    const out = renderToStaticMarkup(
      createElement(RulesLeftOut, { envelope: env, onName: () => undefined, initialOpen: true }),
    );
    expect(out).toContain("2 approved rules were not looked at for this answer.");
    expect(out).toContain("Name a rule for this question");
    expect(out).toContain('data-rule-id="cr_9"');
  });

  it("sends the named rule with the next ask only", () => {
    expect(askRequestBody({ question: "What were total sales?", rule_ids: ["cr_9"] }).rule_ids).toEqual(["cr_9"]);
    expect("rule_ids" in askRequestBody({ question: "What were total sales?" })).toBe(false);
  });

  it("is absent when every rule was looked at", () => {
    expect(leftOut({})).toBeNull();
    expect(renderToStaticMarkup(createElement(RulesLeftOut, { envelope: {} }))).toBe("");
  });
});

const proposed = (over: Partial<ProposedRule> = {}): ProposedRule =>
  ({ ...cite(), status: "approved", version: 1, ...over }) as ProposedRule;

describe("the rules page", () => {
  it("shows an error from the choice inside the dialog", () => {
    const out = renderToStaticMarkup(
      createElement(ConflictChoice, {
        conflict: { message: "Choose", newRule: proposed({ status: "proposed" }), live: [proposed()], canKeepBoth: true } as never,
        busy: false,
        onChoose: () => undefined,
        onClose: () => undefined,
        error: "The approved rules changed while you were choosing. Look at them again and choose.",
      }),
    );
    const dialog = out.slice(out.indexOf('role="dialog"'));
    expect(dialog).toContain('data-testid="rule-conflict-error"');
    expect(dialog).toContain("The approved rules changed while you were choosing.");
  });

  it("starts the date at the company's today, not the UTC day", () => {
    const out = renderToStaticMarkup(
      createElement(ConflictChoice, {
        conflict: { message: "Choose", newRule: proposed({ status: "proposed" }), live: [proposed()], canKeepBoth: true } as never,
        busy: false,
        onChoose: () => undefined,
        onClose: () => undefined,
        today: "2027-03-02",
      }),
    );
    expect(out).toContain('value="2027-03-02"');
    expect(out).toContain('min="2027-03-02"');
    expect(out).toContain("Use the new rule from today");
    // 23:30 local on 1 March is 1 March here, whatever the UTC day is.
    expect(localToday(new Date(2027, 2, 1, 23, 30))).toBe("2027-03-01");
  });

  it("asks once before Withdraw acts", () => {
    const props = {
      rule: proposed(),
      busy: false,
      canChange: true,
      onApprove: () => undefined,
      onWithdraw: () => undefined,
      onRevise: () => undefined,
    };
    const first = renderToStaticMarkup(createElement(RuleRow, props));
    expect(first).toContain('data-testid="rule-withdraw"');
    expect(first).not.toContain("rule-withdraw-yes");
    const asked = renderToStaticMarkup(createElement(RuleRow, { ...props, initialConfirming: true }));
    expect(asked).toContain("Withdraw this rule? Answers stop using it now.");
    expect(asked).toContain('data-testid="rule-withdraw-yes"');
    expect(asked).toContain('data-testid="rule-withdraw-no"');
  });

  it("filters by file and by waiting", () => {
    const rules = [
      proposed({ rule_id: "a", doc_id: "new", status: "proposed" }),
      proposed({ rule_id: "b", doc_id: "old" }),
      proposed({ rule_id: "c", doc_id: "old", disputed_with: ["d"] }),
    ];
    expect(shownRules(rules, "old", false).map((r) => r.rule_id)).toEqual(["b", "c"]);
    expect(shownRules(rules, "", true).map((r) => r.rule_id)).toEqual(["a", "c"]);
    expect(shownRules(rules, "", false).map((r) => r.rule_id)).toEqual(["a", "b", "c"]);
  });

  it("says a disputed rule waits for the steward", () => {
    const out = renderToStaticMarkup(
      createElement(RuleRow, {
        rule: proposed({ disputed_with: ["cr_2"] }),
        busy: false,
        canChange: true,
        onApprove: () => undefined,
        onWithdraw: () => undefined,
        onRevise: () => undefined,
      }),
    );
    expect(out).toContain('data-testid="rule-disputed"');
  });
});
