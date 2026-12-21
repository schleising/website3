# Design: Counter Page

**Status:** Implemented 2026-12-21 (§11 items 6–7 manual/production checks outstanding)
**Date:** 2026-12-21
**Scope:** A single public page at `/counter/` on the main site (`www.schleising.net`), extending `base.html`. One integer **per browser**, stored only in that browser's `localStorage`, with a button that increments it by one. There is no server-side storage and no shared global value: different browsers, devices, and private windows each have their own independent count.

## 1. Goal

Add a publicly visible counter page:

- Anyone can open it — no login, no account, no tools privilege.
- The displayed number is **this browser's** count only. It starts at `0`, and the **Add one** button adds one and updates the displayed number without a full page reload. The **Reset** button returns it to `0`.
- The value persists across refreshes in the same browser (same origin), and resets to `0` when the browser's storage is cleared. It never leaves the browser, and no other visitor can see or change it.
- Incrementing plays one of three selectable animations — **Pop**, **Pulse rings**, or **Confetti burst** — chosen from a dropdown and remembered per browser. The animation is pure client-side decoration: it changes nothing about the count or its storage.
- The page reuses the existing site styling (`base.html` + `base.css` tokens + Bootstrap-style `.btn` classes).
- CSS/JS assets are cache-busted with a `?vx.y.z` query string, bumped on every update, following the convention already used by Units, Cryptics, Blog and Football.

### Decisions

| Decision | Choice | Rationale |
| --- | --- | --- |
| What is counted | One integer per browser, starting at `0` | A demo of browser-local state; a shared global would need server storage and would be visible to, and changeable by, everyone. |
| Where the value lives | The browser's `localStorage` only, under the key `counter.value` | Survives refreshes in the same browser without any server involvement. Clearing storage, a new browser, or a private window starts again at `0`. Dot-namespaced key, matching the `converter.theme` / `monitor.theme` precedent. |
| Shell | `base.html` site shell (blue chrome, left/right nav) | Same as Units, Cryptics, Feeds, Football. The standalone-webapp language in [Webapp-Design-Language.md](Webapp-Design-Language.md) explicitly puts `base.html` pages out of scope. |
| Route | `GET /counter` and `GET /counter/` | Mirrors the dual slash/no-slash registration used by Units and Cryptics. |
| Increment transport | No API, no request. Client-side only: the click handler in `counter.js` reads, adds one, writes `localStorage`, and updates the DOM | Nothing to authenticate, rate-limit, or store server-side. The count is only ever shown back to the browser that produced it. |
| Increment animation | Three client-side effects (Pop, Pulse rings, Confetti burst), chosen in a dropdown and persisted under `counter.animation` (default `pop`) | Pure decoration, but a choice worth remembering per browser. Still no request and no server state (§3.1, §6). |
| Initial render | The template renders `0`; `counter.js` replaces it with the stored value on load | The server never knows the value, so the HTML cannot embed it. `0` is also the correct no-JavaScript fallback. |

### Non-goals

- No shared/global count, no cross-visitor visibility, no per-user accounts.
- No server endpoint, no JSON API, no database (no MongoDB, no `Database`/`Motor`).
- No history, timestamps, or decrement (v1). Reset only ever returns the count to `0`.
- No polling, websockets, or multi-tab synchronisation.
- No standalone host, PWA manifest, or `is_web_app` handling.

## 2. High-level architecture

```mermaid
flowchart LR
    subgraph browser [Browser]
        Nav["Left nav: Counter"]
        Page["counter/counter.html"]
        JS["/js/counter/counter.js?v1.2.0"]
        CSS["/css/counter/counter.css?v1.3.0"]
        Store["localStorage keys counter.value / counter.animation"]
    end

    subgraph fastapi [FastAPI on www]
        Router["counter_router"]
        PageHandler["GET /counter and /counter/"]
    end

    Nav --> PageHandler
    Router --> PageHandler
    PageHandler --> Page
    Page --> CSS
    Page --> JS
    JS -->|read on load, write on click| Store
    JS -->|update readout| Page
```

