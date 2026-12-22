# Project Context: www.schleising.net

## Hosting & Deployment (Syncthing)
- **Live Site URL:** `https://www.schleising.net`
- **No local web server required:** The site is hosted on a separate remote machine (not this Mac).
- **Deployment mechanism:** Files edited in this local workspace are automatically synchronized to the remote host via **Syncthing**.
- **Do NOT** attempt to run deployment scripts, `rsync`, `scp`, or start a local dev server to preview changes unless explicitly asked.
- **Sync Delay:** After saving edits to HTML, CSS, JS, or template/backend files, **wait a few seconds** (e.g. 2–5 seconds) before testing the live URL so Syncthing has time to propagate the changes to the host. If the page still shows the old version, wait briefly and hard-reload/retry before assuming the edit failed.

## Browser Verification & Playwright MCP (Docker)
- **Environment:** Playwright MCP runs locally on this Mac inside Docker (`http://localhost:8931/mcp`) and accesses the live site over HTTPS (`https://www.schleising.net`).
- **When to use Playwright:** After making meaningful visual, layout, navigation, or interactive changes (HTML/CSS/JS/UI updates), use the Playwright MCP tools to verify the live site. Skip browser checks for minor non-visual edits (e.g., comments, docs, pure refactoring).
- **Keep context lean (local 30B model):**
  - Prefer `browser_snapshot` (accessibility tree) and console log checks for verifying DOM structure, links, headings, and interactive flows.
  - Only take screenshots when visual verification is actually needed or explicitly requested.
- **Saving Screenshots:**
  - When taking screenshots for verification, store them in a dedicated folder inside the project (e.g., `Screenshots/<change_identifier>`.
  - Use descriptive filenames (e.g., `homepage-after-nav-update.png`).
  - Do not leave temporary test screenshots scattered in the root directory.
