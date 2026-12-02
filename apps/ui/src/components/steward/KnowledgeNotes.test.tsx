import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { KNOWLEDGE_EMPTY, KNOWLEDGE_NO_SPACE, KnowledgeNotes, KnowledgeNotesView } from "./KnowledgeNotes";
import type { KnowledgeNote } from "@/lib/ontologyApi";

const note: KnowledgeNote = {
  note_id: "kn_1",
  space_id: "space-1",
  body: "Revenue is the sum of line amount after returns.",
  sql_fragment: "",
  status: "approved",
  version: 1,
  supersedes: "",
  created_at: "2026-12-02T09:00:00Z",
  approved_at: "2026-12-02T10:00:00Z",
  actor: "ada",
  approved_by: "ada",
  revoked_at: "",
};

const noop = () => undefined;

describe("KnowledgeNotes", () => {
  it("renders nothing while the knowledge route has not answered", () => {
    const html = renderToStaticMarkup(createElement(KnowledgeNotes, { spaceId: "space-1" }));
    expect(html).toBe("");
  });

  it("empty notes say to write the first sentence", () => {
    const html = renderToStaticMarkup(
      createElement(KnowledgeNotesView, {
        spaceId: "space-1",
        notes: [],
        loading: false,
        error: null,
        busyId: null,
        onApprove: noop,
        onPropose: noop,
        onRevise: noop,
      }),
    );
    expect(html).toContain(KNOWLEDGE_EMPTY);
    expect(html).toContain('data-testid="steward-knowledge-body"');
  });

  it("missing Space says to pick one", () => {
    const html = renderToStaticMarkup(
      createElement(KnowledgeNotesView, {
        spaceId: null,
        notes: [],
        loading: false,
        error: null,
        busyId: null,
        onApprove: noop,
        onPropose: noop,
        onRevise: noop,
      }),
    );
    expect(html).toContain(KNOWLEDGE_NO_SPACE);
  });

  it("an approved note shows who and when", () => {
    const html = renderToStaticMarkup(
      createElement(KnowledgeNotesView, {
        spaceId: "space-1",
        notes: [note],
        loading: false,
        error: null,
        busyId: null,
        onApprove: noop,
        onPropose: noop,
        onRevise: noop,
      }),
    );
    expect(html).toContain("Revenue is the sum of line amount after returns.");
    expect(html).toContain("Approved by ada at 2026-12-02T10:00:00Z");
  });

  it("an error is a next action, not a stack", () => {
    const html = renderToStaticMarkup(
      createElement(KnowledgeNotesView, {
        spaceId: "space-1",
        notes: [],
        loading: false,
        error: "This screen is for a steward. Sign in as the steward, then try again.",
        busyId: null,
        onApprove: noop,
        onPropose: noop,
        onRevise: noop,
      }),
    );
    expect(html).toContain("Sign in as the steward");
    expect(html).not.toContain("Traceback");
    expect(html).not.toContain("Internal Server Error");
  });
});
