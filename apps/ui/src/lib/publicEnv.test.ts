import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, describe, expect, it, vi } from "vitest";
import { apiBase, installApiBaseFetch, rewriteApiUrl } from "@/lib/publicEnv";
import { installSessionFetch, setSessionToken } from "@/lib/session";

const here = dirname(fileURLToPath(import.meta.url));
const uiRoot = join(here, "../..");
const ORIGIN = "https://studio.example";

type EnvWindow = { __ENV?: { DMS_API_BASE?: string } };

function setWindow(value: string | undefined): void {
  const env: EnvWindow = { __ENV: {} };
  if (value !== undefined) env.__ENV = { DMS_API_BASE: value };
  (globalThis as { window?: EnvWindow }).window = env;
}

afterEach(() => {
  delete (globalThis as { window?: EnvWindow }).window;
  setSessionToken(null);
});

describe("api base", () => {
  it("defaults to same-origin /api when nothing is set", () => {
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow(undefined);
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow("  ");
    expect(apiBase(ORIGIN)).toBe("/api");
  });

  it("reads window.__ENV before a bad absolute value", () => {
    setWindow("/api/");
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow(`${ORIGIN}/api`);
    expect(apiBase(ORIGIN)).toBe(`${ORIGIN}/api`);
  });

  it("refuses another origin, userinfo, and a path that climbs", () => {
    setWindow("https://evil.example/api");
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow(`http://alice${":"}placeholder@studio.example/api`);
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow("/api/../secret");
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow("//evil.example/api");
    expect(apiBase(ORIGIN)).toBe("/api");
    setWindow("javascript:alert(1)");
    expect(apiBase(ORIGIN)).toBe("/api");
  });

  it("leaves /api calls unchanged when the base is the default", () => {
    setWindow(undefined);
    expect(rewriteApiUrl("/api/v1/spaces", ORIGIN)).toBe("/api/v1/spaces");
    expect(rewriteApiUrl("/apiary", ORIGIN)).toBe("/apiary");
    expect(rewriteApiUrl("https://evil.example/api/v1/x", ORIGIN)).toBe(
      "https://evil.example/api/v1/x",
    );
  });

  it("rewrites a same-origin /api call and still sends the session bearer", async () => {
    setWindow(`${ORIGIN}/api`);
    const seen: { url: string; auth: string | null }[] = [];
    const host = {
      fetch: vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
        seen.push({ url, auth: new Headers(init?.headers).get("authorization") });
        return new Response("{}", { status: 200 });
      }) as unknown as typeof fetch,
    };
    installApiBaseFetch(host, ORIGIN);
    installSessionFetch(host, ORIGIN);
    setSessionToken("tok-1");
    await host.fetch("/api/v1/spaces");
    await host.fetch("/sw.js");
    expect(seen).toEqual([
      { url: `${ORIGIN}/api/v1/spaces`, auth: "Bearer tok-1" },
      { url: "/sw.js", auth: null },
    ]);
  });
});

