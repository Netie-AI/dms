import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import type { AnswerEnvelope, BadgeKind, ContributingSource } from "@/lib/types";

/**
 * Crew issue #13 restyles the answer page. It may not make any doubt smaller. This test renders
 * the answer and the Sources panel for every badge, every kind of refusal, the "we could not check
 * this" notes and every kind of source, at desk and phone width, and compares what is on screen with
 * what the same envelopes showed before the restyle (answerKeep.before.json, written from the code
 * on main before the change with UPDATE_ANSWER_KEEP=1).
 *
 * Every text that was shown must still be shown, and a text that was in view (not inside a closed
 * <details> and not hidden) must still be in view. Every data-testid that was there must still be
 * there. New words may be added; none may go or be folded away.
 */

const state = vi.hoisted(() => ({ lg: true, envelope: null as unknown, sources: [] as unknown[] }));

vi.mock("@/lib/viewport", async (orig) => {
  const real = (await orig()) as Record<string, unknown>;
  return { ...real, useIsLg: () => state.lg, useIsNarrowPhone: () => false };
});

vi.mock("@/context/AppContext", async (orig) => {
  const real = (await orig()) as Record<string, unknown>;
  const known: Record<string, unknown> = {
    apiOnline: true,
    askMode: "live",
    sellProfile: false,
    spaces: [{ id: "s-ops", name: "Ops", source_count: 2, member_count: 1 }],
    spacesFromApi: true,
    activeSpaceId: "s-ops",
    activeSpace: { id: "s-ops", name: "Ops", source_count: 2, member_count: 1 },
    scopedSourceCount: 2,
    role: "steward",
    selectedValueId: null,
    sessionId: "sess-keep",
    messages: [],
    suggestions: ["What was revenue last month?", "Top 5 products by units"],
    askError: null,
    asking: false,
    askStages: [],
    askQueueDepth: 0,
    composerPaused: false,
    composerPauseReason: null,
    activity: null,
    groundedTables: [],
    groundedLabels: [],
    focusedSourceId: "src-sales",
    dockOpen: true,
    sheetOpen: true,
    navLgCollapsed: false,
    navDrawerOpen: false,
    productMode: "graphite",
    features: {},
  };
  const app = new Proxy(known, {
    get(target, key: string) {
      if (key === "latestAnswer") return state.envelope;
      if (key === "contributingSources") return state.sources;
      if (key in target) return target[key];
      return () => undefined;
    },
  });
  return { ...real, useApp: () => app, useSourcePanelOpen: () => true, useNavCollapsed: () => false };
});

const { AnswerMessage } = await import("@/components/AnswerMessage");
const { SourcePanel } = await import("@/components/SourcePanel");

const SOURCES: ContributingSource[] = [
  {
    ref_id: "src-sales",
    container: "sales.xlsx",
    member: "Sheet1",
    kind: "xlsx",
    row_count: 1200,
    contribution: 0.7,
    origin_uri: "s3://lake/sales.xlsx",
  },
  {
    ref_id: "src-orders",
    container: "erp.orders",
    kind: "sql",
    row_count: 340,
    contribution: 0.3,
    source_kind: "sql",
    extracted_at: "2026-12-20T08:00:00Z",
  },
  {
    ref_id: "src-policy",
    container: "returns-policy.pdf",
    kind: "pdf",
    row_count: 0,
    contribution: 0.1,
    snippet: "Returns are accepted within 30 days.",
    chunk_index: 2,
  },
];

function base(badge: BadgeKind, extra: Partial<AnswerEnvelope> = {}): AnswerEnvelope {
  const abstained = badge === "ABSTAIN";
  return {
    answer_id: `ans_${badge.toLowerCase()}`,
    text: abstained
      ? ""
      : "Revenue last month was RM 48,210.50 across 340 orders.\n\n- KL carried most of it\n- Refunds were small",
    values: abstained
      ? []
      : [
          { id: "v1", value: 48210.5, unit: "MYR", label: "Revenue" },
          { id: "v2", value: 340, label: "Orders" },
        ],
    badge,
    abstained,
    sql_used: abstained ? undefined : "SELECT SUM(amount) AS revenue, COUNT(*) AS orders FROM erp.orders",
    assumptions: abstained ? [] : ["Month is the calendar month", "Refunds are excluded"],
    as_of: "2026-12-24T00:00:00Z",
    contributing_sources: abstained ? [] : SOURCES,
    audit_id: `aud_${badge.toLowerCase()}`,
    drillthrough_token: abstained ? undefined : "dt-keep",
    ask_mode: "live",
    rows: abstained ? [] : [{ revenue: 48210.5, orders: 340, region: "KL" }],
    ...extra,
  };
}

