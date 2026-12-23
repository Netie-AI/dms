import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { NotConfirmedCard, OntologyUsedNote } from "@/components/onto/OntologyAnswer";
import { OntologyReview, ReviewList } from "@/components/onto/OntologyReview";
import { propertyName, ruleFrom, RunList } from "@/components/onto/OntologyThings";
import {
  changeSteps,
  confirmTogether,
  refusalText,
  reviewBody,
  type NotConfirmed,
  type OntoRun,
  type ReviewBody,
  type ReviewItem,
} from "@/lib/ontoReview";

const item = (over: Partial<ReviewItem>): ReviewItem => ({
  item_id: "1",
  kind: "object",
  status: "proposed",
  title: "Order",
  description: "",
  from_model: false,
  fits: true,
  says: "Each row of Orders is one Order, told apart by order_no.",
  evidence: ["60 rows, each with its own order_no. None blank, none twice."],
  example: "Order 5000",
  warning: "",
  ...over,
});
const body = (items: ReviewItem[]): ReviewBody => ({
  space_id: "s",
  waiting: items.filter((i) => i.status === "proposed").length,
  confirmed: items.filter((i) => i.status === "approved").length,
  items,
  tables_without_object: [],
  actions: false,
});
const nothing = () => undefined;
const page = (items: ReviewItem[]) =>
  renderToStaticMarkup(
    createElement(ReviewList, {
      body: body(items),
      busy: "",
      note: "",
      problem: null,
      onReload: async () => undefined,
      onPropose: nothing,
      onConfirmAll: nothing,
      onDecide: nothing,
      onWrite: nothing,
    }),
  );
const inRouter = (node: ReturnType<typeof createElement>) =>
  renderToStaticMarkup(createElement(MemoryRouter, null, node));

describe("review page", () => {
  it("draws nothing until the server says it is on", () => {
    expect(renderToStaticMarkup(createElement(OntologyReview, { spaceId: "s" }))).toBe("");
  });
  it("takes a body that is not a review as switched off", () => {
    expect(reviewBody({ ok: false, reason: "empty_store", object_types: [] })).toBeNull();
    expect(reviewBody(null)).toBeNull();
    expect(reviewBody(body([]))).not.toBeNull();
  });
  it("shows what was checked, in words, with a way to confirm, rename and refuse", () => {
    const html = page([item({})]);
    for (const text of ["None blank, none twice", "Example: Order 5000.", "Confirm", "Rename", "Refuse"])
      expect(html).toContain(text);
  });
  it("calls a link by its two ends", () => {
    const link = { kind: "link" as const, from: "Order", to: "Customer", on: "customer_id" };
    expect(page([item({ ...link, title: "customer_id" })])).toContain(">Order to Customer<");
    expect(page([item({ ...link, title: "placed by" })])).toContain(">Order to Customer: placed by<");
  });
  it("cannot confirm what does not fit", () => {
    const html = page([item({ fits: false })]);
    expect(html).toContain("does not fit");
    expect(html).toMatch(/disabled=""[^>]*>Confirm</);
  });
  it("never confirms a figure or a doubtful link in one press", () => {
    const got = confirmTogether([
      item({ item_id: "l", kind: "link" }),
      item({ item_id: "m", kind: "measure" }),
      item({ item_id: "w", kind: "link", warning: "may fit by chance" }),
      item({ item_id: "x", fits: false }),
      item({ item_id: "a", status: "approved" }),
      item({ item_id: "o" }),
    ]);
    expect(got.map((i) => i.item_id)).toEqual(["o", "l"]);
  });
});

describe("under an answer", () => {
  const need: NotConfirmed = {
    reason: "no_declared_measure",
    kind: "measure",
    words: "profit",
    from: "",
    to: "",
    can_propose: true,
    waiting: false,
  };
  it("offers to propose what is not confirmed", () => {
    const html = (n?: NotConfirmed) =>
      inRouter(createElement(NotConfirmedCard, { need: n, spaceId: "s" }));
    expect(html(need)).toContain("Propose it");
    expect(html({ ...need, waiting: true })).toContain("A proposal for this is waiting");
    expect(html({ ...need, can_propose: false })).toBe("");
    expect(html(undefined)).toBe("");
  });
  it("names the measure and the link, and is absent without them", () => {
    const used = {
      objects: [{ title: "Order" }],
      links: [{ from: "Order", to: "Customer", on: "customer_id", title: "placed by" }],
      measures: [
        { title: "sales", description: "cancelled left out.", formula: "SUM(x)", counted_on: "Order", latest: "" },
      ],
    };
    const html = inRouter(createElement(OntologyUsedNote, { used }));
    for (const text of ["sales", "cancelled left out", "Order to Customer", "customer_id"])
      expect(html).toContain(text);
    expect(inRouter(createElement(OntologyUsedNote, {}))).toBe("");
  });
});

describe("changing a thing", () => {
  const thing = { key: { item_id: "3" }, source: {}, own: { level: 5, about: '{"no":"1"}' } };
  const props = [
    { name: "level", type: "number" as const },
    { name: "note", type: "text" as const },
    { name: "about", type: "link" as const, to: "Task" },
  ];
  it("sends only what differs", () => {
    const same = { level: "5", note: "", about: "1" };
    expect(changeSteps("Item", thing, same, props, { Task: ["no"] })).toEqual([]);
    expect(changeSteps("Item", thing, { level: "", note: "a", about: "2" }, props, { Task: ["no"] })).toEqual([
      { action: "change", type: "Item", key: { item_id: "3" }, set: { level: null, note: "a" } },
      { action: "unlink", type: "Item", key: { item_id: "3" }, link: "about" },
      { action: "link", type: "Item", key: { item_id: "3" }, link: "about", to: { no: "2" } },
    ]);
  });
  it("writes a rule that a blank value does not trip", () => {
    expect(propertyName("Our reorder level!")).toBe("our_reorder_level");
    const rule = ruleFrom("level", ">", "shelf", "Above the shelf.", props, ["above_the_shelf"]);
    expect(rule.name).toBe("above_the_shelf_2");
    expect(rule.block_when).toEqual([
      { left: { property: "level" }, op: "is not empty" },
      { left: { property: "level" }, op: ">", right: { property: "shelf" } },
    ]);
  });
  it("shows before and after, and one undo", () => {
    const run = (over: Partial<OntoRun>): OntoRun => ({
      id: "r",
      status: "waiting",
      changes: [
        {
          type: "i",
          title: "Item",
          key: { item_id: "3" },
          before: { level: 5 },
          after: { level: 7 },
          fields: [{ name: "level", before: 5, after: 7 }],
        },
      ],
      created_at: "",
      decided_at: "",
      reason_text: "",
      approval_ref: "",
      undo_of: "",
      undone_by: "",
      ...over,
    });
    const html = (r: OntoRun) =>
      renderToStaticMarkup(
        createElement(RunList, { runs: [r], onApply: nothing, onDecline: nothing, onUndo: nothing }),
      );
    expect(html(run({}))).toMatch(/Nothing is changed yet[\s\S]*>5<[\s\S]*>7</);
    expect(html(run({ status: "applied" }))).toContain(">Undo<");
    expect(html(run({ status: "applied", undone_by: "x" }))).not.toContain(">Undo<");
  });
  it("speaks in the server's sentence, never a code", () => {
    expect(refusalText('{"detail":{"code":"rule:x","message":"Too high."}}')).toBe("Too high.");
    expect(refusalText("<html>502</html>")).toBe("That did not work, and nothing was changed.");
  });
});
