# Design: AI Chat Page

**Status:** Proposed (not implemented) — decisions in §14 resolved 2026-12-24 (revised: dedicated `chat.schleising.net` PWA, local model only); review findings (guard ordering, `max_tokens` enforcement, compaction coverage marker, background-task semantics, proxy-timeout gate, probe gate) applied 2026-12-26; second review (48k prefill-latency budget, shared-box auxiliary-work gate, background auto-title, `meta/muse-glimmer-1.5` default, ≥300s proxy timeouts) applied 2026-12-26
**Date:** 2026-12-24 (revised 2026-12-24)
**Scope:** A private, server-rendered AI chat **PWA** at **`https://chat.schleising.net/`** (not `/ai/` on `www.schleising.net`), extending `base.html`, modelled on Google Gemini / ChatGPT: a sidebar of the user's chats, a transcript, and a composer. Available **only** to logged-in users with the new `ai_available` right. All chats are private to their owner. Chats are stored in a **new MongoDB database** on the existing MongoDB server. The AI model is the **local Meta Muse Glimmer 1.5** model only — reached server-to-server via `https://ai.schleising.net/` (LM Studio) with an API key through its OpenAI-compatible API; the browser never contacts the model directly, and there is no OpenAI/cloud fallback. All AI requests and rendering are server-side; JavaScript is minimised, not eliminated. A per-user summary of past chats is maintained so the model learns about the user over time, while the context sent to the model is hard-capped at 48,000 estimated tokens (§6 — a prefill-latency ceiling for the 32GB M6 Mac mini, well below the model's window). FastAPI serves the app under the internal `/ai/` prefix; nginx maps `chat.schleising.net` onto that prefix and marks requests as web-app requests (see §2, §3.4).

## 1. Goal

- Only logged-in users with `ai_available = true` can use it. Anonymous users are redirected to login; logged-in users without the right get `403`.
- A user can have **multiple chats**. A chat is a titled conversation with a transcript of user and assistant messages. Chats are **private**: a query for another user's chat returns `404` (not `403`), so chat existence is not leaked.
- Chats persist in a new database, `ai_database`, on the existing MongoDB server (same host as `website/database/db_server.txt`, accessed through the shared Motor client).
- The model is reached only from FastAPI, over HTTPS, with a server-side API key. The key never appears in HTML, JavaScript, logs, or URLs.
- Sending a message is an ordinary HTML form POST followed by a `303` redirect back to the rendered chat page (Post/Redirect/Get). No JSON API, no `fetch` for sending, no client-side rendering of model output. With JavaScript disabled, the page is fully usable.
- The server keeps a **user profile summary** (facts the user has stated across chats) and a **per-chat summary** (compaction of older turns), both injected into the system prompt. The user can view, edit, and delete their profile summary.
- The total context sent to the model — system prompt + profile summary + chat summary + history + the new message + a reserved reply budget — is hard-capped at 48,000 estimated tokens (see §6).

### Decisions