describe("env.js writer", () => {
  const script = join(uiRoot, "docker-entrypoint.d/40-write-env.sh");

  function quote(value: string): string {
    return execFileSync(
      "sh",
      ["-c", '. "$1"; json_string "$2"', "sh", script, value],
      { env: { ...process.env, DMS_ENVJS_LIB: "1" }, encoding: "utf8" },
    );
  }

  function write(value: string | undefined, crew?: string): string {
    const dir = mkdtempSync(join(tmpdir(), "dms-envjs-"));
    const out = join(dir, "env.js");
    const env: NodeJS.ProcessEnv = { ...process.env, DMS_ENVJS_OUT: out };
    delete env.DMS_ENVJS_LIB;
    if (value === undefined) delete env.DMS_API_BASE;
    else env.DMS_API_BASE = value;
    if (crew === undefined) delete env.DMS_CREW_URL;
    else env.DMS_CREW_URL = crew;
    try {
      execFileSync("sh", [script], { env });
      return readFileSync(out, "utf8");
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  }

  function parsed(text: string): unknown {
    expect(text.startsWith("window.__ENV=")).toBe(true);
    expect(text.endsWith(";\n")).toBe(true);
    return JSON.parse(text.slice("window.__ENV=".length, -2));
  }

  it("escapes quotes and a script closer", () => {
    expect(quote('a"b\\c')).toBe('a\\"b\\\\c');
    expect(quote("a</script>&b")).toBe("a\\u003c/script\\u003e\\u0026b");
  });

  it("writes only the allowlisted keys, or an empty object when unset", () => {
    const src = readFileSync(script, "utf8");
    const names = [...src.matchAll(/\$\{([A-Z0-9_]+)/g)].map((match) => match[1]);
    expect([...new Set(names)].sort()).toEqual(["DMS_API_BASE", "DMS_CREW_URL", "DMS_ENVJS_LIB", "DMS_ENVJS_OUT"].sort());
    expect(src).not.toMatch(/AIRGPT|airgpt/);

    expect(parsed(write(undefined))).toEqual({});
    expect(parsed(write(`${ORIGIN}/api`))).toEqual({ DMS_API_BASE: `${ORIGIN}/api` });
    const hostile = '");alert(1);</script>';
    expect(parsed(write(hostile))).toEqual({ DMS_API_BASE: hostile });
    expect(write(hostile)).not.toContain("</script>");
    expect(parsed(write(`${ORIGIN}/api`, hostile))).toEqual({ DMS_API_BASE: `${ORIGIN}/api`, DMS_CREW_URL: hostile });
    expect(parsed(write(undefined, "https://crew.example"))).toEqual({ DMS_CREW_URL: "https://crew.example" });
    expect(parsed(write("x".repeat(600)))).toEqual({});
  });
});

describe("image contract", () => {
  it("loads env.js before the bundle and the healthcheck stays on the shell", () => {
    const html = readFileSync(join(uiRoot, "index.html"), "utf8");
    const envAt = html.indexOf('src="/env.js"');
    const moduleAt = html.indexOf('src="/src/main.tsx"');
    expect(envAt).toBeGreaterThan(-1);
    expect(moduleAt).toBeGreaterThan(envAt);

    const dockerfile = readFileSync(join(uiRoot, "Dockerfile"), "utf8");
    expect(dockerfile).toContain("nginxinc/nginx-unprivileged");
    expect(dockerfile).toMatch(/node:22-alpine@sha256:[a-f0-9]{64}/);
    expect(dockerfile).toMatch(/nginxinc\/nginx-unprivileged:1\.27-alpine@sha256:[a-f0-9]{64}/);
    expect(dockerfile).toContain("EXPOSE 8080");
    expect(dockerfile).toContain('name="dms-shell"');
    const probe = dockerfile.slice(dockerfile.indexOf("HEALTHCHECK"));
    expect(probe).not.toMatch(/\/health|\/v1\/ready|\/api/);
    expect(dockerfile).not.toMatch(/COPY[^\n]*\.env/);

    const nginx = readFileSync(join(uiRoot, "nginx.conf"), "utf8");
    expect(nginx).toContain("try_files $uri $uri/ /index.html");
    expect(nginx).toContain("immutable");
    expect(nginx).toMatch(/location = \/index\.html[\s\S]*no-cache/);
    expect(nginx).toMatch(/location = \/env\.js[\s\S]*no-cache/);
    expect(nginx).toContain("listen 8080");
    const headers = readFileSync(join(uiRoot, "nginx-security-headers.conf"), "utf8");
    expect(headers).toContain('X-Content-Type-Options "nosniff" always');
    expect(headers).toContain('Referrer-Policy "strict-origin-when-cross-origin" always');
    expect(headers).toContain('X-Frame-Options "DENY" always');
    expect(headers).toContain("frame-ancestors 'none'");
    expect(headers).toContain("script-src 'self'");
    const locationBlocks = nginx.split(/\n(?=    location )/).slice(1);
    expect(locationBlocks).toHaveLength(4);
    for (const block of locationBlocks) {
      expect(block).toContain("include /etc/nginx/security-headers.conf;");
    }
  });
});
