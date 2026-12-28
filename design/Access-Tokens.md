# Design: Playwright Access Tokens (AI Testing)

**Status:** Proposed (not implemented) — decisions taken in §12
**Date:** 2026-12-28 (revised — objective clarified: whole-site browser testing, not a bearer API)
**Scope:** A self-service page at `/account/tokens/` where a `can_use_tools` user generates a temporary, revocable, scopable token for an AI agent driving Playwright (the Playwright MCP browser at `http://localhost:8931/mcp` against `https://www.schleising.net`). The agent exchanges the token once for a normal browser session cookie, then browses, clicks, and submits forms like a signed-in user — including nginx-gated tool/Overseerr subdomains and the AI chat. The full token is shown exactly once.

## 1. Goal and why a bearer token is not enough

- **Whole-site browser testing.** The agent must drive real pages in a real browser: navigate, read the accessibility tree, click, type, submit forms, and cross subdomains. A bearer token cannot do this — plain navigations (`page.goto`, link clicks) carry no `Authorization` header, and the Playwright MCP surface has no `addCookies` / `extraHTTPHeaders` tool. The only MCP-friendly way to authenticate a browser is a **server-set cookie**.
- **No passkeys in automation.** Browser sign-in is passkey-only (`/account/webauthn/...`). Playwright MCP cannot complete a WebAuthn ceremony. The token is the machine-credential substitute for the passkey.
- **Temporary, revocable, scopable.** Server-enforced expiry (presets only, 1-day hard cap), revocable at any time with effect on the next request (including already-exchanged sessions — see §5), and scopes clamped at issuance and re-intersected with live user rights on every request.
- **Show-once secret.** The full secret is displayed only on the creation response. It is never stored, logged, put in a URL, or shown again.
- **No stored browser state.** `storageState` export/import is rejected: MCP browser state lives in the Docker container and is not importable through the MCP tools, and a harvested `storageState` file would be a reusable credential. The exchange (§6) mints a fresh, server-tracked session each time.

### Non-goals (v1)

- **No bearer-token API auth.** Tokens are not accepted as `Authorization: Bearer …` anywhere. The football API key (`scripts/generate_football_api_key.py`) remains the separate programmatic-API precedent. Browser exchange is the only consumption path.
- **No token-created tokens.** Token sessions cannot create, list, or revoke tokens, and cannot use user-management or other admin surfaces (§6.3). Creation/revocation require a passkey cookie session + CSRF, so a leaked token cannot mint or escalate.
- **No refresh / sliding expiry / rotation.** A token lives until `expires_at` or revocation. An exchanged JWT expires at the earlier of the token's expiry and the user's normal `token_expiry` (default 3 days).
- **No per-endpoint scopes.** Scopes map 1:1 onto the existing permission booleans (§3).

## 2. Current state (what this builds on)

