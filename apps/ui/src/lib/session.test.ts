import { readFileSync, readdirSync, statSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  apiPath,
  installSessionFetch,
  oidcStartHref,
  onSessionLost,
  sessionToken,
  setSessionToken,
  signInMessage,
} from "@/lib/session";

const ORIGIN = "https://studio.netie.ai";

function rig(status = 200) {
  const seen: { url: string; auth: string | null }[] = [];
  const host = {
    fetch: vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      seen.push({ url, auth: new Headers(init?.headers).get("authorization") });
      return new Response("{}", { status });
    }) as unknown as typeof fetch,
  };
  installSessionFetch(host, ORIGIN);
  return { host, seen };
}

afterEach(() => setSessionToken(null));

describe("session fetch", () => {
  it("adds the signed-in person's bearer to a same-origin /api call", async () => {
    setSessionToken("tok-1");
    const { host, seen } = rig();
    await host.fetch("/api/v1/studio/sources/sql", { method: "POST" });
    await host.fetch(`${ORIGIN}/api/v1/chat/ask`, { method: "POST" });
    expect(seen.map((s) => s.auth)).toEqual(["Bearer tok-1", "Bearer tok-1"]);
  });

  it("never sends the token to another site or outside /api", async () => {
    setSessionToken("tok-1");
    const { host, seen } = rig();
    await host.fetch("https://evil.example/api/v1/x");
    await host.fetch("//evil.example/api/v1/x");
    await host.fetch("/apiary/x");
    await host.fetch("/sw.js");
    expect(seen.every((s) => s.auth === null)).toBe(true);
  });

  it("keeps an Authorization the caller set itself", async () => {
    setSessionToken("tok-1");
    const { host, seen } = rig();
    await host.fetch("/api/v1/studio/create/run", { headers: { Authorization: "Bearer create-key" } });
    expect(seen[0].auth).toBe("Bearer create-key");
  });

  it("sends nothing when no one is signed in", async () => {
    const { host, seen } = rig();
    await host.fetch("/api/v1/spaces");
    expect(seen[0].auth).toBeNull();
  });

  it("a 401 drops the token it sent and tells the app", async () => {
    setSessionToken("tok-1");
    const lost = vi.fn();
    const stop = onSessionLost(lost);
    const { host } = rig(401);
    await host.fetch("/api/v1/spaces");
    stop();
    expect(lost).toHaveBeenCalledTimes(1);
    expect(sessionToken()).toBeNull();
  });

  it("a refused login is not a lost session", async () => {
    const lost = vi.fn();
    const stop = onSessionLost(lost);
    const { host } = rig(401);
    await host.fetch("/api/v1/auth/login", { method: "POST" });
    stop();
    expect(lost).not.toHaveBeenCalled();
  });

  it("a refused providers call is not a lost session", async () => {
    setSessionToken("tok-1");
    const lost = vi.fn();
    const stop = onSessionLost(lost);
    const { host } = rig(401);
    await host.fetch("/api/v1/auth/providers");
    stop();
    expect(lost).not.toHaveBeenCalled();
    expect(sessionToken()).toBe("tok-1");
  });

  it("wraps fetch only once", async () => {
    setSessionToken("tok-1");
    const { host, seen } = rig();
    installSessionFetch(host, ORIGIN);
    await host.fetch("/api/v1/spaces");
    expect(seen).toHaveLength(1);
  });
});

describe("oidc start href", () => {
  it("points at this origin's callback and never embeds a secret", () => {
    const href = oidcStartHref("google", ORIGIN);
    expect(href).toContain("/api/v1/auth/oidc/google/start");
    expect(href).toContain(encodeURIComponent(`${ORIGIN}/api/v1/auth/oidc/google/callback`));
    expect(href).not.toMatch(/secret|token|bearer/i);
  });
});

describe("api path", () => {
  it("matches /api and below on this origin only", () => {
    expect(apiPath("/api/v1/x", ORIGIN)).toBe("/api/v1/x");
    expect(apiPath(`${ORIGIN}/api/v1/x`, ORIGIN)).toBe("/api/v1/x");
    expect(apiPath("https://other.example/api/v1/x", ORIGIN)).toBeNull();
    expect(apiPath("/apiary", ORIGIN)).toBeNull();
  });
});

describe("sign-in words", () => {
  it("says what went wrong without codes", () => {
    expect(signInMessage(401, "auth_required")).toBe(
      "That email and password do not match. Check them and try again.",
    );
    expect(signInMessage(409, "company_required")).toContain("company code");
    expect(signInMessage(403, "guest_demo_disabled")).toBe("The guest demo is not available.");
    expect(signInMessage(503, null)).toBe("Sign-in is not working right now. Try again in a minute.");
    for (const text of [signInMessage(401, null), signInMessage(503, "gate_unavailable")]) {
      expect(text).not.toMatch(/auth_required|401|503|gate|token/i);
    }
  });
});

describe("no service bearer in browser code", () => {
  // The OpenVault service bearer is a server secret. Browser code may hold only
  // the signed-in person's session, never the service token or its variable.
  const src = join(dirname(fileURLToPath(import.meta.url)), "..");
  const FORBIDDEN = /OV_SERVICE_TOKEN|ov_service_token|OPENVAULT_SERVICE|VITE_[A-Z_]*(TOKEN|BEARER|SECRET)/;

  function files(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) return files(path);
      return /\.(ts|tsx)$/.test(name) ? [path] : [];
    });
  }

  it("no file under apps/ui/src names the service token", () => {
    const hits = files(src)
      .filter((path) => !path.endsWith("session.test.ts"))
      .filter((path) => FORBIDDEN.test(readFileSync(path, "utf8")))
      .map((path) => relative(src, path));
    expect(hits).toEqual([]);
  });
});
