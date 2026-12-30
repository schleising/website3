# Project Context: www.schleising.net

## Git: No Committing or Pushing Without Approval
- **Never run `git commit` or `git push` (or any other history-changing git operation) without Steve's explicit approval for that specific change.** Making the edits and running tests is fine; staging/committing/pushing must wait until Steve says so. Present a summary of what changed and ask before committing.

## Python Tooling: uv, BasedPyright & Ruff
- **Tools are managed by `uv`** in the `dev` dependency group of the root `pyproject.toml` (`basedpyright`, `ruff`). Always invoke via `uv run …` — bare `basedpyright`/`ruff`/`pytest` are not on PATH locally, and local `pytest`/`unittest` don't work anyway (see Docker tests below).
- **Config lives only in the root `pyproject.toml`** (`[tool.pyright]`, `[tool.ruff]`); there are no `pyrightconfig*.json` files. Both cover `website/` and `backend/src` (`extraPaths` / `src`); Ruff excludes `design/` and `Screenshots/`. Line length 120, target Python 3.15.
- **Commands:** `uv run basedpyright` (strict mode; **0 errors expected**), `uv run ruff check .`, and `uv run ruff format .` — run all three after Python changes, before the Docker tests. `ruff format` is the canonical formatter; expect churn when first applying it (107 files in one pass), but it is semantics-preserving.
- **Strict mode, with one exception:** the `reportUnknown*` family is disabled because untyped third-party libs (pymongo, motor, requests, …) return `Any` — flagging every propagation is noise. Don't re-enable them. Everything else is strict: annotate all functions (including `-> None` on test methods), no unnecessary `Any`, and `reportPrivateUsage` is an error.
- **Ruff rule set is deliberate:** `E, F, W, I, UP, B, SIM, PERF, DTZ, ARG, C4, RET` with `B008` ignored (FastAPI `Depends()`/`Form()` defaults). PL, TRY and SLF are *not* enabled — the codebase uses lazy imports, global state, and cross-module private helpers by design; don't add them.
- **Private-access policy (BasedPyright `reportPrivateUsage`):** if production code in one module calls a `_private` helper in another, **promote the helper to a public name** (definition + all call sites). Only module-local helpers (e.g. `notifications_router._request_username`, `feeds._request_username`) stay private. Tests that intentionally probe internals get a **line-level** `# pyright: ignore[reportPrivateUsage]` on the exact import/access line — a standalone/file-level ignore comment only suppresses the *next* line in pyright, so header ignores do not work.
- **Missing type stubs:** only ignore when the module author provides none — verify the package ships no `py.typed` and that no `types-*` stub exists on PyPI (true for `feedparser` and `pywebpush`). Then add `# pyright: ignore[reportMissingTypeStubs]  # no stubs published` at the import line. Don't vendor stubs or add untyped workarounds.
- **FastAPI `Request` gotcha:** a handler parameter annotated `Request | None` (or similar) breaks app boot — FastAPI only injects a plain `Request`. Keep it `Request` (a `None` default is acceptable if needed, with targeted ignores).
- **backend is a git submodule**, but the root `pyright`/`ruff` config covers `backend/src` and `ruff format` formats its files too; check `git -C backend --no-pager status` after formatting/lint passes.

## Hosting & Deployment (Syncthing)
- **Live Site URL:** `https://www.schleising.net` — **production only; never test against it.** Testing happens exclusively on the local stack below.
- **Deployment mechanism:** Files edited in this local workspace are automatically synchronized to the remote host via **Syncthing**.
- **Do NOT** run deployment scripts, `rsync`, or `scp`. (Starting the local test stack below is the only container/server work expected.)

