# Lead sessions: ledger, /status, typed inbox and auto-wake

A lead (`/skill:lead`) spawns worktree workers, reviews them and merges. Three things keep it moving without noise: a per-project **ledger** of decisions and open work, a **typed inbox** that never types into the lead's chat, and **auto-wake**: one hidden message wakes the lead only when it matters.

## Ledger

`~/.pi/agent/skills/lead/scripts/ledger.sh` (override dir with `LEDGER_DIR`; project = main git repo basename of cwd, override `--project`). One JSON file per project under `~/.pi/agent/state/ledger/`, written atomically under flock; item ids are numeric and never reused. Kinds: `need` (decision only the founder can make), `only-you` (task only the founder can do), `decided` (lead decided, reversible, `undo ID`), `running`, `parked` (with a revive condition).

```
ledger.sh add need "text" --rec "recommended answer" --unblocks "what waits"
ledger.sh reply "ok 1 3, park 2, defaults for the rest"   # applies the founder's reply
ledger.sh ls [--kind K] [--open] [--json] | render | answer | park | undo | done | reopen
ledger.sh add running "..." --ref SLUG ; ledger.sh resolve-ref SLUG [--kind running]
```

The ledger keeps itself true for workers (skipped when the project has no ledger file): `spawn.sh` adds a `running` item (ref = slug), `report.sh done|failed` resolves it, `report.sh need` adds a `need` (or `only-you`) item with the worker's `rec`, and `close.sh` resolves leftovers.

Rules for the lead (exact text in the lead skill): record every question before asking; ask only about money/quota beyond plan, publishing, production/deploys, irreversible actions, credentials, personal data, or founder-only tasks; decide and record `decided` for everything else; use `/status`, not memory, after a gap.

## Where things show up

| Where | What | Notes |
| --- | --- | --- |
| Footer | `N need you · N running · N ready` (+ `autowake off` / `wake cap hit`) | need you = unread need/failed/stalled/exited events (not double-counting a slug with an open ledger item) + open ledger `need`/`only-you` |
| `/status` | `where.sh`: needs, ready to ship, running, parked, decided (≤ 15 lines) | merges ledger with registry/hc/git facts; `nothing open` if empty |
| `/inbox` | unread worker events (`status.sh --inbox`) | marks them seen; `--peek` does not |
| Feed tab | `feed-<lead>`: live `HH:MM slug kind message` | read-only terminal created once per lead by `spawn.sh`, own tab next to the lead |
| Lead chat | one hidden auto-wake message (below) | never shown in the chat; the lead replies to it |
| Telegram/desktop | one line for `blocked`, `error`, unexpected `exited`, and `lead wake cap hit` | `remind notify`, ≤ 1 per worker per 30 min (`LEAD_NOTIFY_GAP_SEC`) |
| Hidden note | e.g. `hidden: 2 worker reports unread, 1 needs the founder; run where.sh` | appended to each founder message by `lead-inbox.ts` (`display: false`, system prompt untouched) |

Nothing is typed into the lead chat. An `exited` event after a done report is silent; repeated identical `idle` events collapse into one.

## Typed events

One schema, `skills/lead/schemas/inbox-event.v1.json`, shared by `scripts/events.py` (the only inbox writer; `lib.sh inbox_append` and `watch.py` call it) and `extensions/lead-inbox.ts` (`parseEvent`); tests check all three agree. Fields: `v, id, ts, slug, lead, kind, summary (≤200), group, next, question (≤300), options (≤4×60), rec (≤120), only_you, sha, ahead, dirty, source`. Kinds: `done need failed stalled exited idle progress`. Invalid input never reaches `inbox/<slug>.jsonl`; it goes to `inbox/_rejected.jsonl` with the reason. Legacy lines (no `v`) stay readable but never wake.

Workers report with one command (slug, lead, group and git counts are auto-detected from the worktree; `report-done.sh` is a shim for old briefs):

```
report.sh done "one-line summary"
report.sh need "question?" --rec "recommended answer" [--opt A --opt B] [--only-you]   # then wait
report.sh failed "what broke and what you tried"
report.sh progress "short note"                                                      # never wakes
```

The watcher writes `source: watcher` events: hc `blocked` → `stalled`, hc `error` → `failed`, `exited`, heuristic `idle`, stall watchdog → `stalled` (no change for `LEAD_STALL_MIN`, default 25 min, while working, or idle without any report even with a clean tree; never while the worker's last report is need/failed/done) and the nudge → `progress`. A watcher `failed` is not final and not urgent (hc errors can be transient); an exit after the worker's own done/failed is silent.

## Auto-wake

`spawn.sh --group NAME` groups parallel workers of one phase; `--next` means "wake me when this one finishes even if its group is still running"; no group = solo. `lead-inbox.ts` decides each poll (`decideWake`, pure and unit-tested):

- **Wakes:** `need`, `failed`, `stalled`, `exited` without a done/failed, `done` with `next`, the `done` that completes its group, a `done` that leaves no worker running (solo done included).
- **Never:** `progress`, `idle`, mid-group `done`, legacy lines, events for another lead, events older than the wake start. The start is persisted per lead: `/reload` keeps it (an event that lands during the reload still wakes), a fresh start or restart catches up on the last 30 min (or since the last wake) with one coalesced wake.
- **Coalesce:** wait 60 s after the first wake-worthy event (20 s for `need`/`failed`), then one wake; ≥ 3 min between wakes except `need`/`failed`; at most 8 per hour (then the footer shows `wake cap hit` and one `remind notify`).
- **Never interrupts the founder:** only when Pi is idle with nothing queued, not compacting (`session_before_compact` … `session_compact[_failed]`), and the founder has not sent input or changed the editor text for 90 s; otherwise retried on `agent_settled`, after compaction and on the 3 s poll. A mid-turn event is delivered right after the turn settles. A failing send backs off exponentially (5 s … 5 min).
- **Delivery:** `pi.sendMessage({customType: "lead-wake", content: digest, display: false}, {deliverAs: "followUp", triggerTurn: true})`. Pi renders custom messages only when `display` is true and starts a run for `triggerTurn` while idle (checked in the Pi 1.9.1 source), so the founder sees just the lead's reply. The digest (≤ 1200 chars; questions first, then problems, then finished; the question is clipped, never `rec`) ends with the running count (from worker status files) and "Continue your plan…". Lines that do not fit become `+N more (status.sh --inbox)`; the `/inbox` cursor only moves past lines that were shown, so the rest wake the lead again.
- **Lead restart (new `$HC_TERMINAL_ID`):** on start the extension runs `status.sh --adopt`: workers registered from the same cwd whose old lead terminal is gone or no longer a live Pi chat are re-pointed to this chat (`adoptedFrom` keeps the old id so their unread events still count; the `/inbox` cursor is carried over). A live Pi lead, another machine's lead, or an hc error never loses its workers.
- **Off switch:** `/autowake off|on` (persisted per lead in `state/worktree-watchers/lead-wake/<lead>.json`) or `LEAD_AUTOWAKE=0`. `--wake` on `spawn.sh`/`watch.sh` is a no-op.