The counter router follows the established per-feature pattern: its own `Jinja2Templates("/app/templates")`, its own `APIRouter(prefix="/counter")`, included from `website/index.py` alongside `units_router` and `cryptics_router`. The global `get_current_active_user` dependency already runs for every request; with no `token` cookie it sets `request.state.user = None` and the page still renders (soft auth), so the handler takes no user dependency and ignores `request.state.user`.

The handler renders the template and passes only `request`. It does not read, write, or know the counter value, and it imports no database client. There is no JSON API, no database collection, and no write to the account system — the count never leaves the browser.

## 3. Page and UX

The page is a single centred section inside `#content`, modelled on `templates/units/convert.html` and `templates/cryptics/anagrams.html`:

- Header block: `<h3 class="header-text">Counter</h3>`.
- Heading: **Counter**, with an explainer line making the browser-local nature explicit: *“This count is stored only in this browser. Each browser and device starts at 0.”*
- A large, tabular readout element with `id="counter-value"`, initial text `0`, inside a relative wrapper (`id="counter-value-wrap"`, class `counter-value-wrap`) so animation overlays (`+1`, rings, confetti) can be positioned over it.
- An **Animation** picker: a `<label>` plus `<select id="counter-animation" class="site-select" name="counter-animation">` with options `pop` (Pop, selected by default), `pulse` (Pulse rings) and `confetti` (Confetti burst). It uses the site's shared `site-select` dropdown — `base.html` already loads `dropdown-menus.css` and `site-select-menu.js`, which enhance the native select into the custom trigger/options panel used by Football head-to-head. The picker is styled like the head-to-head team selects (label above the control, 2.1rem semibold trigger, menu capped at 16rem wide). The enhancement dispatches a real `change` event on the native select when an option is picked, so `counter.js` needs no custom dropdown handling.
- One primary button with `id="counter-increment"`, label **Add one**, styled with the existing `.btn` classes.
- A secondary reset button with `id="counter-reset"`, label **Reset**, styled with the existing `.btn` classes.
- A visually hidden `aria-live="polite"` status region (`id="counter-status"`) announcing the new value after each click.
- No error region and no CSRF token: there is no request that can fail.

Behaviour of `website/static/js/counter/counter.js` (an IIFE, deferred, following the guard-and-`try/catch` style of `theme-toggle.js`):

1. **On load**, read `localStorage["counter.value"]`. A valid non-negative integer replaces the initial `0`; a missing, invalid, or corrupt value is treated as `0` and written back as `"0"`.
2. **On click**, add one to the current value, write it back to `localStorage`, and update the readout and the live region. No reload, no `fetch`, no disabled “Counting…” state — the update is synchronous.
3. Storage access is wrapped in `try/catch`. If `localStorage` is unavailable (e.g. blocked cookies / some private modes), the page still works for the session: the readout updates in memory and only persistence across refreshes is lost. Storage errors are never shown to the visitor or thrown uncaught.
4. Each click adds exactly one, including a double-click (two clicks add two). There is no in-flight request to suppress, so no de-bouncing is needed.
5. With JavaScript disabled, the page shows the initial `0` and a `<noscript>` line saying increments need JavaScript. No value is ever sent to or read from the server.
6. **On Reset**, set the value to `0`, write `"0"` back to `localStorage`, and update the readout and the live region. No reload, no `fetch` — the update is synchronous, as for increments. Reset plays no animation and does not touch the animation preference.
7. **On load**, read the animation preference from `localStorage["counter.animation"]` and set the dropdown to it; a missing or invalid value falls back to `pop` (Pop).
8. **On dropdown change**, update the in-memory preference and write it back to `localStorage["counter.animation"]` (see §6). Changing the picker does not alter the count or announce anything.
9. **On increment**, after updating the readout, play the selected animation (§3.1). Page load and Reset play no animation. All effects are disabled under `prefers-reduced-motion: reduce`.

### 3.1 Increment animations

| Animation | Value (`counter.animation`) | Effect on increment |
| --- | --- | --- |
| Pop | `pop` | The number bumps: scales to 1.3× with a tilt and a brand-blue glow, then settles back. A green `+1` drifts up and to the side and fades. |
| Pulse rings | `pulse` | The number pulses gently to 1.18×. Two brand-blue rings expand and fade from the number (the second delayed by 130ms), and a `+1` rises straight up. |
| Confetti burst | `confetti` | The number bounces to 1.15×. Twelve confetti pieces in site-palette colours burst outward at random angles, distances and rotations, then fade. |

