import { createContext, useCallback, useContext, useEffect, useState, type FormEvent, type ReactNode } from "react";
import {
  SignInError,
  oidcStartHref,
  onSessionLost,
  readAuthProviders,
  readSession,
  signIn,
  signInGuest,
  signOut,
  type AuthProviders,
  type SessionState,
  type SessionUser,
} from "@/lib/session";

/**
 * STUDIO-SIGNIN-01: when the server has sign-in on (DMS_SSO=1), nothing else
 * loads until a person signs in. When it is off, the app shows as before.
 */

type SessionApi = { user: SessionUser; signOut: () => void };

const SessionContext = createContext<SessionApi | null>(null);

/** The signed-in person, or null when sign-in is off. */
export function useSession(): SessionApi | null {
  return useContext(SessionContext);
}

export const SESSION_ENDED = "You were signed out. Sign in again to carry on.";

export function SignInGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>({ kind: "checking" });

  useEffect(() => {
    let live = true;
    void readSession().then((next) => {
      if (live) setState(next);
    });
    const stop = onSessionLost(() => {
      setState((prev) =>
        prev.kind === "signed-in" ? { kind: "signed-out", notice: SESSION_ENDED } : prev,
      );
    });
    return () => {
      live = false;
      stop();
    };
  }, []);

  const leave = useCallback(() => {
    void signOut().then(() => setState({ kind: "signed-out" }));
  }, []);

  if (state.kind === "checking") return null;
  if (state.kind === "signed-out") {
    return (
      <SignInGateForm
        notice={state.notice}
        onSignedIn={(user) => setState({ kind: "signed-in", user })}
      />
    );
  }
  if (state.kind === "off") return <>{children}</>;
  return (
    <SessionContext.Provider value={{ user: state.user, signOut: leave }}>
      {children}
    </SessionContext.Provider>
  );
}

function SignInGateForm({
  notice,
  onSignedIn,
}: {
  notice?: string;
  onSignedIn: (user: SessionUser) => void;
}) {
  const [providers, setProviders] = useState<AuthProviders | null>(null);
  useEffect(() => {
    let live = true;
    void readAuthProviders().then((next) => {
      if (live) setProviders(next);
    });
    return () => {
      live = false;
    };
  }, []);
  return (
    <SignInView
      notice={notice}
      onSignedIn={onSignedIn}
      providers={providers ?? { providers: [], guest_demo: { enabled: false } }}
    />
  );
}

export function SignInView({
  notice,
  onSignedIn,
  askCompany = false,
  providers = { providers: [], guest_demo: { enabled: false } },
}: {
  notice?: string;
  onSignedIn: (user: SessionUser) => void;
  askCompany?: boolean;
  providers?: AuthProviders;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [company, setCompany] = useState("");
  const [needCompany, setNeedCompany] = useState(askCompany);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const sso = providers.providers.filter((p) => p.configured);
  const guestOn = providers.guest_demo.enabled;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await signIn(email.trim(), password, needCompany ? company.trim() : undefined));
    } catch (err) {
      if (err instanceof SignInError && err.code === "company_required") setNeedCompany(true);
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const guest = async () => {
    setBusy(true);
    setError(null);
    try {
      onSignedIn(await signInGuest());
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="flex min-h-[100dvh] items-center justify-center bg-[var(--color-paper)] px-4">
      <form
        data-testid="sign-in-form"
        onSubmit={(e) => void submit(e)}
        className="w-full max-w-sm border border-[var(--color-line)] bg-[var(--color-panel)] p-6"
      >
        <h1 className="text-2xl font-semibold text-[var(--color-ink)]">Sign in to Netie</h1>
        <p className="mt-2 text-sm text-[var(--color-ink-muted)]">
          Use the email and password your company gave you.
        </p>
        {notice && (
          <p data-testid="sign-in-notice" className="mt-3 text-sm text-[var(--color-ink)]">
            {notice}
          </p>
        )}
        <label className="mt-5 block text-sm text-[var(--color-ink)]">
          Email
          <input
            type="email"
            required
            autoComplete="username"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            data-testid="sign-in-email"
            className="mt-1 block h-11 w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-3 text-base"
          />
        </label>
        <label className="mt-4 block text-sm text-[var(--color-ink)]">
          Password
          <input
            type="password"
            required
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            data-testid="sign-in-password"
            className="mt-1 block h-11 w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-3 text-base"
          />
        </label>
        {needCompany && (
          <label className="mt-4 block text-sm text-[var(--color-ink)]">
            Company code
            <input
              required
              autoComplete="off"
              value={company}
              onChange={(e) => setCompany(e.target.value)}
              data-testid="sign-in-company"
              className="mt-1 block h-11 w-full border border-[var(--color-line)] bg-[var(--color-surface)] px-3 text-base"
            />
          </label>
        )}
        {error && (
          <p role="alert" data-testid="sign-in-error" className="mt-4 text-sm text-[var(--color-danger)]">
            {error}
          </p>
        )}
        <button
          type="submit"
          disabled={busy || !email.trim() || !password}
          data-testid="sign-in-submit"
          className="mt-5 h-11 w-full border border-[var(--color-accent)] bg-[var(--color-accent)] text-sm font-medium text-white max-lg:text-[var(--color-on-accent)] hover:opacity-90 disabled:opacity-50"
        >
          {busy ? "Signing in…" : "Sign in"}
        </button>
        {sso.length > 0 && (
          <div className="mt-5 space-y-2" data-testid="sign-in-sso">
            {sso.map((item) => (
              <a
                key={item.id}
                href={origin ? oidcStartHref(item.id, origin) : "#"}
                data-testid={`sign-in-${item.id}`}
                className="flex h-11 w-full items-center justify-center border border-[var(--color-line)] bg-[var(--color-surface)] text-sm text-[var(--color-ink)] hover:opacity-90"
              >
                Continue with {item.label}
              </a>
            ))}
          </div>
        )}
        {guestOn && (
          <button
            type="button"
            disabled={busy}
            onClick={() => void guest()}
            data-testid="sign-in-guest-demo"
            className="mt-3 h-11 w-full border border-[var(--color-line)] bg-[var(--color-surface)] text-sm text-[var(--color-ink)] hover:opacity-90 disabled:opacity-50"
          >
            Try Guest Demo
          </button>
        )}
      </form>
    </main>
  );
}