| Piece | Where | Relevance |
| --- | --- | --- |
| User rights | `website/account/user_model.py:22-30` — `User.can_use_tools`, `can_use_overseerr`, `ai_available`, `token_expiry` (default 3 days) | The three scope values; `token_expiry` caps exchanged JWTs. |
| Right helpers | `website/account/nginx_auth.py:14-35` — `user_can_use_tools`, `user_can_use_overseerr`, `user_can_use_ai` | Reused for issuance clamping and per-request scope checks. |
| Session auth | `website/account/admin.py` — `CookieOAuth2PasswordBearer` reads the `token` cookie; `create_access_token` (HS256 JWT); `_set_login_cookie` (`_create_access_token_for_user` + `secure`/`httponly`/`samesite=lax`/`path=/`, domain `.schleising.net` via `website/utils/cookie_policy.py:cookie_domain_for_request`); `get_current_user` / `get_current_active_user` (global dependency in `website/index.py:204-206` sets `request.state.user`) | The exchange reuses `_set_login_cookie` mechanics with extra JWT claims (§5). |
| Nginx gate | `GET /account/nginx-auth/?require=tools\|overseerr` (`website/account/router.py:1973-2004`) — reads the cookie via the global dependency, live-re-reads the user, returns 200 + `X-Website-*` headers or 401/403 | No nginx change needed: exchanged sessions present the same `token` cookie the `auth_request` subrequest already forwards. |
| AI guard | `website/ai/router.py` — `require_ai_user()` resolves `request.state.user` | Becomes scope-aware for token sessions (§6.2). |
| Management guard | `website/utils/user_management_access.py` — `require_user_management_access()` (404 for non-`can_use_tools`) | Reused for the token page. |
| CSRF | `website/account/csrf.py` — `validate_csrf` (double-submit cookie + header/form token, same-origin check) | Required on all token-management POSTs. The exchange endpoint is the one deliberate exception (§6.1). |
| API-key precedent | `scripts/generate_football_api_key.py` + `website/football/chatbot_history_api.py` | Format `fha_<8-hex>_<secret>`, bcrypt hash only in MongoDB, `last_used_at`/`use_count`, `is_active` flag. Generalised here to user-owned tokens. |
| DB access | `website/account/__init__.py` — Motor collections off `mongodb` (`web_database`) | Add one collection the same way (§4). |
| UI pattern | `website/templates/account/users.html` — server-rendered, checkbox presence-means-true forms | The token page follows it exactly. |

## 3. Scope model

Scopes are the permission booleans, by name:

| Scope value | Maps to | Helper | Downstream surface |
| --- | --- | --- | --- |
| `tools` | `User.can_use_tools` | `user_can_use_tools` | Tool subdomains via the nginx `auth_request` gate (`require=tools`) |
| `overseerr` | `User.can_use_overseerr` | `user_can_use_overseerr` | `overseerr.schleising.net` via the nginx gate (`require=overseerr`) |
| `ai` | `User.ai_available` | `user_can_use_ai` | `/ai/*` (chat UI) via `require_ai_user` |

`authenticated` (being signed in at all — public pages, feeds, account pages) is **not** a scope: any valid token grants a signed-in session. Scopes only gate the privileged surfaces above.

Rules:

1. **Issuance clamping.** The create handler intersects the submitted scopes with the *target user's live* rights. A scope the target does not hold is a 422 (per-scope message), not silently dropped. Zero scopes and unknown scope values are also 422.
2. **Use-time re-check.** On every request authenticated via an exchanged session, the token's stored scopes are intersected with the *current* user's rights again (§5). A permission revoked after issuance, a disabled account, or a revoked/expired token stops access immediately.
3. **Passkey sessions bypass scope checks** — today's behaviour, untouched. Scope enforcement applies only when `request.state.auth_method == "playwright_token"`.
4. **Management is not a scope.** Even a token with all three scopes cannot reach `/account/users/*`, `/account/tokens/*`, or system-notification management. Those require a passkey session (`auth_method == "cookie"`, §6.3) — otherwise a leaked token would be a full admin credential.

## 4. Token model and storage

New collection `access_tokens` in `web_database`, registered in `website/account/__init__.py` as `access_token_collection`. New module `website/account/access_tokens.py` (models, generation, verification, session helpers) plus routes in `website/account/router.py` under the existing `account_router` (prefix `/account`). No new top-level router, so no `website/index.py` change for registration.

### Format

```
wst_<token_id>_<secret>
```

- `token_id`: `secrets.token_hex(4)` — 8 hex characters (lookup key only; shown in the list page as the full fingerprint `wst_<token_id>…` — e.g. `wst_9f2ac41d…` — not secret, and useful for correlating exchange failures in server logs. §6.2 uses the same form everywhere).
- `secret`: `secrets.token_urlsafe(32).rstrip("=")` — 256-bit, URL-safe.
- Validated with `^wst_([A-Za-z0-9]{8})_([A-Za-z0-9_-]{24,})$`, mirroring `API_KEY_PATTERN` in `website/football/chatbot_history_api.py:29`.


### Stored document