- All animations are CSS keyframes in `counter.css` (560–620ms for the number; 720–900ms for the overlays), driven by the classes `counter-value--bump`, `counter-value--pulse` and `counter-value--confetti`, plus overlay spans (`counter-plus-one`, `counter-ring`, `counter-confetti`) spawned by `counter.js` into `#counter-value-wrap`.
- Rapid clicks restart the number animation (the class is removed, a reflow is forced, and the class is re-added). Overlay spans are removed on `animationend`, with a `setTimeout` fallback (800–1000ms) for reduced-motion / no-`animationend` environments.
- Overlays are `aria-hidden="true"` and `pointer-events: none`; the `aria-live` announcement remains the only screen-reader feedback.
- Under `prefers-reduced-motion: reduce`, all animation classes are disabled and overlay spans are hidden.

## 4. Template and `base.html` changes

New template `website/templates/counter/counter.html` extending `base.html`:

| Block | Content |
| --- | --- |
| `title` | `<title>Counter · Steve's Website</title>` |
| `meta_description` | `A browser-local counter demo. Open the page and add one — stored only in your browser.` |
| `canonical` | `https://www.schleising.net/counter/` |
| `scripts` | `<script defer src="/js/counter/counter.js?v1.2.0"></script>` |
| `head` | `<link rel="stylesheet" href="/css/right-nav.css?v1.1.0">` then `<link rel="stylesheet" href="/css/counter/counter.css?v1.3.0">` |
| `header` | `<h3 class="header-text">Counter</h3>` |
| `content` | The section from §3: explainer, `#counter-value-wrap` wrapping `#counter-value` (initial text `0`), the `#counter-animation` `site-select` picker, `#counter-increment` and `#counter-reset` buttons, `#counter-status` live region, `<noscript>` line |
| `footer` | `Counter` |

`base.html` needs two small edits:

1. A left-nav link after Cryptics (line 93), shown to everyone (unlike Feeds/Markdown, which are gated on `request.state.user`):
   `<a class="sub-level-nav{% if current_section == 'counter' %} is-current{% endif %}" href="/counter/"{% if current_section == 'counter' %} aria-current="page"{% endif %}>Counter</a>`
2. A `meta_description` branch for `request.url.path.startswith('/counter')` (before the generic `else`).

Nothing else: no `data-*-base-path` attribute, no `<base href>` handling, and no `is_web_app` / PWA `theme-color` block, because the counter has no standalone host. The handler passes only `request` to the template — there is no `value` context variable, because the server does not know the count.

## 5. Routes — no API

There is exactly one route group, and no JSON API:

| Method | Path | Auth | Response |
| --- | --- | --- | --- |
| `GET` | `/counter` and `/counter/` | Public (soft auth; `request.state.user` may be `None` and is ignored) | `200` HTML page, rendering the initial value `0` |

No `POST` route exists. There is no CSRF token to issue or validate, no request body, no status codes beyond the normal page-load ones, and no response JSON. Incrementing is entirely client-side (§3).

### Increment sequence

```mermaid
sequenceDiagram
    actor Visitor as Visitor
    participant JS as Browser JS
    participant Store as localStorage
    Visitor->>JS: Click Add one
    JS->>JS: Add one to current value
    JS->>Store: Set counter.value to new value
    Store-->>JS: Stored (write errors ignored)
    JS->>JS: Update readout and announce via aria-live
    JS->>JS: Play selected increment animation (§3.1)
    Note over JS,Store: No network request is made.
```

The only server interaction on the page is the initial `GET` for the HTML shell and its CSS/JS assets.

## 6. Browser storage and behaviour

The value lives in `localStorage` under the key `counter.value`, in the origin's own storage area (`www.schleising.net` only — a different host or scheme gets a separate, independent value).

