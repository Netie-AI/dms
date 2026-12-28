import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { AccessCard } from "@/components/AccessCard";
import { AnswerMessage } from "@/components/AnswerMessage";
import { AppProvider } from "@/context/AppContext";
import { ChatTurn } from "@/components/studio/ChatTurn";
import { ClarifyCard } from "@/components/studio/ClarifyCard";
import {
  namedAbstainReason,
  readAccess,
  readClarify,
  serverSpaceIds,
  switchableSpaces,
} from "@/components/studio/abstainReason";
import { choiceNote, ONE_CHOICE_NOTE, plainShownReason } from "@/lib/reasonCopy";
import type { AnswerEnvelope, ClarifyBlock } from "@/lib/types";

const BLOCK: ClarifyBlock = {
  clarify_id: "c1",
  question: "Which reading?",
  readings: [
    { reading_id: "r_month", label: "Revenue by month" },
    { reading_id: "r_country", label: "Revenue by country" },
  ],
};

function base(over: Partial<AnswerEnvelope> = {}): AnswerEnvelope {
  return {
    answer_id: "ans_1",
    text: "No figure.",
    values: [],
    badge: "ABSTAIN",
    abstained: true,
    assumptions: [],
    as_of: "2026-11-27T00:00:00Z",
    contributing_sources: [],
    ...over,
  };
}

function message(envelope: AnswerEnvelope): string {
  return renderToStaticMarkup(
    createElement(
      MemoryRouter,
      null,
      createElement(AppProvider, null, createElement(AnswerMessage, { envelope, question: "How are sales" })),
    ),
  );
}

describe("ClarifyCard", () => {
  it("renders the question and one button per reading", () => {
    const html = renderToStaticMarkup(
      createElement(ClarifyCard, { block: BLOCK, onPick: () => undefined }),
    );
    expect(html).toContain('data-testid="clarify-card"');
    expect(html).toContain('role="region"');
    expect(html).toContain("Which reading?");
    expect(html).toContain(">Revenue by month<");
    expect(html).toContain(">Revenue by country<");
    expect(html).toContain('data-testid="clarify-reading-r_month"');
    expect(html).toContain('type="button"');
    expect(html.match(/<button/g)).toHaveLength(2);
    expect(html).not.toContain("clarify-progress");
  });

  it("renders 2 to 4 choice buttons with the column and a progress track", () => {
    const readings = [
      { reading_id: "r1", label: "Ranked by sales value", kind: "reading" as const, uses: "sales.amount" },
      { reading_id: "r2", label: "Ranked by quantity", kind: "reading" as const, uses: "sales.qty" },
      { reading_id: "c1", label: "Add a connector or upload data", kind: "connect" as const },
      { reading_id: "d1", label: "Give me the number or the definition", kind: "define" as const },
    ];
    const block: ClarifyBlock = { ...BLOCK, readings };
    expect(readClarify({ clarify: block })?.readings).toHaveLength(4);
    expect(readClarify({ clarify: { ...BLOCK, readings: readings.slice(0, 1) } })).toBeNull();
    const html = renderToStaticMarkup(
      createElement(ClarifyCard, { block, busy: true, onPick: () => undefined }),
    );
    expect(html).toContain('data-testid="clarify-uses-r1"');
    expect(html).toContain("sales.amount");
    expect(html).toContain('data-testid="clarify-progress-r1"');
    expect(html).toContain("choice-progress");
    expect(html).toContain('aria-busy="true"');
    expect(html.match(/<button/g)).toHaveLength(4);
  });

  it("does not render a card for 0 or 4 readings", () => {
    expect(readClarify({ clarify: { ...BLOCK, readings: [] } })).toBeNull();
    expect(
      readClarify({
        clarify: {
          ...BLOCK,
          readings: [
            ...BLOCK.readings,
            { reading_id: "r3", label: "Third" },
            { reading_id: "r4", label: "Fourth" },
          ],
        },
      }),
    ).toBeNull();
    const html = message(base({ clarify: { ...BLOCK, readings: [] } }));
    expect(html).not.toContain("clarify-card");
  });
});