```python
class AccessToken(BaseModel):            # as stored in MongoDB (no plaintext anywhere)
    token_id: str                        # unique index
    username: str                        # owner (the user the token acts as); index {username: 1, created_at: -1}
    issued_by: str                       # username of the passkey session that created it
    name: str                            # owner-chosen label, 1-80 chars, stripped
    scopes: list[str]                    # subset of {"tools", "overseerr", "ai"}
    secret_hash: str                     # bcrypt.hashpw(secret, gensalt()) — only the secret is hashed
    created_at: datetime                 # UTC
    expires_at: datetime                 # UTC; index {expires_at: 1}
    last_used_at: datetime | None = None
    use_count: int = 0                   # incremented on each successful exchange
    revoked_at: datetime | None = None   # None = not revoked

class AccessTokenPublic(BaseModel):      # what list / detail responses ever show
    token_id: str
    username: str
    issued_by: str
    name: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    use_count: int
    revoked: bool
```

- The plaintext secret exists only in a local variable during the create handler and in the show-once response's template context (§7). Never written to MongoDB, a file, a log line, a URL, or a cookie.
- Indexes via `ensure_access_token_indexes()` following the existing `ensure_*_indexes` pattern (e.g. `website/ai/store.py:ensure_ai_indexes`, called from `website/index.py` lifespan): unique on `token_id`, `{username: 1, created_at: -1}`, `{expires_at: 1}`. Expired documents are **not** auto-deleted in v1 (visible as expired history); cleanup is a phase-2 option.
- Cap: at most **10 non-revoked, unexpired tokens per owner** (422 beyond). Counted from live state at creation.
- Lifetimes are preset-only (form select, server-enforced): `1 hour`, `24 hours` (default). Hard cap `MAX_TOKEN_LIFETIME_SECONDS = 24 * 3600` (1 day) enforced regardless of submitted value. No indefinite option.
- **Reusable within its lifetime, not single-use.** Each exchange mints a fresh JWT; revocation kills all of them at once via the per-request check in §5. Single-use would force Steve to hand the agent a new secret on every browser restart and would not improve security (the secret itself is the credential).


## 5. Session issuance and per-request enforcement

### Exchange

`POST /account/playwright/exchange/` (§6.1) verifies the presented `wst_…` token exactly like the football key check:

