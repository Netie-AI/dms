/**
 * Public runtime config for the static Studio image.
 *
 * env.js sets window.__ENV before this module runs. Local dev ships an empty
 * object and Vite fills import.meta.env. The only key is DMS_API_BASE. Unset,
 * blank, or unsafe values stay on same-origin /api. An absolute value is used
 * only when it is this page's own origin, so no CORS setup is required.
 */

const API_PREFIX = "/api";

type PublicEnv = {
  DMS_API_BASE?: string;
};

declare global {
  interface Window {
    __ENV?: PublicEnv;
  }
}

const WRAPPED = Symbol.for("dms.apiBaseFetch");

type FetchFn = typeof fetch;
type FetchHost = { fetch: FetchFn };

function runtimeBase(): string | undefined {
  if (typeof window === "undefined") return undefined;
  const value = window.__ENV?.DMS_API_BASE;
  return typeof value === "string" ? value : undefined;
}

function viteBase(): string {
  const value = import.meta.env.DMS_API_BASE;
  return typeof value === "string" ? value : "";
}

function currentOrigin(pageOrigin?: string): string | undefined {
  if (pageOrigin !== undefined) return pageOrigin;
  const origin = (globalThis as { location?: { origin?: string } }).location?.origin;
  return typeof origin === "string" ? origin : undefined;
}

/** A same-origin path with no empty, "." or ".." segment. */
function safePath(path: string): string | null {
  if (!path.startsWith("/") || path.startsWith("//")) return null;
  if (path.includes("\\") || path.includes("?") || path.includes("#")) return null;
  const parts = path.split("/").slice(1);
  if (parts.length === 0) return null;
  for (const part of parts) {
    if (part === "" || part === "." || part === "..") return null;
    if (!/^[A-Za-z0-9._~-]+$/.test(part)) return null;
  }
  return path.replace(/\/+$/, "") || null;
}

/** API prefix. window.__ENV wins over Vite. Default is /api. */
export function apiBase(pageOrigin?: string): string {
  const fromWindow = runtimeBase();
  const raw = (fromWindow !== undefined ? fromWindow : viteBase()).trim();
  if (!raw) return API_PREFIX;
  if (raw.startsWith("/")) {
    return safePath(raw) ?? API_PREFIX;
  }
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return API_PREFIX;
  }
  if (url.username || url.password) return API_PREFIX;
  if (url.protocol !== "http:" && url.protocol !== "https:") return API_PREFIX;
  if (url.search || url.hash) return API_PREFIX;
  const origin = currentOrigin(pageOrigin);
  if (!origin || url.origin !== origin) return API_PREFIX;
  const path = safePath(url.pathname);
  if (!path) return API_PREFIX;
  return `${url.origin}${path}`;
}

/** The part after a same-origin /api prefix, or null when the URL is not one. */
function suffixAfterApi(input: string, pageOrigin: string | undefined): string | null {
  let path: string;
  let search = "";
  let hash = "";
  if (input.startsWith("/") && !input.startsWith("//")) {
    const hashAt = input.indexOf("#");
    const noHash = hashAt === -1 ? input : input.slice(0, hashAt);
    hash = hashAt === -1 ? "" : input.slice(hashAt);
    const queryAt = noHash.indexOf("?");
    path = queryAt === -1 ? noHash : noHash.slice(0, queryAt);
    search = queryAt === -1 ? "" : noHash.slice(queryAt);
  } else {
    let url: URL;
    try {
      url = new URL(input);
    } catch {
      return null;
    }
    if (!pageOrigin || url.origin !== pageOrigin) return null;
    path = url.pathname;
    search = url.search;
    hash = url.hash;
  }
  if (path !== API_PREFIX && !path.startsWith(`${API_PREFIX}/`)) return null;
  return path.slice(API_PREFIX.length) + search + hash;
}

/** Leave the URL alone when the base is /api or the call is not an API call. */
export function rewriteApiUrl(input: string, pageOrigin?: string): string {
  const origin = currentOrigin(pageOrigin);
  const suffix = suffixAfterApi(input, origin);
  if (suffix === null) return input;
  const base = apiBase(origin);
  if (base === API_PREFIX) return input;
  return base + suffix;
}

function urlOf(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

/** Wrap fetch once. A /api prefix becomes DMS_API_BASE when that base is not /api. */
export function installApiBaseFetch(
  host: FetchHost = globalThis,
  pageOrigin: string | undefined = currentOrigin(),
): void {
  const current = host.fetch as FetchFn & { [WRAPPED]?: true };
  if (current[WRAPPED]) return;
  const inner = current.bind(host);
  const wrapped = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const seen = urlOf(input);
    const nextUrl = rewriteApiUrl(seen, pageOrigin);
    if (nextUrl === seen) return inner(input, init);
    if (typeof Request !== "undefined" && input instanceof Request) {
      return inner(new Request(nextUrl, input), init);
    }
    return inner(nextUrl, init);
  }) as FetchFn & { [WRAPPED]?: true };
  wrapped[WRAPPED] = true;
  host.fetch = wrapped;
}