const CASES: Record<string, AnswerEnvelope> = {
  certified: base("L0_CERTIFIED", { confidence: { label: "verified", score: 0.95, measured: "38/40", reasons: ["matched"] } }),
  governed: base("L1_GOVERNED_METRIC", { confidence: { label: "checked", score: null, measured: null, reasons: [] } }),
  generated: base("L2_VALIDATED", { confidence: { label: "unsure", score: null, reasons: ["not measured"] } }),
  anomalous: base("L2_ANOMALOUS"),
  ai_sql: base("AI_SQL_RAN", { served_model: "provider-model-x" }),
  demo: base("L2_VALIDATED", { ask_mode: "demo" }),
  demo_fallback: base("L2_VALIDATED", { demo_fallback_used: true, demo_fallback_banner: true }),
  document: base("L2_VALIDATED", {
    route: "document",
    sql_used: undefined,
    rows: [],
    drillthrough_token: undefined,
    text: "Returns are accepted within 30 days.",
    values: [],
  }),
  chart: base("L1_GOVERNED_METRIC", { chart: { kind: "bar", x: "region", y: "revenue", title: "Revenue by region" } }),
  receipt: base("L1_GOVERNED_METRIC", {
    audit_receipt: {
      include: { status: "rows", why: "rows", row_count: 340 },
      exclude: { status: "filters", why: "filters" },
      unsure: { status: "none", why: "none" },
    },
  }),
  trace: base("L1_GOVERNED_METRIC", {
    constraint_trace: [
      { constraint_id: "c1", type: "sense", candidate: "revenue", binding: "erp.orders.amount", evidence: ["declared"], status: "CERTIFIED", reasons: [] },
      { constraint_id: "c2", type: "geo", candidate: "KL", binding: null, evidence: [], status: "ABSTAIN", reasons: ["value not found"] },
    ],
  }),
  ontology_used: base("L0_CERTIFIED", {
    ontology_used: {
      objects: [{ title: "Order" }],
      links: [{ from: "Order", to: "Customer", on: "customer_id", title: "placed by" }],
      measures: [{ title: "Revenue", description: "Sum of amount", formula: "SUM(amount)", counted_on: "Order", latest: "2026-12-24" }],
    },
  }),
  abstain_plain: base("ABSTAIN", { text: "No figure was given, on purpose.", abstain_reason: "abstain" }),
  abstain_code: base("ABSTAIN", { abstain_reason: "unverified_join:orders_to_customers" }),
  abstain_measure: base("ABSTAIN", { abstain_reason: "no_declared_measure", text: "" }),
  abstain_assumption: base("ABSTAIN", { assumptions: ["abstain:db_error"], text: "" }),
  abstain_ontology: base("ABSTAIN", { plan_origin: "ontology_plan", abstain_reason: "ambiguous_measure" }),
  reconfirm: base("ABSTAIN", {
    text: "The query needs a definition.",
    reconfirm: {
      reason_code: "definition_mismatch",
      reason_text: "That join is not in the approved ontology.",
      suggested_question: "Revenue by order date",
      definition: "orders.customer_id = customers.id",
      token: "rcf-keep",
    },
  }),
  clarify: base("ABSTAIN", {
    abstain_reason: "clarify_ambiguous",
    clarify: {
      clarify_id: "clf-keep",
      question: "Which revenue do you mean?",
      readings: [
        { reading_id: "r1", label: "Gross revenue", uses: "amount" },
        { reading_id: "r2", label: "Net of refunds", uses: "net_amount" },
      ],
    },
  }),
  access: base("ABSTAIN", {
    abstain_reason: "table_not_granted",
    access_needed: {
      table: "hr.salaries",
      granted_in_spaces: [{ id: "s-hr", name: "HR" }],
      can_request: true,
    },
  }),
  not_confirmed: base("ABSTAIN", {
    abstain_reason: "unverified_join:no_link",
    not_confirmed: {
      reason: "unverified_join",
      kind: "link",
      words: "orders to customers",
      from: "Order",
      to: "Customer",
      can_propose: true,
      waiting: false,
    },
  }),
};

type Seen = { texts: Record<string, boolean>; testids: string[] };

const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);

