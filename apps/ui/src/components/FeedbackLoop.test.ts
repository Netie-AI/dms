import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { resetFeatures } from "@/lib/features";
import {
  DOWN_REASONS,
  FeedbackBar,
  FeedbackBarView,
  ReportProblem,
  feedbackMessage,
  fetchFeedbackEnabled,
  fixBody,
  reviewBody,
  sqlSha256,
  thumbBody,
} from "./FeedbackLoop";

afterEach(() => {
  resetFeatures();
  vi.unstubAllGlobals();
});

describe("feedback loop controls", () => {
  it("does not probe status when feedback is off", async () => {
    const seen: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        seen.push(url);
        if (url.includes("/v1/features")) {
          return new Response(JSON.stringify({ feedback: false }), { status: 200 });
        }
        return new Response("", { status: 404 });
      }),
    );
    await expect(fetchFeedbackEnabled()).resolves.toBe(false);
    expect(seen.some((u) => u.includes("/feedback/status"))).toBe(false);
  });

  it("probes status when feedback is true", async () => {
    const seen: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        seen.push(url);
        if (url.includes("/v1/features")) {
          return new Response(JSON.stringify({ feedback: true }), { status: 200 });
        }
        if (url.includes("/feedback/status")) {
          return new Response(JSON.stringify({ enabled: true }), { status: 200 });
        }
        return new Response("", { status: 404 });
      }),
    );
    await expect(fetchFeedbackEnabled()).resolves.toBe(true);
    expect(seen.some((u) => u.includes("/feedback/status"))).toBe(true);
  });

  it("hides the bar and the report button until the flag says on", () => {
    const bar = renderToStaticMarkup(
      createElement(FeedbackBar, {
        question: "how many widgets",
        sql: "SELECT qty FROM widgets",
        spaceId: "space-feedback-01",
        auditId: "",
        canConfirm: true,
      }),
    );
    const report = renderToStaticMarkup(createElement(ReportProblem));
    expect(bar).toBe("");
    expect(report).toBe("");
    expect(bar).not.toContain("Fix it");
    expect(report).not.toContain("Report a problem");
  });

  it("shows Yes, No, Fix it, and Request review when the view is enabled", () => {
    const markup = renderToStaticMarkup(
      createElement(FeedbackBarView, {
        question: "how many widgets",
        sql: "SELECT qty FROM widgets",
        spaceId: "space-feedback-01",
        auditId: "aud-1",
        canConfirm: true,
        initialPanel: "down",
      }),
    );
    expect(markup).toContain('data-testid="feedback-yes"');
    expect(markup).toContain('aria-label="Thumbs up"');
    expect(markup).toContain('data-testid="feedback-no"');
    expect(markup).toContain('aria-label="Thumbs down"');
    expect(markup).toContain("Fix it");
    expect(markup).toContain("Request review");
    for (const reason of DOWN_REASONS) {
      expect(markup).toContain(`data-testid="feedback-reason-${reason.id}"`);
      expect(markup).toContain(reason.label);
    }
  });

  it("builds a fix body from the edited SQL and does not invent a statement", () => {
    const body = fixBody({
      spaceId: "",
      question: "how many widgets",
      sql: "SELECT qty FROM widgets",
      interpretation: "count the widget rows",
    });
    expect(body).toEqual({
      space_id: "company-default",
      question: "how many widgets",
      sql: "SELECT qty FROM widgets",
      interpretation: "count the widget rows",
    });
    expect(thumbBody({
      spaceId: "s",
      question: "how many widgets",
      auditId: "aud-1",
      sqlSha256: "",
      vote: "down",
      reason: "wrong_number",
    }).vote).toBe("down");
    expect(reviewBody({
      spaceId: "s",
      question: "how many widgets",
      sql: "SELECT qty FROM widgets",
      interpretation: "",
      note: "",
    }).sql).toBe("SELECT qty FROM widgets");
  });

  it("has no Yes on an abstain, offer, or answer without an audit id", () => {
    const base = {
      question: "how many widgets",
      sql: "SELECT qty FROM widgets",
      spaceId: "space-feedback-01",
      auditId: "aud-1",
      canConfirm: true,
    };
    for (const props of [
      { ...base, canConfirm: false },
      { ...base, auditId: "" },
      { ...base, sql: "" },
    ]) {
      const markup = renderToStaticMarkup(createElement(FeedbackBarView, props));
      expect(markup).not.toContain('data-testid="feedback-yes"');
      expect(markup).toContain('data-testid="feedback-no"');
      expect(markup).toContain("Fix it");
    }
  });

  it("sends a Yes as audit id plus SQL hash, never SQL text", async () => {
    const sha = await sqlSha256(["  SELECT qty FROM widgets ", ""].join("\n"));
    expect(sha).toBe(await sqlSha256("SELECT qty FROM widgets"));
    expect(sha).toMatch(/^[0-9a-f]{64}$/);
    expect(await sqlSha256("abc")).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
    const up = thumbBody({
      spaceId: "s",
      question: "how many widgets",
      auditId: "aud-1",
      sqlSha256: sha,
      vote: "up",
    });
    expect(up).toEqual({
      space_id: "s",
      question: "how many widgets",
      audit_id: "aud-1",
      sql_sha256: sha,
      vote: "up",
      reason: "",
      note: "",
    });
    expect(Object.keys(up)).not.toContain("sql");
    expect(feedbackMessage("sql_served_for_other_question")).toContain("different question");
  });
});
