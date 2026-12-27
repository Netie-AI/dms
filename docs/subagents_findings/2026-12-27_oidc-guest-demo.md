# OIDC discovery, PKCE, cookies, guest demo

Keywords: OIDC, PKCE, DMS_SSO, Google, Entra, Okta, guest demo, DMS_GUEST_DEMO_ENABLED, trycloudflare, HttpOnly

PREFLIGHT: HIT (ready-02-auth). OIDC start/callback, state, nonce, and OpenVault `cred_ref` were on file. Gaps: no PKCE, no providers discovery (opaque `oidc_not_configured`), secrets only via cred_ref, no session cookies, no opt-in guest demo isolation.

`GET /v1/auth/providers` lists configured Google / Entra / Okta (missing env *names* only). Client secrets from `DMS_OIDC_<NAME>_CLIENT_SECRET` or OpenVault `CRED_REF`. Authorize uses PKCE S256, `state`, `nonce`. Callback requires the `dms_oidc_state` cookie. Redirect URI is same-origin callback unless `DMS_OIDC_REDIRECT_URIS` (exact allowlist); plain `http://` is loopback only. Session cookie is HttpOnly, SameSite=Lax, Secure on HTTPS or `X-Forwarded-Proto: https` (`X-Forwarded-Proto: http` cannot strip it).

`DMS_GUEST_DEMO_ENABLED=1` (digit 1 only) plus `DMS_GUEST_DEMO_SPACE_ID`. Off: `POST /v1/auth/guest-demo` is 403 and the button is hidden. On: each click mints its own 30-minute viewer pinned to that Space; admin, gov, connect, audit, chat export, feedback, runs, Studio SQL, and key routes are 403 `guest_demo_forbidden`. Not PASS: live IdP round-trip unmeasured.