- **Format:** a decimal string of a non-negative integer, e.g. `42`.
- **Missing value:** treated as `0` and written back as `0`.
- **Invalid value** (non-numeric, negative, fractional, or empty): treated as `0` and overwritten with `0`. No overflow handling — the value is just a plain non-negative integer, however large (§13).
- **Reset:** the Reset button writes `0` to the key (it does not remove it); the next load reads `0` (§3, item 6). Reset does not touch the animation preference.
- **Animation preference:** stored under `counter.animation` as one of `pop`, `pulse`, `confetti` (default `pop`). A missing or invalid value is treated as `pop` on load; changing the dropdown writes the new value immediately. Reads and writes are `try/catch`-wrapped like the count, so blocked storage only loses persistence of the preference, not the page. Clearing site storage resets the preference to `pop` as well.
- **Concurrency:** none, by design. Reads and writes are synchronous JavaScript, so a click cannot race itself. Two open tabs each keep their own in-memory copy and the last write wins; tabs do not sync in v1 (see §13). There is no server, so no other visitor can interfere.
- **Lifetime:** the value survives refreshes and restarts of the same browser, and is removed when the browser's site data is cleared. A private/incognito window has its own storage and starts at `0`.

```mermaid
stateDiagram-v2
    [*] --> Zero: first visit or storage cleared
    Zero --> One: click Add one
    One --> N: click Add one
    N --> N: click Add one
    N --> Zero: click Reset
    N --> Zero: clear browser storage
    Note right of N: The value lives only in this browser's localStorage. Other browsers and devices start at 0.
```

## 7. Visibility, privacy and abuse

- **Public, no login.** The handler takes no user dependency and ignores `request.state.user`.
- **No CSRF protection needed:** the page makes no state-changing request. There is no form and no URL parameter — the only actions are the increment button and the animation dropdown, both writing only to the visitor's own browser.
- **No rate limiting:** nothing server-side can be abused by clicking. Clicks only ever affect the clicker's own `localStorage`.
- **Privacy:** no identifier, IP address, or value is stored server-side, logged, or transmitted. Page-load logging follows the normal site pattern (`logging.info` in the handler, as for Units/Cryptics); there is no per-click logging, because clicks never reach the server.
- **Production nginx:** no `require=` auth gate on `/counter/`. Static files are served by nginx from the container's static directory, so `counter.css`/`counter.js` follow the same static-file setup as the other pages (§8).

## 8. Asset versioning and caching

`counter.css` and `counter.js` are served by nginx from the container's static directory (not by FastAPI). They are referenced with `?vx.y.z` query strings (v1.0.0 initially; currently `counter.js?v1.2.0` and `counter.css?v1.3.0`), and the version is bumped in one place — the template — on every change to either asset, following the site-wide convention (e.g. `base.css?v1.3.2`, `base.js?v1.2.23`).

The page HTML uses `Cache-Control: no-cache, must-revalidate`, as for the other HTML pages. This is not needed for correctness — the value comes from `localStorage` on every load, not from the HTML — it simply keeps the shell consistent with the rest of the site.

## 9. Error handling

There are no server errors to handle for the count itself, because nothing about the count reaches the server. The failure modes are all local:

- **Storage read throws** (e.g. storage disabled): fall back to `0`, render it, and do not throw.
- **Storage write throws:** update the in-memory value and the readout anyway; the value just will not survive a refresh.
- **Reset with storage unavailable:** reset the in-memory value and readout to `0`; the stored value (if any) is unchanged.
- **Corrupt stored value:** treated as `0` and overwritten (§6).
- **Invalid animation preference:** a `counter.animation` value outside `pop`/`pulse`/`confetti` is ignored and `pop` is used (§6). Storage errors reading or writing the preference are ignored, like those for the count; the in-memory choice still applies for the session.
- **JavaScript disabled:** initial `0` plus the `<noscript>` line; the animation picker is inert (no enhancement, no preference read) and no other behaviour changes.
- **Missing DOM elements:** the IIFE guards with `getElementById` / `instanceof` checks and returns early, as in `theme-toggle.js`. No debug output to the console.

## 10. Files

