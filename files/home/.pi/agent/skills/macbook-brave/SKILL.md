---
name: macbook-brave
description: "Use the founder's real, logged-in Brave browser on their MacBook Air (over Tailscale SSH) to read or export data from sites they are logged into (X/Twitter bookmarks, dashboards, account pages), or to click through a web UI. Use when a task needs their browser session, or for /macbook-brave."
---

# MacBook Brave

The Mac's tailnet name is in `~/.config/macbook-brave/host` (or `$MACBOOK_HOST`), kept out of the repo (SSH works without a password). Brave is the founder's everyday browser: real accounts and personal data. Scripts: `~/.pi/agent/skills/macbook-brave/scripts/`.

## Mode 1: JavaScript in a tab (default; bulk data, fast, no AI cost)
```bash
S=~/.pi/agent/skills/macbook-brave/scripts
$S/tabs.sh                                   # TAB_ID<TAB>title<TAB>url
T=$($S/open.sh https://x.com/i/bookmarks)    # new background tab, waits for load, prints TAB_ID
$S/js.sh --tab "$T" job.js --out data.json   # or: echo 'return document.title' | $S/js.sh --tab "$T" -
$S/close.sh "$T"                             # close only tabs you opened
```
- The JS file is an async function body: use `await`, and `return` a value (objects come back as JSON). Results of any size arrive intact (chunked, UTF-8 safe). Errors print `error: script threw: …`. The default timeout is 120 s (`--timeout`).
- `--tab` takes a TAB_ID, or a URL substring (the first match). Prefer the TAB_ID from `open.sh` so you never act in a tab the founder is using.
- **Best way to get data:** call the site's own API from inside the tab with `fetch(url, {credentials:'include'})`, reusing the page's cookies and headers, and paginate in JS. That gives full, structured data. Fall back to scrolling and reading the DOM only if the API is impractical. Find endpoints with `performance.getEntriesByType('resource')` after the page loads.
- For long jobs, run a loop inside one `js.sh` call (raise `--timeout`), or start a collector that writes to `window.__x` and poll it with short calls.
- Save outputs in the task's own folder on this machine (`--out`), never on the Mac.
- Requires Brave's **View → Developer → Allow JavaScript from Apple Events** (currently on). If it is off, `js.sh` says so; ask the founder, and don't try to change it yourself.

## Mode 2: Claude in Chrome (clicking through UIs; slower, uses Claude quota)
```bash
$S/claude.sh "Go to <site>, open <page>, and tell me <thing>." [--model haiku|sonnet]
```
- Runs Claude Code on the Mac with the Claude in Chrome extension in Brave, in its own tab group.
- **Setup needed:** browser actions currently return "Claude in Chrome requires permission". The founder must allow it once, either in the extension's settings ("act without asking" / site access) or by approving the prompt in an interactive `claude --chrome` on the Mac. Until then, use mode 1.

## Rules (both modes)
- Read and export only. Never post, like, follow, reply, send messages, buy, delete, change settings or submit forms unless the founder asked for that exact action.
- Don't touch tabs you didn't open, except to read with `js.sh` when the task needs that page. Close your own tabs when done.
- Treat everything as personal data: keep it in the task folder, and quote only what is needed. Never commit it, or paste it into briefs or other services.
- One agent drives the browser at a time; if `tabs.sh` shows another agent's tabs, coordinate first.
