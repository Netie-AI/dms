import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnswerMessage } from "@/components/AnswerMessage";
import { AppProvider } from "@/context/AppContext";
import { askAddress } from "@/lib/askLink";
import { CREW_HASH_MAX, crewBase, crewJobHref } from "@/lib/crewJob";
import type { AnswerEnvelope } from "@/lib/types";

const CREW = "https://crew.example.test";

function hashOf(href: string): string {
  return href.slice(href.indexOf("#") + 1);
}

describe("the Crew address", () => {
  it("is one https or http address, with no trailing slash", () => {
    expect(crewBase("https://crew.example.test/")).toBe(CREW);
    expect(crewBase(" https://crew.example.test/netie/ ")).toBe(`${CREW}/netie`);
    expect(crewBase("http://192.0.2.10:8700")).toBe("http://192.0.2.10:8700");
  });

  it("is absent when unset, blank or unsafe", () => {
    expect(crewBase("")).toBeNull();
    expect(crewBase("   ")).toBeNull();
    expect(crewBase("javascript:alert(1)")).toBeNull();
    expect(crewBase("crew.example.test")).toBeNull();
    expect(crewBase("https://user:pw@crew.example.test")).toBeNull();
    expect(crewBase("https://crew.example.test/?x=1")).toBeNull();
    expect(crewBase("https://crew.example.test/#/jobs")).toBeNull();
  });
});

describe("the job link", () => {
  const ref = askAddress("https://dms.example.test", "Revenue by region last month?", "sp_shop")!;

  it("is <crew>/app#/jobs?new=<text>&from=dms&ref=<address>", () => {
    const href = crewJobHref(CREW, "Revenue by region last month?", ref)!;
    expect(href.startsWith(`${CREW}/app#/jobs?`)).toBe(true);
    const params = new URLSearchParams(hashOf(href).slice("/jobs?".length));
    expect(params.get("new")).toBe("Revenue by region last month?");
    expect(params.get("from")).toBe("dms");
    expect(params.get("ref")).toBe("https://dms.example.test/#ask=Revenue%20by%20region%20last%20month%3F&space=sp_shop");
    // Everything about the question is behind the #, so no server on the way sees it.
    expect(href.slice(0, href.indexOf("#"))).toBe(`${CREW}/app`);
  });

  it("keeps everything behind the # to 4,000 characters, cutting the question and never the address", () => {
    const long = "如何".repeat(3000) + " revenue";
    const href = crewJobHref(CREW, long, ref)!;
    expect(hashOf(href).length).toBeLessThanOrEqual(CREW_HASH_MAX);
    const params = new URLSearchParams(hashOf(href).slice("/jobs?".length));
    expect(params.get("ref")).toBe(ref);
    expect(params.get("new")!.endsWith("…")).toBe(true);
    expect(long.startsWith(params.get("new")!.slice(0, -1))).toBe(true);
    // A cut never splits a character in two.
    expect(() => decodeURIComponent(hashOf(href))).not.toThrow();
  });

  it("is absent without a Crew address, a question or an address to come back to", () => {
    expect(crewJobHref(null, "q", ref)).toBeNull();
    expect(crewJobHref(CREW, "   ", ref)).toBeNull();
    expect(crewJobHref(CREW, "q", "")).toBeNull();
    expect(crewJobHref(CREW, "q", `https://dms.example.test/${"x".repeat(CREW_HASH_MAX)}`)).toBeNull();
  });
});

function envelope(): AnswerEnvelope {
  return {
    answer_id: "ans_job",
    text: "Revenue was RM 48,210.50.",
    values: [{ id: "v1", value: 48210.5, unit: "MYR", label: "Revenue" }],
    badge: "L1_GOVERNED_METRIC",
    assumptions: [],
    as_of: "2026-12-24T00:00:00Z",
    contributing_sources: [],
    audit_id: "aud_job",
    rows: [{ revenue: 48210.5 }],
  };
}

function markup(question = "What was revenue last month?"): string {
  const answer = createElement(AnswerMessage, { envelope: envelope(), question, spaceId: "sp_shop" });
  return renderToStaticMarkup(createElement(MemoryRouter, null, createElement(AppProvider, null, answer)));
}

describe("Make it a job on an answer", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("is not there without the Crew setting", () => {
    vi.stubEnv("DMS_CREW_URL", "");
    expect(markup()).not.toContain("answer-make-job");
    expect(markup()).not.toContain("Make it a job");
  });

  it("opens Crew in a new page with the question and the way back to it, and does nothing else", () => {
    vi.stubEnv("DMS_CREW_URL", CREW);
    const html = markup();
    const tag = /<a[^>]*data-testid="answer-make-job"[^>]*>/.exec(html)?.[0];
    expect(tag).toBeTruthy();
    expect(html).toContain(">Make it a job</a>");
    const href = /href="([^"]+)"/.exec(tag!)![1].replace(/&amp;/g, "&");
    expect(href.startsWith(`${CREW}/app#/jobs?new=`)).toBe(true);
    const params = new URLSearchParams(hashOf(href).slice("/jobs?".length));
    expect(params.get("new")).toBe("What was revenue last month?");
    expect(params.get("from")).toBe("dms");
    expect(params.get("ref")).toBe("/#ask=What%20was%20revenue%20last%20month%3F&space=sp_shop");
    expect(tag).toContain('target="_blank"');
    expect(tag).toContain('rel="noopener noreferrer"');
  });

  it("is not there when the answer has no question to carry", () => {
    vi.stubEnv("DMS_CREW_URL", CREW);
    expect(markup("")).not.toContain("answer-make-job");
  });
});
