/**
 * A visible stamp when a local test stand-in answered instead of a real model.
 *
 * OpenVault's NETIE_PROVIDER seam credits an Anthropic hop to the process that
 * answered: `served_provider` is "mock" (fixture replay) or "claude-cli" (a
 * local `claude -p` on a developer's plan login). Neither may ever look like a
 * product answer, so the badge sits above the answer, not inside Details, and
 * cannot be collapsed. Real providers (api is stamped "anthropic", and every
 * free provider) render nothing here: production answers do not change.
 */

const TEST_PROVIDERS: Record<string, string> = {
  mock: "fixture replay, not a model",
  "claude-cli": "local plan login, never for customers",
};

export function testProviderOf(envelope: object | null | undefined): string | null {
  if (!envelope) return null;
  const raw = (envelope as Record<string, unknown>).served_provider;
  const provider = typeof raw === "string" ? raw.trim().toLowerCase() : "";
  return provider in TEST_PROVIDERS ? provider : null;
}

export function TestProviderBadge({ envelope }: { envelope: object | null | undefined }) {
  const provider = testProviderOf(envelope);
  if (!provider) return null;
  return (
    <p
      data-testid="test-provider-badge"
      role="status"
      className="mb-2 inline-block border border-[var(--color-ink)] bg-[var(--color-paper)] px-2 py-0.5 text-xs font-semibold uppercase tracking-[0.08em] text-[var(--color-ink)]"
    >
      PROVIDER: {provider} · {TEST_PROVIDERS[provider]}
    </p>
  );
}
