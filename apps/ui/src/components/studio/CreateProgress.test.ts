import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CreateProgress, type CreateTick } from "./CreateProgress";

describe("CreateProgress", () => {
  it("breathes on the open step and names the live label", () => {
    const ticks: CreateTick[] = [
      { step: "schema", label: "Reading the schema", status: "done", t_ms: 120 },
      { step: "cursor", label: "The Cursor agent is writing", status: "started", t_ms: 2400 },
    ];
    const markup = renderToStaticMarkup(createElement(CreateProgress, { label: "Asking the generator", ticks }));
    expect(markup).toContain('data-testid="create-progress"');
    expect(markup).toContain("Reading the schema");
    expect(markup).toContain("The Cursor agent is writing");
    expect(markup).toContain('data-testid="ask-breath"');
    expect(markup).toContain("ask-breath");
  });

  it("shows the thinking label when no ticks have arrived", () => {
    const markup = renderToStaticMarkup(createElement(CreateProgress, { label: "Asking the generator", ticks: [] }));
    expect(markup).toContain("Asking the generator");
    expect(markup).toContain('data-testid="ask-breath"');
  });
});