1. Parse `token_id` / `secret`; look up `{token_id, revoked_at: None}`; require `expires_at > now (UTC)`. Unknown/expired/revoked → `401`.
2. `bcrypt.checkpw(secret, secret_hash)` → failure is `401`. Unknown `token_id`s are rejected by step 1 before any bcrypt work, so only a guess of a *real* `token_id` (not secret, see §4) reaches the expensive check — which is why the step-2 call runs off the event loop (`asyncio.to_thread`) and the §6.1 rate limiter counts failures per client IP.
3. Load the live user by `username`; missing or `disabled` → `401`.
4. Mint a JWT with the normal `_set_login_cookie` mechanics (same `token` cookie, `secure`/`httponly`/`samesite=lax`/`path=/`, domain `.schleising.net` when applicable) but with extra claims:
   - `sub` — username (as today)
   - `exp` — **min(`user.token_expiry`, `token.expires_at - now`)** (never longer than either)
   - `amr` — `["playwright_token"]` (passkey sessions keep `amr: ["webauthn"]` if present, else no `amr` claim at all — absence means cookie/passkey, preserving today's behaviour for all existing sessions)
   - `tid` — `token_id` (the revocation handle)
   - `scopes` — the token's stored scopes at exchange time (snapshot for display/debugging only; never trusted for authorisation)
5. Bump `last_used_at` / `use_count`. Respond `204` with `Cache-Control: no-store`.

### Per-request enforcement

`get_current_user` (`website/account/admin.py`) gains `request: HTTPConnection` and, when the decoded JWT carries `tid`:

1. Fetch the `access_tokens` document by `token_id`. Missing, `revoked_at` set, `expires_at <= now`, or `username != sub` → return `None` (anonymous). This is what makes revocation and expiry kill **already-exchanged** sessions on their next request, not just new exchanges.
2. Otherwise set `request.state.auth_method = "playwright_token"`, `request.state.playwright_token_id = tid`, and `request.state.session_scopes = token.scopes ∩ live-user rights` (recomputed per request). Passkey sessions set `auth_method = "cookie"` and `session_scopes = None`.

`get_current_active_user` is otherwise unchanged (disabled → anonymous).

**Cost note.** Every request from an exchanged session adds one `access_tokens` point lookup to the live-user lookup that already happens, and `nginx_auth_gate` (`auth_request` subrequests) triggers it for every asset/API call on gated subdomains. Accepted for a single AI agent driving one browser: `token_id` has a unique index, so the lookup is a fast point query. If the feature ever becomes multi-agent / high-traffic, revisit with a short-lived cache — but a cache would delay revocation, which is the point of the per-request check, so it is not added in v1.

Guards consult the new state via helpers in `website/account/access_tokens.py`:

- `session_scope_allowed(request, scope)` — `True` for cookie sessions (existing right checks still apply); for token sessions, `scope in request.state.session_scopes`.
- `is_playwright_session(request)` / `require_cookie_session(request)` — for the management surfaces in §6.3.

Guard touch-points (all small):

- **Nginx gate** (`nginx_auth_gate`): `tools`/`overseerr` decided by `session_scope_allowed` instead of the bare right helpers. Response headers (`X-Website-Username`, flags) report the *effective* scopes, not the raw rights.
- **AI** (`require_ai_user`): cookie sessions unchanged; token sessions need `ai` in `session_scopes`, else the same redirect/403 as a logged-in user without `ai_available`.
- **`/webapps`** (`website/index.py`): `can_use_tools` / `can_use_overseerr` / `can_use_ai` template flags computed via `session_scope_allowed` so the page never links a token session to a subdomain it would be denied.
- Everything else keys off `request.state.user` (signed-in), which token sessions satisfy — that is the point: the whole site, minus the privileged surfaces and management.


## 6. Endpoints

### 6.1 Exchange — `POST /account/playwright/exchange/`

The only unauthenticated endpoint in the feature. JSON body only: `{"token": "wst_…"}`. The token secret itself is the credential, so:

- **No CSRF double-submit** (there is no prior cookie session to bind to) and **no `validate_csrf`**. Instead, require a same-origin request (reuse the origin/Referer/`Sec-Fetch-Site` logic from `website/account/csrf.py` as a standalone check) — this stops a malicious page from auto-submitting the form from a victim's browser in a way that would plant a session; an attacker still needs the secret itself.
- **No query-string / form / header variants.** Body only, so the secret never lands in URLs, access logs, browser history, or `Referer` headers.
- **Rate limiting:** per-IP in-memory **failure** counter in the style of `signup_attempts_by_ip` in `website/account/router.py` — 10 failures / 5 minutes → `429`. The key must be the real client IP, not `127.0.0.1`: resolve it with `client_ip_for_request()` from `website/utils/client_ip.py` (the same trusted-proxy-aware `X-Real-IP` / `X-Forwarded-For` resolution the `RealIPMiddleware` in `website/index.py` uses — nginx sets `X-Real-IP $remote_addr`, and forwarded headers are honoured only when the peer is a trusted proxy). Keying on the raw peer would let one bad attempt rate-limit every visitor. A successful exchange clears that IP's failure counter; only failures count, so a legitimate agent that typos once is not throttled by its own successes. Log `token_id` + coarse reason only, never the secret or header values.
- **Any already-authenticated session is rejected** (409), whether it arrived via a passkey cookie or a previous token exchange (`request.state.user is not None`): exchanging while already signed in would silently swap sessions mid-flight. The agent must exchange from a fresh, unauthenticated context.
- **CSRF interaction:** the exchange neither sets nor reads a CSRF cookie and leaves no other state behind — it only sets the normal `token` cookie. From then on the agent is an ordinary cookie session: forms that require CSRF go through `validate_csrf` exactly as they would for a passkey session (the page-embedded `csrf_token` field / cookie pair), which is expected and correct for browser testing. The standalone `is_same_origin_request()` check must accept `Sec-Fetch-Site: same-origin` on its own, even when `Origin`/`Referer` are absent — a `page.evaluate(fetch(...))` from a page on `www.schleising.net` sends `Origin` and `Sec-Fetch-Site: same-origin`, but the helper must not depend on the latter being accompanied by the former.
- Success: `204`, `Cache-Control: no-store`, `Set-Cookie: token=…` as in §5. Failure: uniform `401` (no distinction between unknown/expired/revoked/bad-secret).

Agent flow (documented for the Playwright operator, e.g. in the README):

```js
// One time, from a fresh browser context, on www.schleising.net:
await page.evaluate(async (token) => {
  const res = await fetch('/account/playwright/exchange/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token }),
    credentials: 'same-origin',
  });
  if (!res.ok) throw new Error(`exchange failed: ${res.status}`);
}, 'wst_…');
// From here on: ordinary navigation, clicks and form submits — the
// HttpOnly cookie carries the session across .schleising.net.
```

### 6.2 Management — session-authenticated only

All under `account_router` (`/account`), passkey cookie session + CSRF on every POST (hidden `csrf_token` form field, as in `users.html`). A token session hitting any of these gets the same 404 as a non-`can_use_tools` user (`require_user_management_access()` plus `require_cookie_session()`).

| Route | Method | Behaviour |
| --- | --- | --- |
| `/account/tokens/` | GET | List tokens the caller owns **and** tokens they issued for others (`AccessTokenPublic` only — never secret/hash). Shows name, owner, `wst_<id>…` fingerprint, scope badges, created/expires, last used, use count, status (active / expired / revoked). Link to create. |
| `/account/tokens/create/` | POST | Form: `username` (select of all users, defaulting to the caller — admin issuance, see below), `name` (text, required), `scopes` (multi-select checkboxes `tools` / `overseerr` / `ai`, presence-means-true), `duration` (select: 1h / 24h). Validates §3/§4 rules against the *target's* live rights. On success renders the **show-once page** (§7) with `Cache-Control: no-store`. |
| `/account/tokens/<token_id>/revoke/` | POST | Allowed for the token's owner **or** its issuer (`issued_by`). Sets `revoked_at = now` (idempotent). Then 303 back to the list. |

**Why admin issuance in v1:** the whole-site test account should be a *dedicated* user (e.g. `ai-test`) with all rights granted, so testing never touches Steve's real session. Steve creates that user on the existing user-management page, then issues tokens for it from `/account/tokens/` without a passkey for the test account. Self-issuance (target = caller) remains the common case.

**Admin issuance is gated only by `can_use_tools` in v1 — a known, accepted risk.** `can_use_tools` currently implies trusted-admin status (it also gates user management), so both self- and admin issuance sit behind it. If `can_use_tools` is ever granted to a non-admin (e.g. a friend who only needs a tool subdomain), admin issuance must be split from self-issuance — e.g. a dedicated admin flag or an explicit issuer allowlist — so such a user cannot mint a token for Steve's account or `ai-test`. Recorded here as a follow-up trigger, not a v1 blocker.

### 6.3 Explicitly excluded surfaces

Passkey-cookie sessions only (token sessions get 404, like a non-`can_use_tools` user):

- `/account/users/*`, `/account/tokens/*`, system-notification management — via `require_cookie_session()` added to `require_user_management_access` and `website/utils/system_notifications_access.py`.
- **Passkey / account mutation:** `/account/webauthn/register/*`, `recovery/*`, and `migrate/*` (registering, replacing, or deleting a credential for the token's owner — including `ai-test` itself) must `require_cookie_session()`. Read-only account pages stay available. There is currently no self-service POST changing `token_expiry` or email, but any future account-settings mutation under `/account/` must be passkey-only for the same reason — token sessions must never be able to change the account they impersonate.
- **Logout is the deliberate exception:** `GET /account/logout/` may be used by a token session. It already only clears the browser's `token` cookie (`_delete_auth_cookie`) and never touches MongoDB, so it cannot revoke the underlying `wst_` token — a re-exchange remains possible, which is fine and even useful for testing logout flows. No change.

## 7. Show-once page

- Rendered directly as the response to the create POST (no redirect — a redirect would lose the secret and risk it landing in browser history / `Referer`).
- Contains the full token in a read-only field plus a copy button (enhancement-only JS; selectable/copyable by hand with JS disabled).
- Prominent warning: *"Copy this token now. It will not be shown again. If you lose it, revoke it and create a new one."*
- `Cache-Control: no-store, private`. The token is never echoed in any later template, JSON payload, error message, or log line.
- Includes the §6.1 exchange snippet with a placeholder for the new token, so Steve can hand the agent a copy-pasteable flow rather than a bare secret.

## 8. Security considerations

- **Storage:** bcrypt hash of the secret only (`bcrypt.gensalt()`, as passwords and football keys). A DB leak yields hashes, not usable tokens; `token_id` alone is useless without the 256-bit secret.
- **Scope safety:** issuance clamping + per-request re-intersection (§3, §5). Disabling the user or revoking a permission kills the token for that scope immediately; revoking the token kills all exchanged sessions on their next request.
- **Session binding:** exchanged JWTs expire at `min(user.token_expiry, token.expires_at - now)` and carry `tid`/`amr` so they are distinguishable from passkey sessions everywhere it matters. No existing JWT is affected (no `tid` claim → today's path).
- **Management isolation:** token sessions cannot mint, enumerate, revoke, or administer users (§6.3). A leaked token is bounded by one owner's live rights, for at most 1 day, and is revocable instantly.
- **Exchange abuse:** same-origin check + per-IP failure rate limiting keyed on the resolved client IP (never the proxy peer) + uniform `401`s + no secret in URLs/logs + `bcrypt.checkpw` off the event loop (§6.1).
- **Transport:** HTTPS-only site; the secret travels only in the JSON body and the single no-store creation response.


## 9. Implementation plan (files)

| File | Change |
| --- | --- |
| `website/account/access_tokens.py` | **New.** Pydantic models (§4), `ALL_SCOPES`, duration presets/cap, `generate_access_token()`, `verify_access_token()`, `ensure_access_token_indexes()`, `session_scope_allowed()`, `is_playwright_session()`, `require_cookie_session()`, exchange failure rate limiter. |
| `website/account/__init__.py` | Register `access_token_collection`. |
| `website/account/admin.py` | `get_current_user` gains `request: HTTPConnection`; `tid`-bearing JWTs verified against `access_tokens` (§5); set `auth_method` / `playwright_token_id` / `session_scopes`. `_set_login_cookie` gains optional `extra_claims` (and a `amr: ["webauthn"]` claim for passkey logins, so `amr` absence is no longer load-bearing for old sessions). |
| `website/account/router.py` | Four routes (§6): list, create, revoke, and `POST /playwright/exchange/` (same-origin check, `client_ip_for_request()` failure rate limiter, bcrypt via `asyncio.to_thread`, 409 for any authenticated session). Scope-aware `nginx_auth_gate`. `require_cookie_session()` on WebAuthn register/recovery/migrate handlers; logout unchanged. |
| `website/account/csrf.py` | Expose a standalone `is_same_origin_request(request)` helper for the exchange endpoint — `Sec-Fetch-Site: same-origin` accepted on its own (§6.1). |
| `website/utils/user_management_access.py`, `website/utils/system_notifications_access.py` | Add `require_cookie_session` check. |
| `website/ai/router.py` | `require_ai_user` scope-aware via `session_scope_allowed`. |
| `website/index.py` | Call `ensure_access_token_indexes()` in lifespan; `/webapps` flags via `session_scope_allowed`. |
| `website/templates/account/tokens.html` | **New.** List + create form (username select, scope checkboxes, duration select, CSRF hidden field), following `users.html`. |
| `website/templates/account/tokens_created.html` | **New.** Show-once page with the §6.1 exchange snippet. |
| `website/tests/test_access_tokens.py` | **New.** Tests (§10), collection mocked, following `test_nginx_auth.py` / `test_ai_chat.py` style. |
| `website/tests/test_nginx_auth.py` (extend) | Scope-aware gate cases for token sessions. |

No nginx changes, no new subdomains, no frontend framework — the whole design rides on the existing cookie domain and `auth_request` forwarding.

## 10. Testing and acceptance criteria

- Generation produces the `wst_<8hex>_<secret>` format; the stored document contains only a bcrypt hash (verifiable via `bcrypt.checkpw`, not the plaintext).
- Create with a scope the *target* lacks → 422; no scopes → 422; unknown scope → 422; duration above the cap → 422; 11th active token for an owner → 422.
- Exchange: valid token → `204` + `token` cookie whose JWT has `tid`/`amr`/`exp` capped at the token expiry; unknown id, bad secret, expired, revoked, disabled user → uniform `401`; cross-origin POST → `403`; **any** authenticated caller (passkey cookie or existing token session) → `409`; failures trip the per-IP `429` keyed on the forwarded client IP (not `127.0.0.1`), and a success clears that IP's counter; `Sec-Fetch-Site: same-origin` alone (no `Origin`/`Referer`) is accepted.
- Revocation: after revoke, the next request with an already-exchanged JWT is anonymous (401/redirect), and a fresh exchange fails. Expiry boundary: exchange usable at `expires_at - 1s`, rejected at `expires_at`.
- Scope re-check: token with `tools` only, owner later loses `can_use_tools` → nginx gate 403 and `/webapps` no longer lists tools; token without `ai` → AI guard denies while a cookie session is unaffected.
- Management isolation: token session → 404 on `/account/tokens/`, `/account/users/`, system notifications, and WebAuthn register/recovery/migrate; management POSTs without CSRF → rejected. Logout as a token session clears the cookie only — the `wst_` token still exchanges afterwards.
- List responses contain no secret and no hash; the create response contains the secret exactly once and no subsequent response contains it.

**Acceptance (Playwright, live site):** Steve creates a dedicated `ai-test` user with all rights, issues a 24h token scoped to `tools`+`overseerr`+`ai` for it, and hands the secret to the agent. In a fresh browser context the agent runs the §6.1 exchange, then — with no further credentials — opens `https://www.schleising.net/webapps/`, a tools subdomain (e.g. converter), `overseerr.schleising.net`, and `chat.schleising.net`, and submits a form. Steve revokes the token; the next navigation is anonymous. A user without `can_use_tools` sees 404 on `/account/tokens/`.

## 11. Rollout

1. Ship §4 + §6.2 (management page) with no exchange yet — tokens exist but nothing consumes them.
2. Add the exchange (§5, §6.1) and the per-request `tid` check; verify with a test token on the live site via Playwright MCP.
3. Wire the guard touch-points (§5) and confirm scope clamping live.
4. Create the dedicated `ai-test` user, issue its first token, announce to `can_use_tools` users; document the `wst_` format and the §6.1 snippet in `README.md` alongside the football key.

## 12. Decisions (taken 2026-12-28)

1. **Lifetime cap: 1 day.** Presets are `1 hour` and `24 hours` (default); `MAX_TOKEN_LIFETIME_SECONDS = 24 * 3600`. No 7-day or 30-day option.
2. **Discovery:** a link to `/account/tokens/` is added to the user-management page (`website/templates/account/users.html`), rendered server-side only when `request.state.user.can_use_tools` is true (Jinja conditional — no JavaScript gating).
3. **Dedicated test user:** a standing `ai-test` user with all three rights (`can_use_tools`, `can_use_overseerr`, `ai_available`). It is created by passkey registration on the live site (the only user-creation path; no API or script creates users), then all rights are granted via `/account/users/`. Tokens are issued for `ai-test` from `/account/tokens/` (admin issuance, §6.2).

