import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SignPanel } from "@/pages/SignPanel";

const render = () => renderToStaticMarkup(createElement(SignPanel, { enabled: true }));

describe("sign panel", () => {
  it("says it signs only the typed title", () => {
    const html = render();
    expect(html).toContain("This signs only the title you type. No document is attached.");
  });

  it("starts with an empty title and no Agreement default", () => {
    const html = render();
    const input = html.match(/<input[^>]*aria-label="Document title"[^>]*>/)?.[0] ?? "";
    expect(input).toContain('placeholder="Type a title"');
    expect(input).toMatch(/value=""/);
    expect(html).not.toContain('value="Agreement"');
  });

  it("keeps Sign disabled until a title is typed", () => {
    const html = render();
    const button = html.match(/<button[^>]*>Sign<\/button>/)?.[0] ?? "";
    expect(button).toContain("disabled");
  });
});
