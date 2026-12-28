import { plainLabels, type MapTable } from "@/lib/contextLens";
import type { AnswerEnvelope } from "@/lib/types";

/**
 * NEXT-STEPS-01: what to press next, worked out from the data on the screen. No model, no wait and
 * no made-up name: a follow-up only names what the answer's own rows hold.
 */
export type Starter = { icon: StepIcon; topic: string; question: string };
export type StepIcon = "money" | "chart" | "box" | "truck" | "deal" | "people" | "search";

const has = (t: MapTable, ...words: RegExp[]) => words.every((w) => t.columns.some((c) => w.test(c.name)));
const MONEY = /amount|total|price|value|revenue|sales|cost/i;
const DAY = /date|_on$|_at$|month|day/i;
const PARTY = /customer|client|buyer|account/i;

const RULES: [StepIcon, string, string, (all: MapTable[]) => boolean][] = [
  ["money", "Money owed", "Who owes us the most right now, and how much of it is overdue?",
    (all) => all.some((t) => has(t, /due/i)) && all.some((t) => has(t, PARTY)) && all.some((t) => has(t, MONEY))],
  ["chart", "Sales", "How are sales this year against last year, month by month?",
    (all) => all.some((t) => /invoice|sale|order/i.test(t.label) && has(t, DAY)) && all.some((t) => has(t, MONEY))],
  ["box", "Stock", "What should we reorder now, and in which warehouse?",
    (all) => all.some((t) => has(t, /reorder|min_?stock|safety/i))],
  ["truck", "Suppliers", "Which suppliers deliver late most often?",
    (all) => all.some((t) => has(t, /promised|expected|eta/i, /received|arriv|delivered/i))],
  ["deal", "Deals", "Which open deals should we close first?",
    (all) => all.some((t) => has(t, /stage|pipeline/i, MONEY))],
  ["people", "Customers", "Which customers are buying less than last year?",
    (all) => all.some((t) => has(t, PARTY, DAY) || (/customer|client/i.test(t.label) && all.some((o) => has(o, DAY, /customer|client/i))))],
];

/** At most six. Known business tables get a business question, any other table gets a plain one. */
export function starters(tables: MapTable[]): Starter[] {
  const data = tables.filter((t) => !t.definitions);
  const found: Starter[] = RULES.filter(([, , , fits]) => fits(data)).map(([icon, topic, question]) => ({ icon, topic, question }));
  const labels = plainLabels(tables);
  const plain = [...data].sort((a, b) => (b.rows ?? 0) - (a.rows ?? 0));
  for (const t of plain) {
    if (found.length >= 4) break;
    const label = labels.get(t.name) || t.label;
    found.push({ icon: "search", topic: label, question: `What is in ${label}, and what stands out?` });
  }
  return found.slice(0, 6);
}

/**
 * NO-DEAD-END-01: the next steps DMS itself writes (packages/executor/dms_executor/plain_reasons.py)
 * that belong to someone else: a missing right, a busy AI service, an administrator's setup. Another
 * question does not help there. tests/test_no_dead_end_steps_01.py keeps these equal to that table.
 */
export const OWN_STEPS = [
  "Ask the steward who manages this Space to set this up in Studio, then ask again.",
  "Ask the steward who manages this Space to grant it in Studio, then ask again.",
  "Ask the steward who manages this Space to check its sources in Studio, then ask again.",
  "Ask again in a minute.",
  "Ask again in a minute, and if it keeps happening, tell your administrator.",
  "Ask again tomorrow, or ask your administrator to raise the limit.",
  "Ask your administrator to check the setup for this Space, then ask again.",
  "Ask your administrator to grant it, then ask again.",
  "The AI service is busy",
];

const same = (a: string, b: string) => a.trim().replace(/\s+/g, " ").toLowerCase() === b.trim().replace(/\s+/g, " ").toLowerCase();

/** Reason codes DMS itself writes for a refusal for rights. Another question does not help. */
const RIGHTS = /permission|ungranted|not_granted|access|grant/i;

function refusedForRights(envelope: AnswerEnvelope): boolean {
  const codes = [envelope.abstain_reason ?? "", ...(envelope.assumptions ?? [])].map(String);
  return Boolean(envelope.access_needed) || codes.some((code) => RIGHTS.test(code.split(":")[0]));
}

