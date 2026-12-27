import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import {
  AskWaiting,
  AskWaitingRecap,
  acceptFrame,
  buildRows,
  linkNote,
  moodFor,
  parseFrame,
  rowLabel,
  saveRecap,
  stallNote,
  type StreamLink,
  type TimedEvent,
} from "./AskWaiting";

function ev(stage: string, status: string, t_ms: number, at: number, extra: Partial<TimedEvent> = {}): TimedEvent {
  return { stage, status, t_ms, at, ...extra };
}

function view(events: TimedEvent[], now: number, opts: { link?: StreamLink; lastAt?: number; asking?: boolean } = {}) {
  return renderToStaticMarkup(
    createElement(AskWaiting, {
      asking: opts.asking ?? true,
      askId: "ask-0001-test",
      onStop: () => undefined,
      answerId: null,
      stillFigure: true,
      preset: {
        events,
        link: opts.link ?? "live",
        now,
        startAt: 1000,
        lastAt: opts.lastAt ?? (events.length ? events[events.length - 1].at : 1000),
      },
    }),
  );
}

/** Visible text, tags stripped, for asserting what a reader sees. */
function text(markup: string): string {
  return markup.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ").trim();
}

const PLAIN_PATH: TimedEvent[] = [
  ev("understand", "started", 0, 1000),
  ev("understand", "done", 900, 1900),
  ev("find", "started", 950, 1950),
  ev("find", "done", 2100, 3100, { detail: "finding tables (picked: sales_orders, 客户_ignored)" }),
  ev("fetch", "done", 2600, 3600, { table: "sales_orders" }),
  ev("write", "started", 3000, 4000),
];

describe("AskWaiting: real stages in plain words", () => {
  it("shows each stage the server sent, with the table it names and the server's time", () => {
    const markup = view(PLAIN_PATH, 9000);
    const seen = text(markup);
    expect(seen).toContain("Working on your answer");
    expect(seen).toContain("3 steps done");
    expect(seen).toContain("Reading your question");
    expect(seen).toContain("0.9 s");
    expect(seen).toContain("Finding the tables");
    expect(seen).toContain("Reading table sales_orders");
    expect(seen).toContain("at 2.6 s");
    // The open step is written plainly with its own measured clock (9000 - 4000 ms).
    expect(markup).toContain('data-testid="wait-current"');
    expect(seen).toContain("Writing the query 5.0 s");
    // Total elapsed since the ask was sent, on the client clock.
    expect(seen).toContain("· 8.0 s");
    expect(markup).toContain('data-testid="wait-stop"');
  });

  it("quotes the picked table names only when the detail is the server's exact phrase", () => {
    const rows = buildRows([
      ev("find", "started", 0, 0),
      ev("find", "done", 10, 10, { detail: "finding tables (picked: orders, customers)" }),
    ]);
    expect(rowLabel(rows[0])).toBe("Found tables: orders, customers");
    const odd = buildRows([ev("find", "done", 10, 10, { detail: "picked: DROP TABLE x" })]);
    expect(rowLabel(odd[0])).toBe("Finding the tables");
  });

  it("invents nothing: no percent, no thought, no time left, nothing before the first event", () => {
    const empty = text(view([], 3000));
    expect(empty).toContain("Asked. Waiting for the first step from the server.");
    expect(empty).not.toMatch(/%|thinking|left|remaining|almost/i);
    expect(empty).not.toContain("Reading your question");
    const busy = text(view(PLAIN_PATH, 9000));
    expect(busy).not.toMatch(/%|thinking|left|remaining|almost/i);
  });

  it("a failed stage says failed and a stopped one says stopped", () => {
    const seen = text(
      view([ev("run", "started", 100, 1100), ev("run", "failed", 4200, 5200), ev("check", "cancelled", 4300, 5300)], 6000),
    );
    expect(seen).toContain("Running the query — failed");
    expect(seen).toContain("Checking the result against the rows — stopped");
  });

  it("after 20 s without a new event it says it is still working and offers Stop", () => {
    const quiet = view(PLAIN_PATH, 4000 + 19_999);
    expect(quiet).not.toContain('data-testid="wait-stall"');
    const stalled = view(PLAIN_PATH, 4000 + 21_000);
    expect(text(stalled)).toContain("Still working: no new step for 21 s. You can keep waiting or press Stop.");
    expect(stalled).toContain(">Stop<");
    expect(stallNote(20_000)).not.toBeNull();
  });

  it("names a dropped link and a server with live steps off in one plain sentence", () => {
    expect(text(view(PLAIN_PATH, 5000, { link: "lost" }))).toContain(
      "The live steps were cut off. Reconnecting by itself; your answer is not affected.",
    );
    expect(linkNote("off", 0)).toBe(
      "This server does not send live steps. Your answer will appear here when it is ready.",
    );
  });

  it("renders nothing once the ask has ended, so the page is never left on working", () => {
    expect(view(PLAIN_PATH, 9000, { asking: false })).toBe("");
  });

  it("the figure's mood comes from the last real event only", () => {
    expect(moodFor([])).toBe("lookup");
    expect(moodFor(PLAIN_PATH.slice(0, 3))).toBe("read");
    expect(moodFor(PLAIN_PATH)).toBe("write");
    expect(moodFor([ev("run", "started", 0, 0)])).toBe("check");
    expect(moodFor([ev("answer", "done", 0, 0)])).toBe("pleased");
    expect(moodFor([ev("run", "failed", 0, 0)])).toBe("sorry");
    expect(view(PLAIN_PATH, 9000)).toContain('data-mood="write"');
  });
});

describe("AskWaiting: stream frames and reconnect", () => {
  it("parses only stage events and the flag-off frame", () => {
    expect(parseFrame('{"stage":"find","status":"started","t_ms":12,"table":"orders"}')).toEqual({
      stage: "find",
      status: "started",
      t_ms: 12,
      table: "orders",
      detail: undefined,
    });
    expect(parseFrame('{"enabled":false}')).toBe("off");
    expect(parseFrame("not json")).toBeNull();
    expect(parseFrame('{"stage":"find"}')).toBeNull();
  });

  it("a replay after reconnect neither doubles nor drops a step", () => {
    // First connection held 3 frames; the server replays from the first on reconnect.
    const held = 3;
    const replay = [0, 1, 2, 3, 4].map((seq) => acceptFrame(held, seq));
    expect(replay).toEqual([false, false, false, true, true]);
  });
});

describe("AskWaitingRecap: finished steps fold into one line on the answer", () => {
  it("is one closed line that opens to the steps the answer took", () => {
    saveRecap("ans_recap_1", [...PLAIN_PATH, ev("write", "done", 5200, 6200), ev("answer", "done", 11_800, 12_800)]);
    const markup = renderToStaticMarkup(createElement(AskWaitingRecap, { answerId: "ans_recap_1" }));
    expect(markup).toContain("<details");
    expect(markup).not.toContain("<details open");
    const seen = text(markup);
    expect(seen).toContain("How this answer was made: 5 steps, 12 s");
    expect(seen).toContain("Reading table sales_orders");
    expect(seen).toContain("Writing the query 2.2 s");
    expect(renderToStaticMarkup(createElement(AskWaitingRecap, { answerId: "ans_unknown" }))).toBe("");
  });
});