describe("AccessCard", () => {
  const access = {
    table: "orders",
    granted_in_spaces: [{ id: "sp_ops", name: "Warehouse Ops" }],
    can_request: true,
  };

  it("names the space and both buttons when the route exists", () => {
    const html = renderToStaticMarkup(
      createElement(AccessCard, {
        access,
        serverSpaceIds: ["sp_ops"],
        onSwitch: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="access-card"');
    expect(html).toContain("orders");
    expect(html).toContain("Warehouse Ops");
    expect(html).toContain(">Switch to that Space<");
    expect(html).toContain(">Ask the steward for access<");
    expect(html).toContain("min-h-[44px]");
  });

  it("hides Ask the steward when the route is not available", () => {
    const off = renderToStaticMarkup(
      createElement(AccessCard, {
        access: { ...access, can_request: false },
        serverSpaceIds: ["sp_ops"],
        onSwitch: () => undefined,
      }),
    );
    expect(off).toContain(">Switch to that Space<");
    expect(off).not.toContain("Ask the steward for access");
    const missing = renderToStaticMarkup(
      createElement(AccessCard, { access, onSwitch: () => undefined, initialRouteMissing: true }),
    );
    expect(missing).not.toContain("Ask the steward for access");
    expect(readAccess({ access_needed: { ...access, can_request: "yes" } })?.can_request).toBe(false);
  });

  it("does not offer Switch for a Space the server list does not include", () => {
    const granted = [
      { id: "sp_ops", name: "Warehouse Ops" },
      { id: "sp_secret", name: "Other Ledger" },
    ];
    const clientOnly = [{ id: "sp_secret", name: "Other Ledger" }];
    expect(serverSpaceIds(clientOnly, false)).toEqual([]);
    expect(switchableSpaces(granted, serverSpaceIds(clientOnly, false))).toEqual([]);
    expect(switchableSpaces(granted, ["sp_ops"]).map((s) => s.id)).toEqual(["sp_ops"]);
    const html = renderToStaticMarkup(
      createElement(AccessCard, {
        access: { ...access, granted_in_spaces: granted },
        serverSpaceIds: ["sp_ops"],
        onSwitch: () => undefined,
      }),
    );
    expect(html).toContain('data-testid="access-switch-sp_ops"');
    expect(html).not.toContain("access-switch-sp_secret");
    expect(html).not.toContain("Switch to that Space, Other Ledger");
    const noServer = renderToStaticMarkup(
      createElement(AccessCard, {
        access: { ...access, granted_in_spaces: granted },
        onSwitch: () => undefined,
      }),
    );
    expect(noServer).not.toContain("access-switch-");
  });
});

describe("AccessCard grant ask-back (UX-GRANT-DATA-01)", () => {
  const candidate = {
    id: "sales.amount",
    kind: "column",
    name: "amount",
    table: "sales",
    column: "amount",
    source: "erp",
    granted: false,
    can_grant: true,
  };
  const grant = {
    table: "sales",
    granted_in_spaces: [],
    can_request: false,
    kind: "grant",
    column: "amount",
    source: "erp",
    formula: "SUM(sales.amount)",
    sql_preview: "SELECT SUM(sales.amount) AS value FROM sales",
    candidates: [candidate],
    token: "gakexample",
  };

  it("reads an empty Space list only when the block carries a token and candidates", () => {
    expect(readAccess({ access_needed: { ...grant, token: undefined } })).toBeNull();
    expect(readAccess({ access_needed: { ...grant, candidates: [] } })).toBeNull();
    expect(
      readAccess({ access_needed: { ...grant, candidates: [candidate, candidate] } }),
    ).toBeNull();
    const four = ["a", "b", "c", "d"].map((id) => ({ ...candidate, id }));
    expect(readAccess({ access_needed: { ...grant, candidates: four } })).toBeNull();
    const read = readAccess({ access_needed: grant });
    expect(read?.token).toBe("gakexample");
    expect(read?.candidates?.[0]).toEqual(candidate);
    expect(read?.granted_in_spaces).toEqual([]);
  });

  it("never offers a grant on a shared candidate", () => {
    const read = readAccess({
      access_needed: { ...grant, candidates: [{ ...candidate, granted: true, can_grant: true }] },
    });
    expect(read?.candidates?.[0]?.can_grant).toBe(false);
  });

  it("lists the candidate with steward allow, the unrun formula, and no figure", () => {
    const read = readAccess({ access_needed: grant });
    expect(read).not.toBeNull();
    const html = renderToStaticMarkup(
      createElement(AccessCard, { access: read!, onSwitch: () => undefined }),
    );
    expect(html).toContain('data-testid="access-card"');
    expect(html).toContain("sales.amount from erp is not shared with this Space.");
    expect(html).toContain('data-testid="access-allow-sales.amount"');
    expect(html).toContain(">Steward: allow access<");
    expect(html).toContain("Proposed formula, not run");
    expect(html).toContain('data-testid="access-define"');
    expect(html).not.toContain("access-switch-");
    expect(html).not.toContain("Ask the steward for access");
    const visible = html.replace(/<[^>]*>/g, " ");
    expect(visible).not.toMatch(/[0-9]/);
  });

  it("keeps the plain access card byte-identical when the grant fields are absent", () => {
    const access = {
      table: "orders",
      granted_in_spaces: [{ id: "sp_ops", name: "Warehouse Ops" }],
      can_request: true,
    };
    const plain = renderToStaticMarkup(
      createElement(AccessCard, { access, serverSpaceIds: ["sp_ops"], onSwitch: () => undefined }),
    );
    const read = readAccess({ access_needed: { ...access, candidates: [candidate] } });
    expect(read?.token).toBeUndefined();
    const again = renderToStaticMarkup(
      createElement(AccessCard, { access: read!, serverSpaceIds: ["sp_ops"], onSwitch: () => undefined }),
    );
    expect(again).toBe(plain);
    expect(plain).not.toContain("access-grant-askback");
  });
});

describe("Chat and Studio flag off", () => {
  it("AnswerMessage markup matches when the fields are absent", () => {
    const plain = message(base());
    const nulled = message(base({ clarify: null, access_needed: null }));
    expect(nulled).toBe(plain);
    expect(plain).not.toContain("clarify-card");
    expect(plain).not.toContain("access-card");
  });

  it("shows the readings on the chat answer when the envelope has them", () => {
    const html = message(base({ clarify: BLOCK }));
    expect(html).toContain('data-testid="clarify-reading-r_month"');
    expect(html).toContain("Which reading?");
    expect(namedAbstainReason(base({ clarify: BLOCK }))).toBe("Which reading?");
    expect(namedAbstainReason(base({ text: "first line" }))).toBe("first line");
  });

  it("Studio ask renders no card until an envelope carries one", () => {
    const html = renderToStaticMarkup(
      createElement(
        MemoryRouter,
        null,
        createElement(AppProvider, null, createElement(ChatTurn, { spaceId: "sp" })),
      ),
    );
    expect(html).toContain('data-testid="studio-chat-turn"');
    expect(html).not.toContain("clarify-card");
    expect(html).not.toContain("access-card");
    expect(html).not.toContain("Ask the steward for access");
  });
});

describe("NO-DEAD-END-01: the words on a card that asks", () => {
  const card = (readings: ClarifyBlock["readings"]) =>
    base({
      text: "Too much by which measure?",
      abstain_reason: "two_readings",
      assumptions: ["two_readings"],
      clarify: { ...BLOCK, question: "Too much by which measure?", readings },
    });
  it("heads the card 'Which do you mean?' and badges it 'one question first'", () => {
    const html = message(card(BLOCK.readings));
    expect(html).toContain("Which do you mean?");
    expect(html).not.toContain(">Clarify<");
    expect(html).toContain("one question first");
    expect(html).not.toContain("no answer — on purpose");
  });
  it("says 'until you choose' of one choice when one is left", () => {
    expect(choiceNote(plainShownReason("two_readings"), 2)).toContain("Two readings");
    expect(choiceNote(plainShownReason("two_readings"), 1)).toBe(ONE_CHOICE_NOTE);
    const one = message(card(BLOCK.readings.slice(0, 1)));
    expect(one).not.toContain("Two readings of this question both fit");
  });
  it("keeps 'no answer — on purpose' on a refusal that asks nothing", () => {
    expect(message(base())).toContain("no answer — on purpose");
  });
  it("says it found no safe way, not that no query was produced", () => {
    expect(plainShownReason("no_sql")).toBe("I found no safe way to work this out, so no figure was given.");
  });
});
