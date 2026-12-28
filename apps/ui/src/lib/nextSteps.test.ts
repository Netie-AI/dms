import { describe, expect, it } from "vitest";
import type { MapTable } from "./contextLens";
import { askInstead, crewLink, followUps, OWN_STEPS, pickFailed, starters } from "./nextSteps";
import type { AnswerEnvelope } from "./types";

const table = (label: string, columns: string[], rows = 10): MapTable => ({
  name: `bronze.${label}`,
  label,
  rows,
  columns: columns.map((name) => ({ name, type: "VARCHAR", key: false })),
  definitions: false,
});
const answer = (rows: Record<string, unknown>[], text = "x") => ({ rows, text, as_of: "2026-12-26" }) as AnswerEnvelope;

describe("what a new chat offers", () => {
  it("asks business questions of business tables only", () => {
    const got = starters([table("invoices", ["customer", "due_on", "issued_on", "total"]), table("stock", ["product", "qty", "reorder_level"])]);
    expect(got.map((s) => s.topic)).toEqual(expect.arrayContaining(["Money owed", "Sales", "Stock"]));
    expect(got.map((s) => s.topic)).not.toContain("Suppliers");
  });
  it("names the tables it cannot place, largest first", () => {
    const got = starters([table("family", ["rfam_acc"], 5), table("genome", ["upid"], 900)]);
    expect(got.map((s) => s.topic)).toEqual(["genome", "family"]);
  });
  it("offers nothing without tables", () => expect(starters([])).toEqual([]));
});

describe("what follows an answer", () => {
  it("names the first customer of the rows and asks what was not asked", () => {
    const rows = [{ customer: "Beta", sales: 5 }, { customer: "Alpha", sales: "9.5" }];
    expect(followUps("Top customers?", answer(rows))[0]).toBe("Show Alpha month by month");
    expect(followUps("Who owes us the most?", answer(rows))[0]).toBe("Which invoices has Alpha not paid?");
  });
  it("asks about the highest month, in the language of the question", () => {
    const rows = [{ month: "2026-01", sales: 5 }, { month: "2026-02", sales: 9 }];
    expect(followUps("Sales by month", answer(rows))[0]).toBe("What drove 2026-02, the highest one?");
    expect(followUps("每个月的销售额", answer(rows))[0]).toBe("为什么 2026-02 最高？");
  });
  it("offers nothing for an answer with no rows", () => expect(followUps("?", answer([]))).toEqual([]));
  it("hands Crew the words and a way back, never a command that runs", () => {
    const link = crewLink("https://crew.example", "Who & how?", answer([], "Beta owes RM 5"));
    expect(link.startsWith("https://crew.example/app#/jobs?new=")).toBe(true);
    expect(decodeURIComponent(link)).toContain("ask me before anything goes out");
    expect(link.endsWith("&from=dms")).toBe(true);
  });
});

describe("NO-DEAD-END-01: what follows a refusal", () => {
  const offered = starters([table("lots", ["code"], 40), table("machines", ["code"], 30), table("shifts", ["code"], 20), table("orders", ["code"], 10)]);
  const refusal = (over: Partial<AnswerEnvelope> = {}) =>
    ({ text: "I could not find an answer I can stand behind, so I did not give a figure. Try asking again in other words.", badge: "ABSTAIN", abstained: true, ...over }) as AnswerEnvelope;
  it("offers up to three questions of this Space, never the one refused", () => {
    expect(askInstead(refusal(), "  what is in LOTS, and what stands out? ", offered)).toEqual([
      "What is in machines, and what stands out?",
      "What is in shifts, and what stands out?",
      "What is in orders, and what stands out?",
    ]);
  });
  it("offers nothing without tables", () => expect(askInstead(refusal(), "x", [])).toEqual([]));
  it("keeps a refusal with its own next step alone", () => {
    for (const step of OWN_STEPS) expect(askInstead(refusal({ text: `No figure. ${step}` }), "x", offered)).toEqual([]);
  });
  it("offers nothing under a refusal for rights, Access denied included", () => {
    const denied = refusal({ text: "Access denied: you may not query this source.", abstain_reason: "source_permission_denied" });
    expect(askInstead(denied, "x", offered)).toEqual([]);
    expect(askInstead(refusal({ assumptions: ["ungranted"] } as Partial<AnswerEnvelope>), "x", offered)).toEqual([]);
  });
  it("never offers a question this chat already had refused", () => {
    const before = ["What is in machines, and what stands out?", "what is in LOTS, and what stands out?"];
    expect(askInstead(refusal(), before, offered)).toEqual([
      "What is in shifts, and what stands out?",
      "What is in orders, and what stands out?",
    ]);
  });
  it("knows a pick that did not work out", () => {
    expect(pickFailed(refusal({ assumptions: ["two_readings", "pick_refused"] } as Partial<AnswerEnvelope>))).toBe(true);
    expect(pickFailed(refusal({ assumptions: ["two_readings"] } as Partial<AnswerEnvelope>))).toBe(false);
  });
  it("adds nothing beside a confirm card or offered chips", () => {
    expect(askInstead(refusal({ reconfirm: { suggested_question: "Sales by month" } } as Partial<AnswerEnvelope>), "x", offered)).toEqual([]);
    expect(askInstead(refusal({ suggestions: ["Yes — exclude returns", "No — show top 5 without excluding"] }), "x", offered)).toEqual([]);
  });
});
