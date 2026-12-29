# Project Context: www.schleising.net

## Git: No Committing or Pushing Without Approval
- **Never run `git commit` or `git push` (or any other history-changing git operation) without Steve's explicit approval for that specific change.** Making the edits and running tests is fine; staging/committing/pushing must wait until Steve says so. Present a summary of what changed and ask before committing.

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
- **Unit tests:** `docker compose -f docker-compose-test.yaml --profile tests run --rm feed-tests` (runs both `website/tests` and `backend/src/tests` against the test MongoDB).
- **Smoke checks:** homepage returns `200` at `http://127.0.0.1:8010/`; check `docker compose -f docker-compose-test.yaml logs fastapi` / `nginx` on failure. Note the local nginx forwards `Host` via `$http_host` (port preserved) — do not "simplify" it back to `$host`, which breaks CSRF origin checks on `:8010`.

## Browser Verification & Playwright MCP (Docker)
- **Environment:** Playwright MCP runs locally on this Mac inside Docker (`http://localhost:8931/mcp`) and drives the **local test stack** at `http://127.0.0.1:8010` — never the live site.
- **Auth (no passkeys in automation):** From a **fresh, unauthenticated** browser context, exchange the AI test token once for a normal session cookie via `POST /account/playwright/exchange/` with JSON body `{"token": "<value>"}` (same-origin fetch from a page on the test origin, e.g. `page.evaluate` with `credentials: 'same-origin'`). Success is `204` and sets the HttpOnly `token` cookie; from then on browse/click/submit like a signed-in user. Exchange while already authenticated returns `409`; invalid/expired/revoked tokens return `401`.
  - **Key source:** read the token at test time from `website/secrets/ai-test-key.txt` (gitignored — `website/secrets/`). **Never print the key, paste it into chat/logs/screenshots, or write it into any tracked file (including this rules file).** Use `wst_<token_id>_…` fingerprints only when correlating with server logs.
  - **If the exchange fails (401/403/429), stop and ask Steve to refresh the key** — do not retry with guessed/altered values, mint a new token, or fall back to the live site.
  - Token sessions are scope-limited (`tools`/`overseerr`/`ai`) and are blocked from user/token management (`/account/users/*`, `/account/tokens/*`) and system-notification management by design — a 404 there is expected, not a bug.
  - If a test needs a fresh session, start a new context and re-exchange (the old session is rejected with `409`).
- **When to use Playwright:** After making meaningful visual, layout, navigation, or interactive changes (HTML/CSS/JS/UI updates), verify with the Playwright MCP tools against the local stack. Skip browser checks for minor non-visual edits (e.g., comments, docs, pure refactoring). Prefer `curl`/unit tests for API-only changes.
- **Keep context lean (local 30B model):**
  - Prefer `browser_snapshot` (accessibility tree) and console log checks for verifying DOM structure, links, headings, and interactive flows.
  - Only take screenshots when visual verification is actually needed or explicitly requested.
- **Saving Screenshots:**
  - When taking screenshots for verification, store them in a dedicated folder inside the project (e.g., `Screenshots/<change_identifier>`.
  - Use descriptive filenames (e.g., `homepage-after-nav-update.png`).
  - Do not leave temporary test screenshots scattered in the root directory.
- **Playwright MCP screenshots land inside the Docker container** and are not reachable from the Mac host — prefer `browser_snapshot` / computed-style checks over screenshots for verification.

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
- Keep such verification scripts in `/tmp` and delete them when done; do not leave render/preview artefacts in the repo.