## Local Testing — Docker Compose (use for ALL testing)
- **Compose file:** `docker-compose-test.yaml` (project `website-test`; isolated network + `*_test` volumes, so it never touches the live stack's data).
- **Bring up:** `docker compose -f docker-compose-test.yaml up -d` from the repo root. Wait for the `fastapi` and `mongodb` services to report `(healthy)` (`docker compose -f docker-compose-test.yaml ps`) before probing — nginx only starts once `fastapi` is healthy.
- **Bring down when done:** `docker compose -f docker-compose-test.yaml down` (do not leave the stack running after a task unless Steve says to keep it up).
- **Site URL:** `http://127.0.0.1:8010` (loopback only; use `127.0.0.1`, not `localhost` hostnames — secure cookies work there as a potentially-trustworthy origin). **Subdomains are NOT reachable from the local stack — never add `*.schleising.net` entries to `/etc/hosts`** (that breaks Steve's own use of the live tools). Always test subdomain webapps via their path-prefixed route on `127.0.0.1:8010` instead: e.g. `http://127.0.0.1:8010/ai/…` for `chat.schleising.net`, `http://127.0.0.1:8010/feeds/…` for `feeds.schleising.net`, likewise `/football/…`, `/units/…`, `/cryptics/…`, and `/tools/astronomy/…`, `/tools/monitor/…`, etc. Do not use `curl -H 'Host: <subdomain>'` workarounds in Playwright either — the browser always goes through the `127.0.0.1:8010` path form. (External-app hosts such as `overseerr`, `pihole`, `plex` are reverse proxies to other services, not path-routed — don't attempt to test them locally.)
- **Config:** `test/nginx/nginx-test.conf` (22 server blocks; static files are served by nginx from `website/static` — FastAPI has no `StaticFiles` mount). Validate edits with `nginx -t` (via a throwaway `nginx:1.27-alpine` container mounting the file) and `docker compose -f docker-compose-test.yaml config`, then restart the `nginx` service.
- **Python edits need a `fastapi` restart; template/static edits do not:** uvicorn runs without `--reload` (see `docker-compose-test.yaml`), so after editing any Python file run `docker compose -f docker-compose-test.yaml restart fastapi` and wait for `(healthy)` before re-probing. Jinja templates *are* picked up on refresh — Starlette's `Jinja2Templates` uses Jinja2's default `auto_reload=True` — and static files under `website/static` are bind-mounted and served live by nginx, so neither needs a restart.
- **Unit tests:** `docker compose -f docker-compose-test.yaml --profile tests run --rm feed-tests` (runs both `website/tests` and `backend/src/tests` against the test MongoDB).
- **Smoke checks:** homepage returns `200` at `http://127.0.0.1:8010/`; check `docker compose -f docker-compose-test.yaml logs fastapi` / `nginx` on failure. Note the local nginx forwards `Host` via `$http_host` (port preserved) — do not "simplify" it back to `$host`, which breaks CSRF origin checks on `:8010`.

## Browser Verification & Playwright MCP (Docker)
- **Environment:** Playwright MCP runs locally on this Mac inside Docker (`http://localhost:8931/mcp`) and drives the **local test stack** at `http://127.0.0.1:8010` — never the live site.
- **Auth (no passkeys in automation) — verified working 2026-12-30:** From a **fresh, unauthenticated** browser context, exchange the AI test token once for a normal session cookie via `POST /account/playwright/exchange/` with JSON body `{"token": "<value>"}` (same-origin `fetch` from a page on the test origin, with `credentials: 'same-origin'`). Success is `204` and sets the HttpOnly, Secure `token` cookie (`SameSite=Lax`, `path=/`); from then on browse/click/submit like a signed-in user. Exchange while already authenticated returns `409`; invalid/expired/revoked tokens return `401`.
  - **Exact MCP procedure (do not improvise):** (1) Confirm the test stack is up and healthy, then start from a fresh context — a single tab on `about:blank` — and navigate to `http://127.0.0.1:8010/` first (the exchange must run same-origin from that page). (2) Read the token from `website/secrets/ai-test-key.txt` (gitignored — `website/secrets/`) with the file-reading tool. The Playwright MCP server runs in a Docker container on this Mac, so the browser/container **cannot read that host file itself** — the agent must pass the value as the second argument to `page.evaluate`. (3) Use **`browser_run_code_unsafe`**, not `browser_evaluate`: the latter takes only a `function` string and has no second-argument slot. The working shape is:
    ```js
    async (page) => {
      const res = await page.evaluate(async (token) => {
        const r = await fetch('/account/playwright/exchange/', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token }),
          credentials: 'same-origin',
        });
        if (!r.ok) throw new Error(`exchange failed: ${r.status}`);
        return r.status;
      }, '<token_value>');
      return res; // expect 204
    }
    ```
    (Optionally confirm afterwards via `page.context().cookies('http://127.0.0.1:8010')` that a `token` cookie with `httpOnly: true, secure: true` is present — report cookie flags only, never the cookie value.) (4) Verify with ordinary navigation: reload `/` and confirm the authenticated nav (e.g. Logout / Feeds / Chat present, no Login link), or load a neutral page such as `/webapps/` (200). Do **not** use `/account/notifications/`, `/account/users/`, or `/account/tokens/` as the proof — see scope note below.
  - **Handling the secret — sole permitted exposure:** the token value may appear **only** as the second argument inside that single `browser_run_code_unsafe` call. Never print it in the final answer, paste it into chat, logs, screenshots, console output, or any tracked file (including this rules file), or interpolate it into a `browser_evaluate` function body / shell command. Everywhere else, use the `wst_<token_id>_…` fingerprint only.
  - **If the exchange fails (401/403/429), stop and ask Steve to refresh the key** — do not retry with guessed/altered values, mint a new token, or fall back to the live site.
  - Token sessions are scope-limited (`tools`/`overseerr`/`ai`) and are blocked from user/token management (`/account/users/*`, `/account/tokens/*`) and system-notification management by design — a 404 there is expected, not a bug. Note the authenticated nav may still *show* a Notifications link even though it 404s for token sessions; nav visibility is not proof of access.
  - If a test needs a fresh session, start a new context (new tab from `about:blank`) and re-exchange — re-exchanging in the existing authenticated context is rejected with `409`, and a fresh context is required even if the old session has expired.
- **When to use Playwright:** After making meaningful visual, layout, navigation, or interactive changes (HTML/CSS/JS/UI updates), verify with the Playwright MCP tools against the local stack. Skip browser checks for minor non-visual edits (e.g., comments, docs, pure refactoring). Prefer `curl`/unit tests for API-only changes.
- **Keep context lean (local 30B model):**
  - Prefer `browser_snapshot` (accessibility tree) and console log checks for verifying DOM structure, links, headings, and interactive flows.
  - Only take screenshots when visual verification is actually needed or explicitly requested.
- **Saving Screenshots:**
  - When taking screenshots for verification, store them in a dedicated folder inside the project (e.g., `Screenshots/<change_identifier>`.
  - Use descriptive filenames (e.g., `homepage-after-nav-update.png`).
  - Do not leave temporary test screenshots scattered in the root directory.
- **Playwright MCP screenshots land inside the Docker container** and are not reachable from the Mac host — prefer `browser_snapshot` / computed-style checks over screenshots for verification. When a screenshot *is* needed, `docker cp` it out explicitly (host files do not update automatically) and `stat` it afterwards to confirm a fresh copy:
  ```sh
  docker cp "playwright-mcp:/home/node/Screenshots/<path>.png" '<host path>'
  stat -f '%Sm %z' -t '%H:%M:%S' '<host path>'
  ```
  A byte-identical size to the previous capture means the page rendered exactly as before — treat it as a red flag (stale cache, see below), not as confirmation.
- **Proving a JS/CSS edit actually reached the page:** nginx serves JS/CSS with `expires 1d`, so after any browser use the browser reuses the cached file for the old `?v…` URL. A `?v` bump forces a fresh fetch. Confirm via the live DOM, not by fetching:
  ```js
  const s = document.querySelector('script[src*="super-sprint.js"]');
  s ? s.getAttribute('src') : 'NOT FOUND' // expect the new ?v…
  ```
  `fetch(..., {cache: 'no-store'})` and CDP `Network.setCacheDisabled` only prove the file on disk is new — they do **not** prove the loaded page ran it. Same for screenshot byte size: if it didn't change after a `?v` bump, the page is still running the old code.
- **Console "errors" are mostly auth noise:** the 400 on `/account/webauthn/authenticate/begin/` and 409s on `/account/playwright/exchange/` (already-authenticated) are expected. Only uncaught JS errors or failed JS/CSS loads count as real failures.
- **Unauthenticated `curl` can't verify templates:** auth-gated pages 302 to the login page, so grepping a `curl` response for the `?v…` asset version returns nothing. Verify asset versions through the authenticated browser DOM instead.

## Navigation Highlighting (JS owns the final state)
- `highlightCurrentSidebarLinks()` in `website/static/js/base.js` runs on load, **removes every server-rendered `is-current` / `aria-current`**, then re-picks exactly ONE best link per sidebar container by longest path match (exact match > prefix match). Server-side Jinja highlighting alone is therefore not sufficient — a highlight that flashes briefly and then disappears means the link's `href` does not match the current URL under the JS scoring.
- Fix with the established `data-nav-prefix` attribute (see the Football link in `base.html`: `href="/football/table/" data-nav-prefix="/football/"`), not by editing the JS scoring. A prefix on a parent-section link (e.g. `data-nav-prefix="/account/"` on Users) makes it win on sub-pages such as `/account/tokens/`; exact matches still beat prefixes, so sibling links (e.g. Notifications) still highlight themselves.
- **Always verify post-JS state, not just rendered HTML.** An offline Jinja2 render only proves server markup; to verify the JS result, port the scoring logic and run it against the rendered HTML, or check the DOM after load in a browser.

## Right Sidebar
- The right sidebar is `{% block sidebar %}` in `base.html`; pages opt in with `{% include "<section>/sidebar.html" %}`. A shared partial typically gates only on a user flag (e.g. `request.state.user.can_use_tools`), **not on the page** — so including it on a page that should not have the menu leaks the menu onto that page.
- Pages that should show **no** right sidebar: omit the `{% block sidebar %}` include entirely AND add `{% set render_right_sidebar = false %}` after a block (same placement as `403.html`/`404.html`/`500.html`/`access_denied.html`). Leaving the block empty still renders an empty `<aside>` and mobile toggle (JS hides it only if empty) — use the explicit `false`.
- A left-nav entry can exist without a right-menu counterpart (e.g. Notifications is left-nav only).

## Forms, Dropdowns & Template CSS
- Site-standard dropdowns are `class="site-select"`, enhanced by `site-select-menu.js` + `dropdown-menus.css` (both loaded globally in `base.html`). Per-page CSS sets `.site-select-trigger { min-height: 2.1rem }` on its own scope. Do **not** style native `select` elements in page CSS — the native control is hidden once enhanced.
- Every template must load the CSS for the classes it uses — a page using `user-management-*` classes without loading `user-management.css` renders unstyled. When editing a shared CSS/JS file, bump its `?v…` cache version in **every** template that loads it.

## Verification Fallbacks (when the browser can't reach a page)
- AI test-token sessions are blocked from `/account/users/*`, `/account/tokens/*`, and system-notification management by design (see above), so those pages cannot be browser-verified with the Playwright flow. Verify them offline instead: render the template with Jinja2 using a stub `request`/`user`, assert on the markup, and check computed styles / JS scoring with a local throwaway preview server.
- Keep such verification scripts in `/tmp` and delete them when done; do not leave render/preview artefacts in the repo. Create them with the file-editing tool, not a heredoc — long heredocs have been mangled by shell integration.
- **Port pure math offline before browser round-trips:** geometry, selection and scoring logic (fillet tangents, closest-point tests, start/grid picking) is far faster to debug as a small Python replica in `/tmp` run against the real inputs than by re-capturing screenshots. (Related trap: moving a polygon vertex does *not* move the road edge 1:1 — a fillet arc stops `r·tan(sweep/2)` short of the vertex, so widening a road needs vertices pushed out *and* a smaller radius; and a crude proximity threshold, e.g. `2 × road half-width`, false-positives near a bridge's end fillets — require the closest approach to be well inside both segments.)

## Front-End: HTML / CSS / JS Conventions

- **Template hierarchy & blocks:** Leaf templates `{% extends "base.html" %}` — or the section base template when one exists (e.g. `football/football-base.html`, `feeds/feed-base.html`) — and define blocks in this order: `title`, `meta_description`, `canonical`, `scripts`, `head`, `header`, `content`, `sidebar`, `footer`. Every page sets `title` (suffix `· Steve's Website` or `· <Section>`), a `meta_description`, and a `canonical` (hardcoded URL or `{{ canonical_url }}`).
- **Guard optional context vars:** use `|default(...)` / `is defined` checks for anything a route may not pass (e.g. `football_root_path|default('/football/')`, `is_web_app|default(false)`) — templates must not blow up when a variable is absent.
- **No inline styles or handlers:** zero `style=` / `onclick=` attributes in templates. All behaviour lives in external JS, all presentation in external CSS.
- **Accessibility basics (already pervasive):** every `<button>` gets an explicit `type=` (`button` unless it submits); every `<input>/<select>` is paired with a `<label for="…">` matching its `id`; interactive containers get `aria-label`; dynamic status text goes in `aria-live="polite"` regions; JS-dependent features ship a `<noscript>` fallback note.
- **Escaping:** Jinja auto-escaping stays on — `|safe` appears only for server-rendered HTML/markdown (blog body, AI messages/profile). Never mark raw user input `|safe`.
- **CSS:** one stylesheet per section under `website/static/css/<section>/`, loaded from the template's `{% block head %}` (after `right-nav.css` when a right sidebar is used). Classes are kebab-case and section-prefixed (`.counter-page`, `.cryptics-board`). Use the `:root` design tokens in `base.css` via `var(--…)` (`--surface`, `--line`, `--text`, `--text-soft`, `--brand`, `--brand-strong`, `--shadow`, `--shell-pad`) instead of new hex values. Sizes in `rem`, spacing via `clamp()` where fluid. Breakpoints are `rem`-based — reuse the established 44rem / 48rem / 64rem steps rather than inventing new px breakpoints. Avoid `!important` (only ~5 legacy occurrences site-wide). Cache-bust with `?vX.Y.Z` on every asset reference and bump the version when the file changes.
- **JS:** no build step, bundler, or ES modules — plain deferred scripts loaded in `{% block scripts %}` (`<script defer src="…?vX.Y.Z">`), each versioned. Shared/global scripts (e.g. `base.js`, `site-select-menu.js`) initialise on `readystatechange` === `complete`; page scripts follow the pattern of their neighbours. Pass server values to JS through `data-*` attributes on the `<html>` element or the content wrapper, read via `.dataset` — don't inline `{{ }}` into JS. Prefer `textContent` over `innerHTML` (278 vs 65 uses; `innerHTML` only for fully trusted, locally-built markup). `fetch()` calls use `credentials: "same-origin"`. Guard repeated initialisation with a `dataset` flag (e.g. `dataset.siteSelectEnhanced`).
- **Forms:** dropdowns are native `<select class="site-select">` (see Forms, Dropdowns above) — never a hand-rolled menu; toggle visibility with the `hidden` attribute rather than custom display hacks where possible.