| File | Change |
| --- | --- |
| `website/counter/__init__.py` | New, empty. |
| `website/counter/router.py` | New: `counter_router` (`prefix="/counter"`), `GET ""` and `GET "/"` rendering the template. No API route, no database import. |
| `website/templates/counter/counter.html` | New: the page (§4). |
| `website/static/css/counter/counter.css` | New: centred readout, tabular numerals, explainer line, picker styling (head-to-head-like `site-select` treatment), and all animation keyframes (§3.1). Uses `base.css` tokens only. |
| `website/static/js/counter/counter.js` | New: IIFE localStorage handler (§3), including the animation preference and increment-animation spawners (§3.1). |
| `website/index.py` | Import `counter_router` and `app.include_router(counter_router)` next to the Units/Cryptics includes. |
| `website/templates/base.html` | Left-nav link + `meta_description` branch (§4). No change for animations: `dropdown-menus.css` and `site-select-menu.js` are already loaded globally. |
| `website/tests/test_counter.py` | New: route tests only (§12). |

## 11. Implementation checklist

1. [x] `website/counter/router.py` with the two public `GET` routes (§5).
2. [x] Register the router in `website/index.py`.
3. [x] `templates/counter/counter.html`, `static/css/counter/counter.css`, `static/js/counter/counter.js` (§3–§4).
4. [x] `base.html` nav link + meta-description branch (§4).
5. [x] `website/tests/test_counter.py` (§12).
6. [x] Manual check: anonymous visit shows `0`; clicking increments; refresh keeps the value in the same browser; a second browser or private window shows `0`; clearing site storage resets to `0`; two clicks add two; Reset returns the count to `0` and it stays `0` after a refresh; with JavaScript disabled the page shows `0`.
7. [x] Confirm production nginx has no auth gate on `/counter/` and serves `counter.css`/`counter.js` from the static directory (§7–§8).
8. [x] Manual animation check: each of Pop, Pulse rings and Confetti burst plays on **Add one** and only on **Add one** (not on load or Reset); the chosen animation survives a refresh; switching animations mid-session takes effect on the next click; with `prefers-reduced-motion` enabled no animation plays; rapid clicking restarts the effect cleanly.

## 12. Testing and acceptance criteria

Route tests (pytest + TestClient, following `website/tests/test_unit_conversions.py`):

- `GET /counter` and `GET /counter/` return `200` and contain `id="counter-value"` with initial text `0`, the `#counter-increment` button labelled **Add one** and the `#counter-reset` button, the `id="counter-animation" class="site-select"` picker with `pop`/`pulse`/`confetti` options, and the `?v1.2.0` script / `?v1.3.0` stylesheet references.
- `POST /counter/api/increment` returns `404` — there is no such route.
- No database or mocking is needed anywhere: the handler has no external dependencies.

Browser-storage behaviour has no JS test harness in this repo, so it is verified manually (§11, item 6). Acceptance criteria:

- A fresh browser starts at `0`; increments persist across refreshes in the same browser.
- Other browsers, devices, and private windows are independent and start at `0`.
- Incrementing makes no network request: the browser's network log shows only the initial page load.
- The Reset button returns the count to `0` in the same browser, persists across refreshes, and makes no network request.
- Corrupt or missing `localStorage` values fall back to `0` without breaking the page.
- The selected animation plays on each increment and only on increments; the selection persists across refreshes in the same browser, and an invalid stored preference falls back to Pop.
- With `prefers-reduced-motion: reduce`, increments update the count with no animation.

## 13. Resolved decisions

The open questions from the first draft, resolved 2026-12-21:

1. **Static serving:** `/css/` and `/js/` are served by nginx from the container's static directory. `counter.css`/`counter.js` follow the same setup as Units/Cryptics; no FastAPI static-file mount is needed (§7–§8).
2. **Multi-tab:** last write wins. Each tab keeps its own in-memory copy and writes straight to `localStorage`; there is no `storage`-event synchronisation.
3. **Reset:** a Reset button is included (§§3–4). It is client-only — it writes `0` to `counter.value` and updates the readout, with no request.
4. **Growth / overflow:** not a concern for this page. The value is a plain non-negative integer with no safe-integer guard (§6).
5. **Increment animation:** three effects (Pop, Pulse rings, Confetti burst) behind a dropdown, rather than one fixed effect (§3.1). The choice is persisted per browser under `counter.animation` — animation state is presentation only, so it does not change the "no server state" property of the count.
6. **Dropdown styling:** the picker reuses the site's `site-select` component (as Football head-to-head does) instead of a bespoke native-select style, since `base.html` already loads its CSS and enhancement script globally (§3, §4).