/** A pick whose statement was refused: DMS says so and shows the other choices again. */
export function pickFailed(envelope: AnswerEnvelope): boolean {
  return (envelope.assumptions ?? []).some((code) => String(code) === "pick_refused");
}

/**
 * NO-DEAD-END-01: up to three questions this Space can answer, under a refusal that has no card of its
 * own. Never a question already refused in this chat, nothing under a refusal for rights, and nothing
 * where the refusal names its own next step.
 */
export function askInstead(envelope: AnswerEnvelope, refused: string | string[], offered: Starter[]): string[] {
  // A choice card or an access card is drawn by the answer itself (the caller checks those two).
  if (envelope.reconfirm || envelope.suggestions?.length) return [];
  if (refusedForRights(envelope)) return [];
  const text = envelope.text ?? "";
  if (OWN_STEPS.some((step) => text.includes(step))) return [];
  const before = Array.isArray(refused) ? refused : [refused];
  return [...new Set(offered.map((s) => s.question))].filter((q) => !before.some((r) => same(q, r))).slice(0, 3);
}

const TIME = /^(\d{4}([-/.]\d{1,2}){0,2}|\d{4}[- ]?Q[1-4]|Q[1-4]([- ]?\d{4})?|(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*([- ]?\d{2,4})?)$/i;
const CJK = /[㐀-鿿]/;
const number = (v: unknown) => (typeof v === "number" ? v : typeof v === "string" && v.trim() !== "" ? Number(v) : NaN);

/** Two or three questions that carry on from this answer. */
export function followUps(question: string, envelope: AnswerEnvelope): string[] {
  const rows = envelope.rows ?? [];
  if (!rows.length) return [];
  const zh = CJK.test(question);
  const keys = Object.keys(rows[0]);
  const measure = keys.find((k) => !/(^|_)id$|year|month/i.test(k) && rows.every((r) => Number.isFinite(number(r[k]))));
  const name = keys.find((k) => k !== measure && rows.every((r) => typeof r[k] === "string" && String(r[k]).length < 60));
  if (rows.length === 1 || !name || !measure) {
    if (rows.length > 1) return [];
    return zh ? ["按月份拆开给我看", "主要来自哪几个客户？"] : ["Break this down by month", "Which ones make up most of it?"];
  }
  const top = rows.reduce((a, b) => (number(b[measure]) > number(a[measure]) ? b : a));
  const who = String(top[name]);
  if (rows.every((r) => TIME.test(String(r[name])))) {
    return zh
      ? [`为什么 ${who} 最高？`, "和去年同期比较", "哪些产品带动的？"]
      : [`What drove ${who}, the highest one?`, "Compare it with the year before", "Which products made the difference?"];
  }
  if (PARTY.test(name)) {
    const owed = /owe|due|欠|hutang/i.test(`${question} ${measure}`);
    if (owed) {
      return zh
        ? [`${who} 有哪些发票没付？`, `${who} 平时多久付款？`, `${who} 今年买了多少？`]
        : [`Which invoices has ${who} not paid?`, `How long does ${who} usually take to pay?`, `How much did ${who} buy this year?`];
    }
    return zh
      ? [`${who} 每个月的情况`, `${who} 买得最多的是什么？`, `${who} 还欠我们多少？`]
      : [`Show ${who} month by month`, `What does ${who} buy most?`, `How much does ${who} still owe us?`];
  }
  return zh ? [`${who} 每个月的情况`, "和去年比较"] : [`Show ${who} month by month`, "Compare this with last year"];
}

/** Where Crew is, when this deployment has it. A trailing slash and anything but http(s) is dropped. */
export function crewUrl(): string {
  const raw = (window as unknown as { __ENV?: Record<string, unknown> }).__ENV?.DMS_CREW_URL;
  return typeof raw === "string" && /^https?:\/\//.test(raw) ? raw.replace(/\/+$/, "") : "";
}

/** Opens Crew with the text in its "new job" box. Nothing starts until the person presses there. */
export function crewLink(base: string, question: string, envelope: AnswerEnvelope): string {
  const text = `From DMS, checked on ${envelope.as_of || "today"}:\n${question}\n${envelope.text}\n\nPlease turn this into the next steps, one task for each, and ask me before anything goes out.`;
  return `${base}/app#/jobs?new=${encodeURIComponent(text.slice(0, 3000))}&from=dms`;
}
