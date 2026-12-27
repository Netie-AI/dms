/**
 * STUDIO-SIGNIN-01: the signed-in person's session, carried on every API call.
 *
 * With `DMS_SSO=1` the server answers `/v1/auth/login` with a session bearer for
 * that person. This module keeps that token and adds it to same-origin `/api/`
 * calls, so the SQL connect form (and chat, and every page) acts as that person.
 *
 * Never a service bearer: the only token held here is the one login returned.
 * A call that already sets Authorization (the Create key panels) keeps its own.
 *
 * The token lives in sessionStorage: it survives a reload, and closing the tab
 * ends it in this browser. The server also ends it after 12 hours or on Sign out.
 */

const KEY = "dms-session";

export type SessionUser = {
  user_id: string;
  email: string;
  role: string;
  tenant_id: string;
};

/** "off": the server has no sign-in (DMS_SSO off), so nothing changes. */
export type SessionState =
  | { kind: "checking" }
  | { kind: "off" }
  | { kind: "signed-out"; notice?: string }
  | { kind: "signed-in"; user: SessionUser };

let memoryToken: string | null = null;

function storage(): Storage | null {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null;
  }
}

export function sessionToken(): string | null {
  try {
    return storage()?.getItem(KEY) ?? memoryToken;
  } catch {
    return memoryToken;
  }
}

export function setSessionToken(token: string | null): void {
  memoryToken = token;
  try {
    const store = storage();
    if (!store) return;
    if (token) store.setItem(KEY, token);
    else store.removeItem(KEY);
  } catch {
    // Private mode or blocked storage: the in-memory copy still works for this tab.
  }
}

type Listener = () => void;
const lostListeners = new Set<Listener>();

/** Called when the server answers 401 to an API call: the session is gone or was never there. */
export function onSessionLost(listener: Listener): () => void {
  lostListeners.add(listener);
  return () => lostListeners.delete(listener);
}

/** Path of a same-origin `/api/` call, else null. A full URL must match `origin`. */
export function apiPath(input: string, origin: string | undefined): string | null {
  let path: string;
  if (input.startsWith("/") && !input.startsWith("//")) {
    path = input;
  } else {
    try {
      const url = new URL(input);
      if (!origin || url.origin !== origin) return null;
      path = url.pathname;
    } catch {
      return null;
    }
  }
  return path === "/api" || path.startsWith("/api/") ? path : null;
}

function urlOf(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  return input.url;
}

type FetchFn = typeof fetch;
type FetchHost = { fetch: FetchFn };

const WRAPPED = Symbol.for("dms.sessionFetch");

/** Wrap `host.fetch` once. Tests pass their own host and origin. */
export function installSessionFetch(
  host: FetchHost = globalThis,
  origin: string | undefined = globalThis.location?.origin,
): void {
  const current = host.fetch as FetchFn & { [WRAPPED]?: true };
  if (current[WRAPPED]) return;
  const inner = current.bind(host);
  const wrapped = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = apiPath(urlOf(input), origin);
    if (path === null) return inner(input, init);
    const token = sessionToken();
    let sent = false;
    let nextInit = init;
    if (token) {
      const headers = new Headers(
        init?.headers ?? (typeof Request !== "undefined" && input instanceof Request ? input.headers : undefined),
      );
      if (!headers.has("authorization")) {
        headers.set("Authorization", `Bearer ${token}`);
        sent = true;
      }
      nextInit = { ...init, headers };
    }
    const res = await inner(input, nextInit);
    const keep =
      path.startsWith("/api/v1/auth/login") ||
      path.startsWith("/api/v1/auth/providers") ||
      path.startsWith("/api/v1/auth/guest-demo") ||
      path.startsWith("/api/v1/auth/oidc/");
    if (res.status === 401 && !keep) {
      if (sent) setSessionToken(null);
      for (const listener of lostListeners) listener();
    }
    return res;
  }) as FetchFn & { [WRAPPED]?: true };
  wrapped[WRAPPED] = true;
  host.fetch = wrapped;
}

function isUser(body: unknown): body is SessionUser {
  if (!body || typeof body !== "object") return false;
  const row = body as Record<string, unknown>;
  return typeof row.user_id === "string" && typeof row.email === "string" && row.email.includes("@");
}