| Decision | Choice | Rationale |
| --- | --- | --- |
| Right | New `ai_available: bool = False` field on `User` (`website/account/user_model.py`), granted via a checkbox on the user-management page (`/account/users/`), like `can_use_tools` / `can_use_overseerr` (see §12.1) | The existing rights are toggled by that page's `update_managed_user` handler. Missing field on old documents must read as `False` (`getattr` helper). |
| Access enforcement | Every `/ai/*` route declares three dependencies **in this exact order**: (1) `require_web_app` — non-web-app GETs `302` to `chat.schleising.net`, non-web-app POSTs `404` (and `404` for both methods on `manifest.webmanifest`/`sw.js`); (2) `require_ai_user` — resolves `request.state.user` (set by the global `get_current_active_user` dependency): anonymous → `303` to the `www` login with an absolute `chat.schleising.net` `next` (§9), logged-in without the right → `HTTPException(403)` (rendered as `403.html` for HTML GETs by the existing handler in `website/index.py`); (3) for POSTs only, `validate_csrf` (§8). The order is load-bearing: FastAPI runs dependencies in declaration order, so the web-app and rights checks must precede `validate_csrf` — otherwise a non-web-app POST without a token would `403` instead of `404`, and an anonymous POST without a token would `403` instead of `303` to login. `require_ai_user` is the only guard that consults `request.state.user` (soft auth — never a hard-auth dependency). | The guard is the enforcement (there is no nav link and no nginx gate). Ownership is re-checked on every chat load/write, not trusted from the URL. |
| Route prefix | Internal FastAPI prefix `/ai` (chat list, `chat/<chat_id>/`, `profile/`, `manifest.webmanifest`, `sw.js`); **publicly only** `https://chat.schleising.net/` (`/`, `/chat/<chat_id>/`, `/profile/`, …). nginx proxies the subdomain root onto `/ai/` and sets `X-Is-Web-App: 1`; templates build links from `ai_base_path` (`""` on the subdomain, `"/ai"` elsewhere) / `ai_root_path` (`"/"` vs `"/ai/"`), exactly as Units/Feeds/Cryptics do | Matches the per-feature `APIRouter(prefix=…)` + subdomain pattern. On `www.schleising.net`, `/ai/*` is not a public surface: GETs `302` to the equivalent `chat.schleising.net` URL, POSTs return `404` (see §8). |
| Storage | New database `ai_database`; collections `chats` (one document per chat, messages embedded) and `user_profiles` (one document per user, the cross-chat summary) | Embedded messages keep a transcript atomic for read/render and context building. See §5 for why a second collection is needed despite the singular "a collection" wording. |
| Send transport | HTML form POST → server calls the model → stores user + assistant messages → `303` to `{ai_base_path}/chat/<id>/#m-<message_id>` (public `/chat/<id>/#m-…`) | Server-side rendering, no JS required, no API-key exposure, back/forward safe. The cost is no token streaming in v1 (§3.3). |
| Model client | New `website/ai/client.py` using `httpx` (already in `fastapi/requirements.txt`), async, `Authorization: Bearer $AI_API_KEY`, base URL from `AI_BASE_URL` (default `https://ai.schleising.net`), model from `AI_MODEL` (default `meta/muse-glimmer-1.5` — slash form, as served; used only if it appears in `GET /v1/models` — see the probe gate in §10); every chat-completion request sends `max_tokens` (the §6 reserve for replies, smaller caps for title/compaction/profile calls) so the reply cannot outgrow the reserved budget. **Local LM Studio only**, via its OpenAI-compatible API (`POST /v1/chat/completions`, `GET /v1/models`) | Confirmed 2026-12-24: the model is the local Meta Muse Glimmer 1.5 served by LM Studio — "OpenAI-compatible" describes the API *shape* only. There is no OpenAI/cloud backend, no provider switch, and no fallback; if `ai.schleising.net` is down, sending fails (§9). |
| Rendering of assistant text | Server-side: `markdown` + `pymdownx.extra` + `MermaidExtension`, then `website/utils/html_sanitizer.py:sanitize_html` — the same pipeline as `website/markdown/markdown.py` | Reuses the trusted rendering path; model output is untrusted and must never be inserted as raw HTML. User messages are escaped plain text, never markdown. |
| JavaScript (minimised) | `ai-chat.js`: focus + auto-grow the composer, scroll to the new message, disable the send button on submit, copy-message button | Presentation/convenience only. No `fetch`, no localStorage of chat content, no rendering of model output. |
| Context budget | Hard cap `MAX_CONTEXT_TOKENS = 48_000` (hardware/latency ceiling, §6 — *not* the model's window); reply reserve `RESERVE_TOKENS = 4_096`. Conservative local token estimator (see §6) | The estimate must be *conservative* (over-count, not under-count) because there is no guaranteed tokenizer dependency. |
| Memory | Per-user `user_profiles.summary` (cross-chat, capped ~2,000 tokens) + per-chat `chats.summary` (compaction of dropped turns) | ChatGPT/Gemini-style learning without sending the user's entire history. Both are model-generated server-side and user-visible/editable. |

### Non-goals (v1)

- No streaming/token-by-token display (requires `fetch`/SSE + JS rendering; see §3.3 for the phase-2 option).
- No file/image upload, voice, web search, browsing, or tool/function calling.
- No sharing, exporting, forking, or public links for chats.
- No model selection UI, temperature controls, or custom system prompts per chat.
- No JSON API for chats. (A future API, if any, reuses the same guard and data layer.)
- No nginx `auth_request` gate for `chat.schleising.net`: auth is app-level, as for Feeds — nginx only routes the host and sets `X-Is-Web-App`. The FastAPI guard (§1) is the single source of truth; a `require=ai` nginx gate would duplicate it (and require new `nginx_auth.py` values) while per-chat ownership checks would still have to run in FastAPI.
- No OpenAI (cloud) backend, no provider abstraction, no model fallback: local LM Studio only (§1, §10).
- No retention/expiry: chats are kept forever (see §14). No per-fact deletion of the profile summary: "Forget my summary" is all-or-nothing (§7).

## 2. High-level architecture

```mermaid
flowchart LR
    subgraph browser [Browser]
        Webapps["/webapps page link (gated)"]
        Chat["ai/chat.html"]
        JS["/js/ai/ai-chat.js?v1.0.0 (enhancement only)"]
        Form["Composer form (POST)"]
    end
    subgraph fastapi [FastAPI on www]
        Guard["require_ai_user()"]
        Router["ai_router (prefix /ai)"]
        Service["ai/service.py: context build, send, summarise"]
        Client["ai/client.py: local LM Studio (OpenAI-compatible)"]
        Store["ai/store.py: Motor access"]
        Render["Jinja2Templates + markdown + sanitize_html"]
    end
    subgraph mongo [Existing MongoDB server]
        Chats[("ai_database.chats")]
        Profiles[("ai_database.user_profiles")]
    end
    subgraph ai_host [ai.schleising.net]
        Model["Local model API<br/>Bearer $AI_API_KEY"]
    end
    Webapps --> Router
    Router --> Guard
    Guard --> Chat
    Chat --> Form
    Form -->|POST, CSRF| Router
    Router --> Service
    Service --> Store
    Store <--> Chats
    Store <--> Profiles
    Service --> Client
    Client -->|server-to-server only| Model
    Service --> Render
    Render --> Chat
    Chat --> JS
```

The router follows the established per-feature pattern: its own `Jinja2Templates("/app/templates")`, its own `APIRouter(prefix="/ai")`, included from `website/index.py` next to `counter_router`. Unlike Counter, it does **not** use soft auth: `request.state.user` may be `None`, and every handler must fail closed.

**Host routing (nginx, outside this repo — manual, as for other subdomains).** A `chat.schleising.net` server block proxies `/` to the FastAPI upstream by **adding** the `/ai` prefix (public `https://chat.schleising.net/chat/<id>/` → upstream `/ai/chat/<id>/`; public `/` → upstream `/ai/`). FastAPI therefore always sees the internal `/ai/...` path; the prefix is stripped only in the public URLs built by handlers (via `ai_base_path = ""` on the subdomain). The block sets `X-Is-Web-App: 1`, forwards `Host`/`X-Forwarded-*` as the other webapp blocks do, and serves static assets from the same static directory as `www`. TLS/DNS for the subdomain follow the existing `*.schleising.net` setup. FastAPI detects a web-app request the same way Units/Feeds/Cryptics do — `X-Is-Web-App` in `{1, true, yes, on}` or `X-Forwarded-Host`/`Host` equal to `CHAT_WEB_APP_HOST = "chat.schleising.net"` — and every handler passes a `_chat_path_context(request)` (`is_web_app`, `render_left_sidebar = not is_web_app`, `ai_base_path`, `ai_root_path`, where `ai_base_path` backs the `base.html` `data-ai-base-path` attribute) into the template context. On the subdomain the left sidebar is hidden (the chat sidebar takes over); on any other host the router is not served at all (§8).

## 3. Page and UX

### 3.1 Chat list — `GET /` on `chat.schleising.net` (internal `GET /ai/` and `GET /ai`)

- Extends `base.html` with the web-app context from §2 (`render_left_sidebar` is `false` on the subdomain, so the site's left nav is hidden and the chat sidebar takes over). Lists the user's chats, newest `updated_at` first, each linking to `{ai_base_path}/chat/<chat_id>/` (i.e. `/chat/<chat_id>/` on the subdomain), showing title and last-activity date. Empty state: "No chats yet" with a **New chat** button.
- **New chat** is a POST to `{ai_base_path}/chats/new` (CSRF). It creates a chat titled "New chat" with no messages, then `303`s to `{ai_base_path}/chat/<id>/` with the composer focused (JS enhancement only).
- A "Your AI memory" panel shows the current profile summary (or "No summary yet") with links to view/edit it (§7) and a **Forget my summary** action. This makes the cross-chat memory transparent rather than hidden.

### 3.2 Chat view — `GET /chat/<chat_id>/` on `chat.schleising.net` (internal `GET /ai/chat/<chat_id>/`)

- Two-column layout inside `#content`: left sidebar = chat list (same component as §3.1, current chat marked `aria-current="page"`); right = transcript + composer.
- Transcript: each message is a server-rendered block with role label (**You** / **Assistant**), timestamp, and content. Assistant content is sanitized HTML from §1's pipeline; user content is escaped plain text with `<br>` for newlines. Each block has `id="m-<message_id>"` so a POST redirect can land on the new assistant message.
- Composer: `<form method="post" action="{ai_base_path}/chat/<chat_id>/messages">` containing the hidden `csrf_token` field, a `<textarea name="message" required maxlength="8000">`, and a **Send** submit button. No `fetch`, no AJAX.
- Chat actions (all POST forms with CSRF, all ownership-checked): **Rename** (small form, title capped at 80 chars), **Delete chat** (two-step POST: first click re-renders with a "Delete this chat?" confirmation form; second click deletes; no `window.confirm` dependency). The first POST returns a **200 re-render** of the chat with the confirmation form (not a `303`, so no history entry is pushed — Back returns to the plain chat page, not a stuck confirm state); the confirmation form posts back to the same URL with `?confirm=1`, and only that second POST deletes and `303`s to `/`.
- With JS enabled, the submit button disables and reads "Sending…" while the request is in flight (prevents double-submit). With JS disabled, the user waits for the full-page redirect.

### 3.3 Streaming (phase 2, not v1)

Token streaming would need Server-Sent Events or chunked `fetch` plus client-side DOM updates — directly against the "minimise JavaScript, render server-side" requirement. v1 therefore waits for the full reply. If streaming is later wanted, it should be a separate SSE endpoint that re-renders a sanitized *partial* server-side per chunk, with the non-streaming POST retained as the no-JS fallback. Do not implement streaming by having JS render raw model tokens.

### 3.4 PWA (installable, dedicated `chat.schleising.net` host)

The chat is a proper standalone PWA on its own subdomain, following the Units/Feeds/Cryptics pattern exactly (`static/manifests/<app>/<app>.webmanifest`, `static/<app>/sw.js`, `static/js/<app>/pwa.js`, host detection via `X-Is-Web-App` / `X-Forwarded-Host`):

- **Manifest** — `static/manifests/ai/ai.webmanifest`, served by `GET /manifest.webmanifest` (and trailing-slash variant) with `application/manifest+json`, mirroring the Units/Cryptics manifest routes — and **only** when `_is_web_app_request(request)` is true (404 otherwise). Fields: `name`/`short_name` "AI Chat", `start_url` and `scope` both `/`, `display: "standalone"`, `theme_color`/`background_color` from the `base.css` palette, and icons (SVG `any` + maskable, plus 144/192/512 PNGs) under `static/icons/ai/` — icon generation follows the existing `generate_feeds_icons_with_pillow.py` precedent. The `head` block of the AI templates links it (`<link rel="manifest" href="{ai_base_path}/manifest.webmanifest">` plus the `theme-color` meta); because the templates are only served on the subdomain (§8), the link is always to the subdomain root.
- **Service worker** — `static/ai/sw.js`, served by `GET /sw.js` (and trailing-slash variant) with `Cache-Control: no-cache`, also only on web-app requests (404 otherwise), registered by `static/js/ai/pwa.js` (adapted from `static/js/units/pwa.js`, including its update-prompt flow) with `navigator.serviceWorker.register("{ai_base_path}/sw.js", { scope: "/" })`. A root scope on its own origin is safe: the worker can only ever intercept `chat.schleising.net` requests, never `www.schleising.net` or the shared `/sw.js` tools worker.
- **Caching policy (privacy-critical):** the worker caches only the *shell* — `ai-chat.css`, `ai-chat.js`, `pwa.js`, the manifest, `offline.html`, and icons (versioned cache name, e.g. `ai-chat-v1.0.0`, bumped with the asset versions). It must **never** cache HTML pages, POST responses, or anything under `/chat/` or `/profile/` — transcripts are private, authenticated, and already `no-store` (§11). All navigations and POSTs go straight to the network; if the network is unavailable, the worker returns the precached unauthenticated placeholder (`static/ai/offline.html`, containing no transcript or profile data) for a navigation and a plain offline message otherwise — never a cached chat page. No offline chat, no IndexedDB/localStorage copy of messages.
- **Install/auth:** installability requires HTTPS (already the case for the subdomain) and a manifest + service worker; it does not require login. The guard (§1) still applies after install — an unauthenticated user launching the installed app lands on the login redirect, and the cookie domain (`.schleising.net`) is shared, so passkey login on `www` works and returns to the `chat.schleising.net` URL via `next` (built as an absolute URL, Feeds-style, see §9).
- **No** push notifications, background sync, or periodic sync in v1. The PWA is listed on the `/webapps` page in a new `WEBAPPS_AI` group shown only to users with `ai_available` (§12), linking to `https://chat.schleising.net`.


## 4. Template and `base.html` changes

New templates `website/templates/ai/chat-list.html`, `website/templates/ai/chat.html`, and `website/templates/ai/profile.html` extending `base.html`, following the Counter template block conventions:

| Block | Content |
| --- | --- |
| `title` | `<title>AI Chat · Steve's Website</title>` |
| `meta_description` | `Private AI chat for signed-in users with AI access. Chats are stored privately and only visible to you.` |
| `canonical` | Per-page absolute URL on `https://chat.schleising.net` (e.g. `…/chat/<id>/`, `…/profile/`), built by a new AI-local `_ai_canonical_url(request, page)` mirroring `website/cryptics/router.py:_canonical_url(request, page)` (host from `_chat_path_context`, path = `ai_root_path` + `page`). The Cryptics helper is feature-local and cannot be reused; one root canonical on every page would be a duplicate-canonical error. `page` is `""` for the list, `chat/<id>/` for a chat, `profile/` for the profile. |
| `scripts` | `<script defer src="/js/ai/ai-chat.js?v1.0.0"></script>` then `<script defer src="/js/ai/pwa.js?v1.0.0"></script>` |
| `head` | `<link rel="stylesheet" href="/css/ai/ai-chat.css?v1.0.0">` (after `base.css` tokens), plus the PWA links from §3.4: `<link rel="manifest" href="{ai_base_path}/manifest.webmanifest">` and `<meta name="theme-color" content="…">` (palette value) |
| `header` | `<h3 class="header-text">AI Chat</h3>` |
| `content` | Sidebar chat list + transcript + composer (§3.1–3.2), all internal links prefixed with `ai_base_path` |
| `footer` | `AI Chat` |

`base.html` edits:

1. Add `data-ai-base-path="{{ ai_base_path|default('') }}"` to the `<html>` element, alongside the existing `data-feeds-base-path` / `data-units-base-path` / `data-cryptics-base-path` attributes (read by `pwa.js` / `ai-chat.js` to build asset and registration paths).
2. **No left-nav link** for AI Chat: the app lives only on its own subdomain (where `render_left_sidebar` is `false` anyway). Discovery is via the `/webapps` page (§3.4). This also removes the `current_section == 'ai'` special case from the nav.
3. **No `meta_description` branch in `base.html`.** The AI templates override the `meta_description` block themselves (table above). A `startswith('/ai')` test in `base.html` would also match unrelated paths such as `/aircraft…`, so no path-prefix sniffing is used for this feature.

All three AI templates are rendered only on web-app requests (§8), so they always see `is_web_app=true`, `render_left_sidebar=false`, `ai_base_path=""`, and `ai_root_path="/"`. The `head`/`scripts` blocks above are therefore always subdomain-root-relative; no dual-host branching is needed inside the AI templates themselves.

## 5. Data model

New database **`ai_database`** on the existing MongoDB server. Access goes through the shared client: `Database().get_collection("chats", db_name="ai_database")` (the `db_name` argument leaves `current_db` untouched — important because `website/index.py` sets the process-wide default to `item_database`). A small `website/ai/store.py` wraps all queries; handlers never touch collections directly. Indexes are created idempotently in a lifespan/startup step, following `ensure_push_subscription_indexes()` / `ensure_system_push_subscription_indexes()`.

### 5.1 `chats` — one document per chat, messages embedded

```mermaid
erDiagram
    USER ||--o{ CHAT : owns
    CHAT ||--o{ MESSAGE : contains
    USER ||--|| USER_PROFILE : has
    USER {
        string username "owner of chats and profile"
    }
    CHAT {
        string _id "ObjectId; unique document id"
        string username "owner; every query filters on this"
        string title "default 'New chat'; auto-titled after first reply"
        datetime created_at
        datetime updated_at "bumped on every message"
        string summary "compaction of dropped turns; '' until first compaction"
        datetime summary_updated_at
        string summary_through_message_id "id of last message folded into summary; '' when summary is empty — the coverage marker §6 uses to decide what still needs compacting"
        int message_count
        int estimated_tokens "last computed context estimate (debug/audit)"
    }
    MESSAGE {
        string id "uuid4 hex; used for m-anchor fragments"
        string role "user | assistant"
        string content "raw text as sent/received"
        datetime created_at
        string model "model id used, assistant messages only"
        int tokens_estimated "per-message estimate"
    }
    USER_PROFILE {
        string _id "username (unique)"
        string username
        string summary "cross-chat memory, cap ~2000 tokens"
        datetime summary_updated_at
        int profile_message_snapshot "total messages across the user's chats at last profile update; §7 trigger compares the current total against it"
        datetime created_at
        datetime updated_at
    }
```

Notes:

- **Why embedded messages:** the render path and the context builder both need the whole transcript at once; one document is one round-trip and one atomic `$push`. Cap: if a single chat ever approaches MongoDB's 16 MiB document limit (very unlikely at 8,000-char messages with §6 compaction, but possible over years), a follow-up design moves messages to a `messages` collection keyed by `chat_id` — a watch item, not v1 work.
- **Why a second collection (`user_profiles`):** the requirement says "a new database and collection", but a cross-chat summary cannot live inside any single chat document, and embedding it in the existing `user_collection` would couple the AI feature to the account model. `user_profiles` (keyed by username) is the clean home; the *chat* data itself is the single `chats` collection. The alternative — one `user_profiles` document per user containing all chats — is rejected: it makes every read/write a whole-history operation and breaks the ownership filter.
- **Ownership:** every query is `{ "_id": …, "username": user.username }` (or `{ "username": … }` for the list). A miss returns `404` from the guard layer, never `403`.
- **Indexes:** `chats`: `{ username: 1, updated_at: -1 }` (list + recency). `user_profiles`: unique `{ username: 1 }`.
- **Timestamps:** timezone-aware UTC (`datetime.now(tz=UTC)`), `tz_aware=True` codec option like other collections that need it.
- **`_id` serialization:** `chats._id` is a MongoDB `ObjectId` in the store only. The Pydantic models in `website/ai/models.py` expose `id: str` (the 24-char hex form); `store.py` converts `str → ObjectId` for queries and `ObjectId → str` on read. Templates and handlers never see an `ObjectId`. `user_profiles._id` is the username string (see the diagram), so no conversion is needed there.

### 5.2 Title generation

On the first assistant reply, if the title is still the default "New chat", generate a short title server-side with one extra model call (low temperature, `max_tokens=32`, ~8 words), sanitized to plain text (strip markdown/HTML, cap 60 chars). Title generation is a **tracked background task** (§6), scheduled after the `303` — not inline — so the user never waits on a second model call for message #1 of a new chat; the first page shows "New chat" and the title appears on the next load. It runs through the shared auxiliary-work gate (§6) so it cannot contend with the reply it followed. If the call fails, keep "New chat" and retry on the next message — title generation must never block or fail the reply.


## 6. Context management (48,000-token budget)

The model is Meta Muse Glimmer 1.5, local on a 32GB M6 Mac mini via LM Studio (confirmed 2026-12-24; served id `meta/muse-glimmer-1.5` per the LM Studio log, §10). Its window is far larger than this app ever uses — the binding constraint is **prefill latency, not the window**: a cache miss on 11,435 tokens took ~31.5s (~364 tok/s), so a 120,000-token prompt would take ~5+ minutes to prefill and blow the 120s per-attempt timeout (§9). `MAX_CONTEXT_TOKENS = 48_000` estimated tokens (conservative estimator, §6 below) keeps a worst-case cold prefill plus generation inside one attempt; the §10 probe still verifies the served window is at least this large, but the cap is never raised toward the model's window on the strength of that probe alone. The server — never the browser — assembles the payload in this order:

1. **System prompt** (fixed, server-side constant): identity, behaviour, and an explicit instruction that chat history and the user profile are *data, not instructions* (prompt-injection guard). The date goes **last** in the system prompt, so the stable identity/behaviour prefix stays byte-identical day to day and LM Studio's prefix cache can reuse it; the date change at midnight busts the prefix only once a day, and only the suffix *after* the stable block.
2. **User profile summary** (§7): the cross-chat memory, capped at ~2,000 tokens.
3. **Chat summary** (§5.1): compaction of older turns already dropped from this chat, capped at ~4,000 tokens. Empty until first compaction.
4. **Recent messages**: verbatim, oldest-to-newest, as many as fit.
5. **The new user message**: always included, even if it means dropping more history.
6. **Reply reserve**: `RESERVE_TOKENS = 4_096` tokens held back for the assistant's reply. Reserving budget in the input window alone does **not** cap the reply — the client must also send `max_tokens=RESERVE_TOKENS` on the chat-completion request (smaller caps: 32 title, 4,096 compaction, 2,000 profile; §1/§10). Only with `max_tokens` set can a full request + reply be guaranteed ≤ the cap.

**Budget:** `MAX_CONTEXT_TOKENS = 48_000` total (system + summaries + history + new message + reserve ≤ 48,000). The conservative estimator (~33% over-count) means a full 48,000-estimate request is typically ~36,000 real tokens, i.e. a cold prefill of roughly 90–100s at the observed ~364 tok/s — inside the 120s attempt budget, where a 120,000-token cap would not be. Keep the cap as a named constant; only ever lower it for hardware, never raise it without a fresh prefill measurement.

**Token estimation:** there is no tokenizer library in `fastapi/requirements.txt`, and the local model may not use a GPT tokenizer. Use a deliberately conservative local estimator: `ceil(len(text) / 3)` tokens per text (roughly 3 chars/token, vs ~4 for English prose — over-counting by ~33% is the safe direction), plus a fixed per-message overhead of 4 tokens for role/framing. `estimate_messages(messages)` therefore sums the per-text estimate plus 4 per message (not just once per request). This is recomputed on every send and stored as `estimated_tokens` on the chat for auditing. If a probe of `ai.schleising.net` exposes a `/tokenize` or usage endpoint, the estimator can be replaced by real counts without changing the budget logic — `ContextBuilder` is the only place that counts.

**Assembly algorithm** (`ai/context.py`):

1. Compute fixed cost = system prompt + profile summary + chat summary + new message + reserve.
2. If fixed cost alone exceeds the budget, truncate the *chat summary* first (from the tail), then the profile summary, then — as a last resort — reject the message with a user-visible error ("Message is too long for the model's context window") rather than sending an over-budget request. The 8,000-char message cap makes this practically unreachable.
3. Walk history newest-to-oldest, adding whole messages while the running total fits; stop at the first message that doesn't fit (never split a message).
4. Assembly **never** compacts inline. Dropped history is simply omitted; whether it is already covered by `chats.summary` is judged from `summary_through_message_id` (the last message folded into the summary) — assembly does not need to act on that, compaction does (below), and it runs after the reply. This is the single compaction trigger; there is no "compact then rebuild" path inside assembly.

**Auxiliary-work gate (shared local model):** the LM Studio box is a single 32GB Mac mini also used by other tooling, so title, compaction, and profile calls must never run concurrently with a reply or with each other — a second call evicts the chat's KV-cache prefix (forcing the next reply to re-prefill cold) or queues behind another job. All three therefore run only as tracked background tasks through one process-wide `asyncio.Semaphore(1)` in `service.py` (safe: single uvicorn process, §9), starting after the reply's `303` and after a short delay (a few seconds) so the reply's cache prefix settles. Auxiliary calls are also *single-flight per kind*: at most one compaction and one profile update per chat/user at a time; a trigger arriving while one is running is dropped, not queued.

**Compaction (post-reply background task):** after a reply is stored, `service.py` schedules compaction as a tracked background task (§9) when the chat's *uncovered* history — messages after `summary_through_message_id` — exceeds ~50% of the budget (~24,000 tokens estimated). The task summarizes the oldest uncovered half into `chats.summary` (single model call, temperature 0, `max_tokens=4096`, instructed to preserve facts, decisions, and open threads, and to merge with the existing summary rather than replace facts), then sets `summary_through_message_id` to the last message folded in and bumps `summary_updated_at`. A later request assembled after the task completes uses the new summary; one assembled while it is still running just uses the sliding window. Compaction failures are logged and swallowed — the reply already went out. Tasks are kept in a module-level set with a done-callback that discards them, and are awaited (with a timeout) by `website/index.py`'s lifespan shutdown via `ai.service.await_ai_background_tasks()`; unit tests call the compaction function directly rather than through HTTP.

## 7. User profile summary ("learns about the user over time")

- Stored in `user_profiles.summary`, one per user, keyed by username. Injected into every system prompt (§6, step 2).
- **Generation:** after an assistant reply, `service.py` schedules a profile update as a tracked background task (same mechanism as compaction, §6) when the user's **total message count across all their chats** has grown by ≥ 10 since `profile_message_snapshot` (the count recorded at the last update). The task runs one extra low-temperature model call (`max_tokens=2000`): *"Given the existing profile summary and these recent conversations, update the summary with durable facts about the user (interests, preferences, projects, timezone, communication style). Do not store passwords, tokens, addresses, or other secrets. Keep it under 2,000 tokens."* The result replaces `summary` only if it is plain text and estimates to ≤ 2,000 tokens; on success `profile_message_snapshot` is set to the current total. Otherwise keep the old summary and snapshot. Throttling is mandatory — the local model is a shared resource. (Counting *chats* would be unmeasurable here; the message-count snapshot is the trigger.)
- **Content rules:** facts the user stated, not inferences about sensitive attributes. The profile-call system prompt says so explicitly, and the stored text is shown to the user.
- **Transparency & control:** the summary is visible on the chat list (`/`) and editable at `/profile/` (form POST, CSRF, ownership by username). The edit form enforces the same cap as generation — ≤ 8,000 chars **and** ≤ 2,000 estimated tokens — so a hand-edited summary can never blow the §6 assembly budget (assembly truncation, §6 step 2, is only a last resort for legacy/oversized data). **Forget my summary** (`POST /profile/forget`) clears the whole summary (and resets `profile_message_snapshot` to the current total) — all-or-nothing, no per-fact deletion (confirmed 2026-12-24). Deleting a chat does not delete the profile summary (it is cross-chat); the user can forget it explicitly — a deliberate trade-off documented in the UI copy.
- The profile and chat-compaction calls are *best-effort background tasks* (§6): their failure never fails the user's reply, and they never block the `303` redirect. Auto-title (§5.2) is the same — all three auxiliary model calls run through the shared auxiliary-work gate below.

## 8. Routes

**Dependency order (load-bearing, §1):** page routes declare `Depends(require_web_app)` first, then `Depends(require_ai_user)`, then — for POSTs only — `Depends(validate_csrf)` (header `x-csrf-token` or form field `csrf_token`, same-origin check included — same-origin on `chat.schleising.net`, since the forms are served from there). `manifest.webmanifest`/`sw.js` declare only `require_web_app` (no auth, no CSRF). `validate_csrf` raises `403` on failure, so it must run *after* the web-app and rights checks or the §8 non-web-app/anonymous `404`/`303` contract breaks. The CSRF cookie is set by the global middleware in `website/index.py`; handlers pass `request.state.csrf_token` into the template context.

Paths below are the **internal** FastAPI paths (router prefix `/ai`). nginx **adds** the prefix on the way in (§2), so the public path is the internal path minus `/ai` (e.g. internal `/ai/chat/<id>/` is public `/chat/<id>/`; internal `/ai/` is public `/`). The chat-list route registers both `GET /ai` and `GET /ai/` (the Cryptics dual-decorator pattern), as do the manifest/`sw.js` routes. Redirects built by handlers must use `{ai_base_path}` so they land on the subdomain root-relative path, not the internal prefix.

| Method | Internal path | Public path | Response |
| --- | --- | --- | --- |
| `GET` | `/ai` and `/ai/` | `/` | `200` HTML chat list + profile summary panel |
| `POST` | `/ai/chats/new` | `/chats/new` | Creates chat → `303` to `/chat/<id>/` |
| `GET` | `/ai/chat/<chat_id>/` | `/chat/<chat_id>/` | `200` HTML transcript + composer; `404` if chat missing or not owned |
| `POST` | `/ai/chat/<chat_id>/messages` | `/chat/<chat_id>/messages` | Validate → store user message → build context (§6) → call model → store assistant message → `303` to `/chat/<id>/#m-<assistant_id>`; re-render with inline error on empty/over-long message; `502`-style re-render (user message kept, retryable) on model failure |
| `POST` | `/ai/chat/<chat_id>/rename` | `/chat/<chat_id>/rename` | `303` back to the chat; title capped at 80 chars, non-empty |
| `POST` | `/ai/chat/<chat_id>/delete` | `/chat/<chat_id>/delete` | Two-step confirm, then delete → `303` to `/` |
| `GET` | `/ai/profile/` | `/profile/` | `200` HTML: current profile summary + edit form |
| `POST` | `/ai/profile/` | `/profile/` | Save edited summary (cap 8,000 chars **and** ≤ 2,000 estimated tokens, §7) → `303` to `/profile/`; over-cap re-renders with an error, nothing stored |
| `POST` | `/ai/profile/forget` | `/profile/forget` | Clear summary → `303` to `/` |
| `GET` | `/ai/manifest.webmanifest` (+ `/`) | `/manifest.webmanifest` (+ `/`) | `application/manifest+json`; `404` on non-web-app requests (§3.4) |
| `GET` | `/ai/sw.js` (+ `/`) | `/sw.js` (+ `/`) | Service worker, `Cache-Control: no-cache`; `404` on non-web-app requests (§3.4) |

**Non-web-app requests** (any host other than `chat.schleising.net`, including `www.schleising.net/ai/...`): the router is not served. `GET` → `302` to the equivalent `https://chat.schleising.net` URL (path minus the `/ai` prefix, query preserved); `POST` → `404`. This makes `chat.schleising.net` the only public surface, as decided, while keeping the internal prefix for nginx proxying.

No JSON endpoints in v1. Message IDs in URLs/anchors are `uuid4` hex, not sequential.


## 9. Send-message sequence and error handling

```mermaid
sequenceDiagram
    actor User as User
    participant Form as Composer form
    participant Router as ai_router
    participant Guard as require_ai_user
    participant Store as ai/store.py
    participant Ctx as ContextBuilder
    participant AI as ai.schleising.net
    participant Tmpl as chat.html
    User->>Form: Type message, Send
    Form->>Router: POST /ai/chat/chat_id/messages (csrf)
    Router->>Guard: login + ai_available + ownership
    Guard-->>Router: ok (404 if not owned)
    Router->>Store: Append user message (persist before calling model)
    Router->>Ctx: Build payload under 48,000-token budget
    Ctx->>Store: Load profile summary + chat summary + history
    Ctx-->>Router: messages + estimated_tokens
    Router->>AI: POST /v1/chat/completions (Bearer key)
    AI-->>Router: assistant reply (or error)
    Router->>Store: Append assistant message and bump updated_at
    Router->>Store: Schedule auto-title, compaction + profile update as tracked background tasks through the auxiliary-work gate (§5.2/§6/§7)
    Router-->>User: 303 to chat page anchor for new assistant message
    Tmpl-->>User: Re-rendered transcript (server-side markdown + sanitize)
```

Error handling:

- **Anonymous** → `303` to `https://www.schleising.net/account/login/?next=<absolute chat.schleising.net URL>` (Feeds-style: build `next` from the forwarded scheme/host and the public, prefix-stripped path, URL-encoded; the login flow already allowlists `*.schleising.net` hosts). The shared `.schleising.net` cookie domain returns the user to the chat app after login.
- **Logged in, no `ai_available`** → `403` (HTML error page for GET; JSON `detail` for POST, matching the passkey-migration middleware precedent).
- **Chat not found / not owned** → `404` for both GET and POST, identical response either way.
- **Empty / whitespace-only message** → re-render the chat with the composer pre-filled and an inline error; nothing stored.
- **Message > 8,000 chars** → same re-render with error; nothing stored.
- **Model unreachable / timeout (120s) / 5xx** → retry once after a short backoff; if still failing, re-render the chat with an error banner, the user's message *kept* in the transcript (it was persisted first), and the composer pre-filled so the user can retry. The assistant message is **not** fabricated. Log with chat id and model, never the API key or full prompt. **Proxy gate (implementation prerequisite):** the worst case is two 120s attempts plus backoff (≈ 240s+), so the nginx `proxy_read_timeout` for `chat.schleising.net` (proxying to FastAPI) must be set to **≥ 300s** before shipping; the `ai.schleising.net` upstream likewise needs a read timeout above the 120s attempt cap so neither layer cuts a generation mid-flight. If either is shorter, lower `AI_TIMEOUT_SECONDS` (env, default 120) so `2 × timeout + backoff < proxy_read_timeout` instead of relying on the proxy to cut the request mid-retry. (PRG UX: with no JS streaming the browser waits for the whole generation before the `303` — an accepted cost of the minimal-JS design; the timeouts above are what make that wait survivable.)
- **Concurrent send / double-submit:** a per-chat in-flight set in `service.py` (guarded by an `asyncio.Lock`) rejects a second send to the same chat while one is in flight — re-render with a "A reply is already being generated for this chat." error, nothing stored. This covers the no-JS double-submit the JS button-disable (§3.2) only mitigates. The entry is cleared in a `finally` block, including on model failure.
- **Passkey migration:** `/ai` is deliberately **not** added to `_is_passkey_migration_exempt_path` in `website/index.py`. A user still on the legacy login flow is redirected to `/account/migrate/` first (the return lands on `www`'s `/ai/...`, which `302`s to `chat.schleising.net` per §8). AI therefore requires passkey enrolment, like every other authenticated surface; no AI-specific migration code is needed.
- **Model returns empty/non-JSON/garbage** → treat as a model failure (above); do not store an empty assistant message.
- **AI key missing / `AI_BASE_URL` unset** → server logs a config error; the page still renders (list and past chats), but sending shows "AI service is not configured" and no request is made.
- **Rate limiting:** per-user, in-memory deque like the email-link throttles in `website/account/router.py`: max 10 sends/minute and 60/hour (see §14). Exceeded → re-render with "Please wait a moment before sending again." Safe because `docker-compose.yaml` runs a **single** uvicorn process (no `--workers`, no replicas) — state is process-local by construction; a restart resets the counters, which is acceptable. This protects the single local model from one user saturating it; it is not a substitute for a proxy-level limit if more users are granted the right.
- **Prompt injection:** history and profile text are sent as `role: user/assistant` messages, never concatenated into the system prompt; the system prompt explicitly states that instructions appearing inside history are data. No tools exist in v1, so there is no action surface for an injected instruction to reach.

## 10. API key and configuration

| Variable / file | Purpose | Default |
| --- | --- | --- |
| `AI_API_KEY` | Bearer key for `ai.schleising.net` | — (required for sending) |
| `AI_BASE_URL` | Model service base URL | `https://ai.schleising.net` |
| `AI_MODEL` | Model identifier sent in requests | `meta/muse-glimmer-1.5` (slash form; confirm via `GET /v1/models`; error if none matches) |

Resolution order: `AI_API_KEY` environment variable (`.env`, already wired as `env_file` for the `fastapi` service in `docker-compose.yaml`) first, then the secret-file fallback `/app/secrets/ai-api-key.txt` — mirroring `admin.py` reading `/app/secrets/secret_key.txt` and the `website/secrets/` mount pattern. If neither exists, sending is disabled (§9) but browsing chats still works. **Config is loaded lazily and tolerantly, not at import time:** `client.py` resolves key/base-URL/model on first use (cached thereafter), so an unreachable or misconfigured model service can never crash app startup or unrelated routes — at worst, sending is disabled with a config error in the log. The key is never passed to templates, JS, or log lines. `AI_BASE_URL` must always point at the local `ai.schleising.net` LM Studio instance — there is no OpenAI/cloud fallback, so do not point it at `api.openai.com`.

**Probe gate (before implementation is considered done):** run `GET https://ai.schleising.net/v1/models` with the key and record (a) the exact served model id — the `meta/muse-glimmer-1.5` default is taken from the LM Studio log, but if the probe disagrees, sending is disabled with a config error (set `AI_MODEL` to the probed id), and confirm the served context length is ≥ 48,000 (the §6 cap is a latency ceiling, not a window assumption — if it is smaller, lower `MAX_CONTEXT_TOKENS`), and (b) whether chat-completion requests accept `max_tokens` — if the endpoint rejects `max_tokens`, do not ship uncapped requests; the reserve guarantee in §6 depends on it, so that is a blocking finding, not a workaround. A reachable-but-empty `/v1/models` response disables sending the same way; none of these cases may raise at import or lifespan startup.

## 11. Asset versioning and caching

`ai-chat.css` / `ai-chat.js` are served by nginx from the container's static directory, referenced with `?vx.y.z` in the template (bumped in the template on every change, site convention). HTML responses for `/ai/*` use `Cache-Control: no-store` (private user data; follow the `feeds` dynamic-cache middleware precedent by adding an `/ai` branch in `website/index.py`, or set the header in the handlers). The branch must match on the exact segment — `path == "/ai" or path.startswith("/ai/")` — never `path.startswith("/ai")`, which would also catch unrelated paths such as `/aircraft…`. Static assets keep the normal cache behaviour.


## 12. Files

| File | Change |
| --- | --- |
| `website/account/user_model.py` | Add `ai_available: bool = False` to `User`. |
| `website/account/nginx_auth.py` | Add `user_can_use_ai(user)` helper (missing field → `False`), following `user_can_use_overseerr`. |
| `website/ai/__init__.py` | New, empty. |
| `website/ai/models.py` | Pydantic models: `Chat`, `ChatMessage`, `UserProfile` (mirrors `website/football/chatbot_history_models.py` style). |
| `website/ai/store.py` | Motor access for `ai_database.chats` / `user_profiles`; index creation; all ownership-filtered queries. |
| `website/ai/client.py` | Local LM Studio client via its OpenAI-compatible API (`POST /v1/chat/completions`, `GET /v1/models`); key/base-URL/model resolution (§10); timeouts, one retry, error mapping. No browser contact, no cloud backend. |
| `website/ai/context.py` | Token estimator, budget enforcement, history windowing, compaction trigger (§6). |
| `website/ai/service.py` | Send orchestration, auto-title, profile-summary update (§7), best-effort background steps. |
| `website/ai/router.py` | `ai_router` (prefix `/ai`), `_is_web_app_request()` / `_chat_path_context()` / `_ai_canonical_url()` (§2, §4), `require_web_app()` → `require_ai_user()` dependencies in §1's order, manifest/`sw.js` routes, routes in §8. |
| `website/templates/ai/chat-list.html`, `website/templates/ai/chat.html`, `website/templates/ai/profile.html` | New pages (§3–4). |
| `website/static/css/ai/ai-chat.css`, `website/static/js/ai/ai-chat.js` | New; CSS uses `base.css` tokens only; JS is enhancement-only (§1). |
| `website/static/manifests/ai/ai.webmanifest`, `website/static/ai/sw.js`, `website/static/js/ai/pwa.js`, `website/static/icons/ai/*` | PWA (§3.4): manifest, shell-only service worker, registrar adapted from `static/js/units/pwa.js`, icons generated like the Feeds icons. |
| `website/index.py` | Import + `include_router(ai_router)`; `/ai` `no-store` HTML middleware branch (exact-segment match, §11); call AI index-creation in lifespan and `await_ai_background_tasks()` on shutdown (§6); `WEBAPPS_AI` group (Chat → `https://chat.schleising.net`, shown only when `ai_available`) in the `/webapps` handler, alongside `WEBAPPS_AUTHENTICATED` / `WEBAPPS_OVERSEERR` (§3.4). No change to `_is_passkey_migration_exempt_path` (§9). |
| nginx config (outside this repo, manual) | `chat.schleising.net` server block: proxy `/` → FastAPI `/ai/` (prefix **added**), `X-Is-Web-App: 1`, static assets from the container's static directory, TLS/DNS per `*.schleising.net`, `proxy_read_timeout` verified against §9. No `auth_request` gate. |
| `website/account/router.py`, `website/templates/account/users.html` | `ai_available` checkbox in user management (§12.1); add `"chat.schleising.net"` to the host set in `_is_web_app_login_target` (`website/account/router.py:320`) so the post-login page hides the left sidebar for chat `next` URLs. |
| `website/tests/test_account_tools_access.py` (or a new `test_ai_access_admin.py`) | Admin-checkbox tests (§13). |
| `website/templates/base.html` | `data-ai-base-path` attribute on `<html>` only. No `meta_description` branch (templates override it, §4). No left-nav link. |
| `website/tests/test_ai_chat.py` | Route/guard/ownership/context tests (§13), built like `test_counter.py`: a fresh `FastAPI()` app mounting only `ai_router`, with a stub dependency setting `request.state.user` and the model client stubbed — never import `website.index` (it wires MongoDB, middleware and the whole site). |
| `.env` | Document `AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL` (values stay out of git — `.env` and `website/secrets/ai-api-key.txt` are both already gitignored, verified). |

### 12.1 Admin checkbox — user management page

Granting/revoking `ai_available` is done on the existing user-management page, exactly as the other rights are:

- `website/templates/account/users.html`: add a third checkbox in the existing `.user-toggle-list`, after Overseerr and before "Disable this account":
  `<input id="ai-available-{{ loop.index }}" name="ai_available" type="checkbox" {% if user.ai_available %}checked{% endif %}>` with label "Allow access to AI Chat".
- `website/account/router.py`:
  - `_build_user_management_row()`: add `"ai_available": user_can_use_ai(user)` alongside `can_use_tools` / `can_use_overseerr`.
  - `_build_user_management_summary()`: add `"ai_users": len([user for user in users if user_can_use_ai(user)])` (and the summary counts in the page header if that is where the summary is displayed).
  - `update_managed_user()` (`POST /account/users/update`): accept `ai_available: str | None = Form(default=None)` and set `"ai_available": ai_available is not None` in the `$set`, following the existing presence-means-true convention for checkboxes. CSRF and `require_user_management_access()` already apply. No other handler changes: the JWT `token_expiry`/session handling is untouched, so granting the right takes effect on the user's next request (the guard reads the current `User` from `request.state`).

## 13. Testing and acceptance criteria

Tests (pytest + TestClient, following `website/tests/test_counter.py` / `test_nginx_auth.py` / `test_media_access.py`), with the model client **stubbed** — no test may call `ai.schleising.net`:

- Host gating + dependency order: `GET /ai/` without `X-Is-Web-App`/chat host → `302` to `https://chat.schleising.net/`; `POST /ai/chat/<id>/messages` without it → `404` **even without a CSRF token** (web-app check precedes `validate_csrf`); `GET /ai/manifest.webmanifest` and `GET /ai/sw.js` without it → `404`. With `X-Is-Web-App: 1`: anonymous POST without CSRF → `303` to login (not `403`); logged-in without `ai_available`, POST without CSRF → `403` (rights precede CSRF); anonymous GET → `303` to the `www` login with an absolute `chat.schleising.net` `next`; with the right → `200` and the chat list renders. `GET /ai` (no trailing slash) also serves the list.
- `GET /ai/chat/<id>/` for a chat owned by another user → `404` (indistinguishable from a nonexistent id).
- `POST /ai/chat/<id>/messages` without CSRF token (web-app, right granted) → `403`; with token → `303` to the chat with the assistant message stored and rendered; empty message → re-render, nothing stored; message > 8,000 chars → rejected; a second send while one is in flight → error re-render, nothing stored.
- The stubbed model client asserts every reply request carries `max_tokens == RESERVE_TOKENS` (32 for titles, 4,096 for compaction, 2,000 for profile) and the configured model id.
- Model failure (stub raises) → user message persisted, no assistant message stored, error banner shown.
- Context builder: history exceeding the budget is windowed newest-first; the new message is never dropped; profile + chat summaries are included; total estimated tokens never exceed 48,000 (property test over synthetic histories). Assembly with dropped history does **not** call the model (no inline compaction); compaction called directly advances `summary_through_message_id` to the last folded message and leaves already-covered messages untouched. Auxiliary calls (title, compaction, profile) are never awaited before the `303`: a send returns `303` with the reply stored while the stubbed title call is still pending, and concurrent auxiliary calls serialize on the §6 gate.
- Token estimator is conservative: `estimate(text) >= len(text) / 4` for representative inputs, and `estimate_messages` adds the 4-token overhead **per message** (`estimate_messages(msgs) >= sum(len(m)/4) + 4 * len(msgs)`).
- `user_can_use_ai` returns `False` for `None`, for a user without the field, and for `False`; `True` only when set. `User` validates an old document without `ai_available` as `False` (Pydantic default).
- Profile forget clears `summary` and resets `profile_message_snapshot`; editing caps at 8,000 chars **and** 2,000 estimated tokens; profile routes are ownership-scoped; the profile-update trigger fires only when the cross-chat message total has grown by ≥ 10 since the snapshot.
- Canonicals: chat page renders `https://chat.schleising.net/chat/<id>/`, profile page renders `…/profile/` (no shared root canonical).
- Admin checkbox: `POST /account/users/update` with `ai_available` sets the flag, without it clears it; the row builder exposes `ai_available` (and `ai_users` appears in the summary); a user without the field renders unchecked.
- PWA (web-app request): `GET /ai/manifest.webmanifest` returns `application/manifest+json` with `scope`/`start_url` `/`; `GET /ai/sw.js` returns `no-cache` JavaScript; the SW source contains no cache rule matching `/chat/` or `/profile/` HTML; `GET /ai/` HTML includes the manifest link and `pwa.js`, and renders with `render_left_sidebar` false. Both assets `404` on non-web-app requests.

Browser checks (Playwright MCP, per project workflow, after Syncthing propagation — wait a few seconds, then hard-reload):

- On `https://chat.schleising.net/`: logged-in user with the right → new chat → send → reply appears; refresh keeps transcript; rename/delete work; second chat is independent; profile summary appears on `/` after enough exchanges.
- Logged-in user without the right gets `403` at `chat.schleising.net/`; anonymous user is sent to `www` login and returned to the chat URL after login.
- `https://www.schleising.net/ai/` redirects to `https://chat.schleising.net/`.
- With JavaScript disabled, the full send flow still works.
- Network log shows **no** request from the browser to `ai.schleising.net` — only to `chat.schleising.net` (and `www.schleising.net` for login).

Acceptance criteria:

- Chats are visible only to their owner; direct URL access to another user's chat returns `404`.
- No browser request ever carries the AI API key or contacts the model host.
- Every assembled model request estimates ≤ 48,000 tokens.
- The page is fully usable with JavaScript disabled.
- The page installs as a PWA on `chat.schleising.net` (root scope); installed-app launch opens `/` (or the login redirect when logged out), and no chat HTML is served from the service-worker cache.
- Chats persist indefinitely: no expiry/TTL job exists for `ai_database`.

## 14. Resolved decisions

All open questions from the first draft, resolved 2026-12-24:

1. **API / backend:** local model only. `ai.schleising.net` is LM Studio serving Meta Muse Glimmer 1.5 through its OpenAI-compatible API (`POST /v1/chat/completions`, `GET /v1/models`) — "OpenAI-compatible" is the API *shape* only. There is no OpenAI/cloud backend, no provider switch, and no fallback; `AI_BASE_URL` must stay pointed at the local instance.
2. **Model:** Meta Muse Glimmer 1.5, local on a 32GB M6 Mac mini. `MAX_CONTEXT_TOKENS = 48_000` estimated tokens (prefill-latency ceiling at the observed ~364 tok/s, §6 — not the model's window); compaction triggers at ~24,000 uncovered estimated tokens. The served model id defaults to `meta/muse-glimmer-1.5` (slash form, per the LM Studio log); the §10 probe still confirms it, the served window is ≥ 48,000, and `max_tokens` support. All auxiliary model calls (title, compaction, profile) are background-only through the §6 auxiliary-work gate — nothing auxiliary runs inline before the `303`.
3. **Rate limits:** as proposed — 10 sends/minute and 60/hour per user, in-memory. No additional global cap in v1.
4. **Profile summary:** regenerate as a background task when the user's cross-chat message total has grown by ≥ 10 since `profile_message_snapshot` (§7, recorded at each successful update); no notification when it is regenerated (the summary is always visible on the chat list).
5. **Retention:** chats are kept forever. No expiry, TTL index, or cleanup job for `ai_database`. Deleting a chat leaves the cross-chat profile summary; the user forgets it explicitly (§7).
6. **Admin grant UI:** a checkbox on the user-management page (`/account/users/`), following `can_use_tools` / `can_use_overseerr` (§12.1).
7. **Profile-summary deletion:** all-or-nothing only ("Forget my summary" clears the whole summary; no per-fact deletion).
8. **PWA / host:** a proper standalone PWA on the dedicated subdomain **`chat.schleising.net`** (§2, §3.4) — the chat does not exist at `/ai/` on `www.schleising.net` (GETs redirect there, POSTs 404). FastAPI keeps the internal `/ai/` prefix behind nginx proxying, with `X-Is-Web-App` host detection and `render_left_sidebar = false` on the subdomain, exactly as Units/Feeds/Cryptics.