function decode(text: string): string {
  return text
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'")
    .replace(/&#39;/g, "'")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&");
}

/**
 * Each run of text, and whether it is in view: false when it sits inside a hidden element or a
 * closed <details> (outside that details' own <summary>). A text seen twice is in view if any copy is.
 */
function seen(html: string, lg = true): Seen {
  const texts: Record<string, boolean> = {};
  const testids = new Set<string>();
  type Frame = { tag: string; folds: boolean; summary: boolean };
  const stack: Frame[] = [];
  const hiddenNow = () => {
    for (let i = 0; i < stack.length; i += 1) {
      const f = stack[i];
      if (f.folds && f.tag !== "details") return true;
      if (f.tag === "details" && f.folds && !stack.slice(i + 1).some((g) => g.summary)) return true;
    }
    return false;
  };
  for (const m of html.matchAll(/<(\/?)([a-zA-Z][\w-]*)([^>]*?)(\/?)>|([^<]+)/g)) {
    if (m[5] !== undefined) {
      const text = decode(m[5]).replace(/\s+/g, " ").trim();
      if (text) texts[text] = (texts[text] ?? false) || !hiddenNow();
      continue;
    }
    const [, closing, rawTag, attrs, selfClose] = m;
    const tag = rawTag.toLowerCase();
    if (closing) {
      for (let i = stack.length - 1; i >= 0; i -= 1) {
        if (stack[i].tag === tag) {
          stack.length = i;
          break;
        }
      }
      continue;
    }
    for (const t of attrs.matchAll(/data-testid="([^"]+)"/g)) testids.add(t[1]);
    for (const a of attrs.matchAll(/\s(?:aria-label|title)="([^"]+)"/g)) {
      const text = decode(a[1]).trim();
      if (text) texts[`@${text}`] = (texts[`@${text}`] ?? false) || !hiddenNow();
    }
    if (selfClose || VOID.has(tag)) continue;
    // Out of view at this width: the hidden attribute, sr-only, or a hiding class that no
    // display class for this width undoes.
    const classes = (/\sclass="([^"]*)"/.exec(attrs)?.[1] ?? "").split(/\s+/);
    const shownHere = (c: string) => (lg ? /^lg:(flex|block|inline|inline-flex|grid)$/ : /^max-lg:(flex|block|inline|inline-flex|grid)$/).test(c);
    const hidden =
      /(^|\s)hidden(=""|\s|$)/.test(attrs) ||
      (classes.includes("hidden") && !classes.some(shownHere)) ||
      classes.includes("sr-only") ||
      classes.includes(lg ? "lg:hidden" : "max-lg:hidden");
    const folds = tag === "details" ? !/(^|\s)open(=""|\s|$)/.test(attrs) : hidden;
    stack.push({ tag, folds, summary: tag === "summary" });
  }
  return { texts, testids: [...testids].sort() };
}

function render(name: string, lg: boolean): Seen {
  const envelope = CASES[name];
  state.lg = lg;
  state.envelope = envelope;
  state.sources = envelope.contributing_sources;
  const answer = renderToStaticMarkup(
    createElement(MemoryRouter, null, createElement(AnswerMessage, { envelope, question: "What was revenue last month?" })),
  );
  const sources = renderToStaticMarkup(createElement(MemoryRouter, null, createElement(SourcePanel)));
  return seen(`<div>${answer}</div><div>${sources}</div>`, lg);
}

const FIXTURE = join(dirname(fileURLToPath(import.meta.url)), "answerKeep.before.json");

function current(): Record<string, Seen> {
  const out: Record<string, Seen> = {};
  for (const name of Object.keys(CASES)) {
    out[`${name}@desk`] = render(name, true);
    out[`${name}@phone`] = render(name, false);
  }
  return out;
}

describe("the answer page keeps every badge, refusal and source it showed", () => {
  const now = current();

  // The record is committed. With it missing the test writes it and fails, so a record can only be
  // taken on purpose, from the code before a change, and never makes a run green by itself.
  if (!existsSync(FIXTURE)) {
    it("writes the before record", () => {
      writeFileSync(FIXTURE, `${JSON.stringify(now, null, 1)}\n`);
      throw new Error("answerKeep.before.json was missing and is now written from this code. Commit it only from the code before a change.");
    });
    return;
  }

  const before = JSON.parse(readFileSync(FIXTURE, "utf8")) as Record<string, Seen>;

  it("covers every case it recorded", () => {
    expect(Object.keys(now).sort()).toEqual(Object.keys(before).sort());
  });

  for (const key of Object.keys(before)) {
    it(`${key}: nothing that was shown is gone or folded away`, () => {
      const was = before[key];
      const is = now[key];
      const gone = Object.keys(was.texts).filter((t) => !(t in is.texts));
      const folded = Object.keys(was.texts).filter((t) => was.texts[t] && t in is.texts && !is.texts[t]);
      const lostIds = was.testids.filter((id) => !is.testids.includes(id));
      expect({ gone, folded, lostIds }).toEqual({ gone: [], folded: [], lostIds: [] });
    });
  }

  it("the record holds the trust words it is for", () => {
    const all = (suffix: string) =>
      Object.entries(before)
        .filter(([k]) => k.endsWith(suffix))
        .flatMap(([, v]) => Object.keys(v.texts));
    for (const width of ["@desk", "@phone"]) {
      const words = all(width);
      for (const label of ["certified", "governed", "generated — check sources", "unusual result — verify", "AI SQL, not checked", "no answer — on purpose", "demo", "fallback → demo"]) {
        expect(words, `${label} ${width}`).toContain(label);
      }
      expect(words.some((w) => w.includes("sales.xlsx"))).toBe(true);
      expect(words.some((w) => w.includes("erp.orders"))).toBe(true);
      expect(words.some((w) => w.includes("Returns are accepted within 30 days."))).toBe(true);
    }
  });

  it("the comparison catches a lost badge and a folded refusal", () => {
    const html = '<p>certified</p><p>No figure was given.</p>';
    const was = seen(html);
    expect(seen("<p>No figure was given.</p>").texts).not.toHaveProperty("certified");
    const folded = seen('<p>certified</p><details><summary>Details</summary><p>No figure was given.</p></details>');
    expect(was.texts["No figure was given."]).toBe(true);
    expect(folded.texts["No figure was given."]).toBe(false);
    expect(folded.texts.Details).toBe(true);
    expect(seen('<div hidden=""><p>certified</p></div>').texts.certified).toBe(false);
  });
});