/** Ask the server who this is. 404 means it has no sign-in, so nothing changes. */
export async function readSession(): Promise<SessionState> {
  let res: Response;
  try {
    res = await fetch("/api/v1/auth/me");
  } catch {
    return { kind: "off" };
  }
  if (res.status === 401) {
    setSessionToken(null);
    return { kind: "signed-out" };
  }
  if (!res.ok) return { kind: "off" };
  const body = (await res.json().catch(() => null)) as unknown;
  return isUser(body) ? { kind: "signed-in", user: body } : { kind: "off" };
}

/** Plain words for a refused sign-in. */
export function signInMessage(status: number, code: string | null): string {
  if (code === "company_required") return "You belong to more than one company. Type your company code.";
  if (code === "guest_demo_disabled" || code === "guest_demo_space_unconfigured" || code === "guest_demo_space_missing") {
    return "The guest demo is not available.";
  }
  if (status === 401 || code === "auth_required") {
    return "That email and password do not match. Check them and try again.";
  }
  if (status === 422) return "Type your email and your password.";
  return "Sign-in is not working right now. Try again in a minute.";
}

export class SignInError extends Error {
  constructor(
    message: string,
    readonly code: string | null,
  ) {
    super(message);
  }
}

export async function signIn(email: string, password: string, company?: string): Promise<SessionUser> {
  let res: Response;
  try {
    res = await fetch("/api/v1/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password, ...(company ? { company } : {}) }),
    });
  } catch {
    throw new SignInError(signInMessage(0, null), null);
  }
  return takeSession(res);
}

export type AuthProvider = {
  id: string;
  label: string;
  configured: boolean;
};

export type AuthProviders = {
  providers: AuthProvider[];
  guest_demo: { enabled: boolean };
};

const NO_PROVIDERS: AuthProviders = { providers: [], guest_demo: { enabled: false } };

/** Configured SSO buttons and whether guest demo is on. Missing env names stay off the page. */
export async function readAuthProviders(): Promise<AuthProviders> {
  let res: Response;
  try {
    res = await fetch("/api/v1/auth/providers");
  } catch {
    return NO_PROVIDERS;
  }
  if (!res.ok) return NO_PROVIDERS;
  const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
  const raw = Array.isArray(body?.providers) ? body.providers : [];
  const providers: AuthProvider[] = [];
  for (const row of raw) {
    if (!row || typeof row !== "object") continue;
    const item = row as Record<string, unknown>;
    if (typeof item.id !== "string" || typeof item.label !== "string") continue;
    if (item.configured !== true) continue;
    providers.push({ id: item.id, label: item.label, configured: true });
  }
  const guest = body?.guest_demo;
  const enabled =
    guest !== null &&
    typeof guest === "object" &&
    (guest as { enabled?: unknown }).enabled === true;
  return { providers, guest_demo: { enabled } };
}

export function oidcStartHref(providerId: string, origin: string): string {
  const redirect = `${origin}/api/v1/auth/oidc/${encodeURIComponent(providerId)}/callback`;
  return `/api/v1/auth/oidc/${encodeURIComponent(providerId)}/start?redirect_uri=${encodeURIComponent(redirect)}`;
}

async function takeSession(res: Response): Promise<SessionUser> {
  const body = (await res.json().catch(() => null)) as Record<string, unknown> | null;
  if (!res.ok) {
    const detail = body?.detail as { code?: unknown } | undefined;
    const code = typeof detail?.code === "string" ? detail.code : null;
    throw new SignInError(signInMessage(res.status, code), code);
  }
  const token = typeof body?.token === "string" ? body.token : "";
  if (token) setSessionToken(token);
  const who = await readSession();
  if (who.kind !== "signed-in") throw new SignInError(signInMessage(res.status, null), null);
  return who.user;
}

export async function signInGuest(): Promise<SessionUser> {
  let res: Response;
  try {
    res = await fetch("/api/v1/auth/guest-demo", { method: "POST" });
  } catch {
    throw new SignInError(signInMessage(0, null), null);
  }
  return takeSession(res);
}

/** End the session here and on the server. The local token goes even if the server call fails. */
export async function signOut(): Promise<void> {
  try {
    await fetch("/api/v1/auth/logout", { method: "POST" });
  } catch {
    // Offline: the token still leaves this browser below.
  } finally {
    setSessionToken(null);
  }
}
