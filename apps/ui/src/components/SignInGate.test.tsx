import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { SESSION_ENDED, SignInView } from "@/components/SignInGate";

const view = (props: Partial<Parameters<typeof SignInView>[0]> = {}) =>
  renderToStaticMarkup(createElement(SignInView, { onSignedIn: () => {}, ...props }));

describe("sign-in screen", () => {
  it("asks for email and password in plain words", () => {
    const html = view();
    expect(html).toContain("Sign in to Netie");
    expect(html).toContain("Use the email and password your company gave you.");
    expect(html).toContain('data-testid="sign-in-email"');
    expect(html).toContain('data-testid="sign-in-password"');
    expect(html).toContain(">Sign in<");
    expect(html).not.toContain("Company code");
    expect(html).not.toMatch(/token|bearer|SSO|tenant/i);
  });

  it("asks for the company code only when the server needs it", () => {
    expect(view({ askCompany: true })).toContain("Company code");
  });

  it("says why when a session ended", () => {
    expect(view({ notice: SESSION_ENDED })).toContain("You were signed out. Sign in again to carry on.");
  });
});
