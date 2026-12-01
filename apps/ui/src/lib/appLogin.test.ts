import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { surfaceForSession, withoutSecret, type SessionBody } from "@/lib/appLogin";
import { SignInPage } from "@/pages/SignInPage";
import { StatusPage } from "@/pages/StatusPage";

describe("app login surface", () => {
  it("flag off (404) stays in the app", () => {
    expect(surfaceForSession(404, null)).toBe("app");
    expect(surfaceForSession(0, null)).toBe("app");
  });

  it("an enabled session that is signed out shows sign-in", () => {
    expect(surfaceForSession(200, { enabled: true, authenticated: false })).toBe("sign-in");
    expect(surfaceForSession(401, { code: "sign_in_required" })).toBe("sign-in");
  });

  it("a 401 that is not app login's (DMS_SSO auth_required) stays in the app", () => {
    const ssoBody = { detail: { code: "auth_required" } } as unknown as SessionBody;
    expect(surfaceForSession(401, null)).toBe("app");
    expect(surfaceForSession(401, ssoBody)).toBe("app");
  });

  it("a signed-in session stays in the app", () => {
    expect(
      surfaceForSession(200, { enabled: true, authenticated: true, email: "a@b.c", role: "viewer" }),
    ).toBe("app");
  });

  it("does not keep a password that a response echoed", () => {
    expect(withoutSecret("bad test-password", "test-password")).toBe("bad ");
  });
});

describe("sign-in and status pages", () => {
  it("renders email, password, and request access", () => {
    const html = renderToStaticMarkup(
      createElement(SignInPage, {
        error: null,
        filed: false,
        onSubmit: () => {},
        onRequest: () => {},
      }),
    );
    expect(html).toContain("netie");
    expect(html).toContain("sign-in-form");
    expect(html).toContain("request-access-form");
    expect(html).toContain("Email");
    expect(html).toContain("Password");
    expect(html).toContain("Request access");
    expect(html).toContain("Nothing is emailed");
    expect(html).not.toContain("401 Authorization Required");
  });

  it("renders a friendly 401 and 403", () => {
    const denied = renderToStaticMarkup(createElement(StatusPage, { status: 401 }));
    const forbidden = renderToStaticMarkup(createElement(StatusPage, { status: 403 }));
    expect(denied).toContain("page-401");
    expect(denied).toContain("Sign in to continue");
    expect(denied).toContain("browser password");
    expect(forbidden).toContain("page-403");
    expect(forbidden).toContain("You do not have access");
    expect(forbidden).toContain("Nothing is emailed");
  });
});
