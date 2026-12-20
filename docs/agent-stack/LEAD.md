# Lead sessions: quality loop, ledger, /status, typed inbox and auto-wake

A lead (`/skill:lead`) spawns worktree workers, verifies and reviews them and merges. Four things keep it moving without noise: a **quality loop** (brief header → verify → two-axis review → capped fix loop, optionally driven by a plan with dependencies), a per-project **ledger** of decisions and open work, a **typed inbox** that never types into the lead's chat, and **auto-wake**: one hidden message wakes the lead only when it matters. File map: `skills/lead/README.md`.

## Quality loop

1. **Brief header.** `templates/worker-brief.md` starts with front matter: `slug, base, files, check, blocked_by, group, role, kind` (`code` | `research`). `spawn.sh` validates it with `lib/brief.py` (one-line errors, schema `schemas/brief-header.v1.json`), resolves `base` to a SHA, writes the pinned copy to `state/worktree-watchers/briefs/<slug>.md` and sends that. Worker state gains `baseSha`, `brief`, `header`, `role`, `model`. A brief without a header still spawns (verify is then `limited`).
2. **Verify.** `report.sh done` starts `verify.sh <slug> --bg` detached (`LEAD_VERIFY_AUTO=0` disables). Checks: commits ahead of `baseSha` (`research`: none), clean tree (minus `.herdr-*` and `.changelog/pending.md`), every changed path matches a `files` glob, `check` passes under `LEAD_VERIFY_TIMEOUT` (900 s). Result `state/worktree-watchers/verify/<slug>.json` (`schemas/verify-result.v1.json`), check output `.log`. Pass → watcher `progress` `verify: ok`; fail → watcher `failed` `verify: <reason>` (wakes the lead). One run per slug (flock); a run that finds it busy queues one re-run.
3. **Review.** `review-pack.sh <slug> [--since SHA]` writes `state/reviews/<slug>/pack-<n>.md`: pinned brief, base, `git log`, `--stat`, `diff -U10` (capped by `LEAD_REVIEW_MAX_BYTES`, generated files listed as skipped), verify result. Two `reviewer-sonnet` runs in parallel with `templates/review-spec.md` and `templates/review-standards.md`; output lines `P0|P1|P2 | file:line | finding | fix`. The lead appends one accept/reject line per finding to `verdict.md`.
4. **Fix loop.** `fix.sh <slug> <findings>`: rounds 1–2 → `tell.sh` to the same worker; 3 → `spawn.sh --respawn --role impl-sonnet` (same branch and worktree, base kept); 4 → `--role complex`; then parked (`fix.parked`, ledger `need` "revert the slice and re-scope it", `failed` event). Each round records `fromHead`, clears the done marker and verify result, so the next done re-verifies and the next pack shows only the fix diff.
5. **Plans.** `plan.sh` keeps `state/plans/<project>/<plan>.json` (`lib/plan.py`, `schemas/plan.v1.json`): tasks with `slug, brief, role, group, blocked_by, status`. `next` refreshes statuses from the world (worker state, done marker, verify, merge), starts every task whose dependencies are verified (merged, with `merge_required`), passes `--group` and `--next` (when another task depends on it), never starts a task twice, and prints `plan complete` at the end.
6. **Messaging.** Never `hc send` a worker directly. `tell.sh <slug> "…"` is the only way to message a worker: it resolves the worker's Pi terminal from its state and refuses anything else. Watchers are hidden background terminals; text typed into one raises a `failed` event telling the lead to use `tell.sh`.
7. **Lessons.** `lessons.sh add <slug> "…"` keeps `state/lessons/<project>.md` (one line per verified slice); planning reads it. A lesson seen twice becomes a check or script.
8. **Tests never touch live state.** Every suite sets `PI_LEAD_TEST=1` and temp dirs (`WORKTREE_WATCHERS_DIR`, `LEDGER_DIR`, `LEAD_PLANS_DIR`, `LEAD_REVIEWS_DIR`, `LEAD_LESSONS_DIR`); `lib/statepath.py`, `lib.sh guard_state_write` and the extension refuse writes under the real `~/.pi/agent/state` in a test run, and `tests/run.sh` fails if the real ledger/plans/reviews/lessons changed.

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
| Footer | `N need you · N running · N ready · N unverified` (+ `autowake off` / `wake cap hit`) | ready = unread done whose verify result is ok for the reported head; other unread dones are unverified. need you = unread need/failed/stalled/exited events (not double-counting a slug with an open ledger item) + open ledger `need`/`only-you` |
| `/status` | `where.sh`: needs (incl. parked fix loops), verified waiting for merge, done unverified (with ages), merged+clean → `/skill:close-all`, running, plan progress, parked, decided (≤ 15 lines) | merges ledger with registry/hc/git/verify/plan facts; `nothing open` if empty |
| `/inbox` | unread worker events (`status.sh --inbox`) | marks them seen; `--peek` does not |
| Feed tab | `feed-<lead>`: live `HH:MM slug kind message` | read-only terminal created once per lead by `spawn.sh`, own tab next to the lead |
| Lead chat | one hidden auto-wake message (below) | never shown in the chat; the lead replies to it |
| Telegram/desktop | one line for `blocked`, `error`, unexpected `exited`, and `lead wake cap hit` | `remind notify`, ≤ 1 per worker per 30 min (`LEAD_NOTIFY_GAP_SEC`) |
| Hidden note | e.g. `hidden: 2 worker reports unread, 1 needs the founder; run where.sh` | appended to each founder message by `lead-inbox.ts` (`display: false`, system prompt untouched) |

Nothing is typed into the lead chat. An `exited` event after a done report is silent; repeated identical `idle` events collapse into one.

## Typed events

One schema, `skills/lead/schemas/inbox-event.v1.json`, shared by `lib/events.py` (the only inbox writer; `lib.sh inbox_append` and `watch.py` call it) and `extensions/lead-inbox.ts` (`parseEvent`); tests check all three agree. Fields: `v, id, ts, slug, lead, kind, summary (≤200), group, next, question (≤300), options (≤4×60), rec (≤120), only_you, sha, ahead, dirty, source`. Kinds: `done need failed stalled exited idle progress`. Invalid input never reaches `inbox/<slug>.jsonl`; it goes to `inbox/_rejected.jsonl` with the reason. Legacy lines (no `v`) stay readable but never wake.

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

- **Wakes:** `need`, `failed` (incl. `verify:` failures), `stalled`, `exited` without a done/failed, `done` with `next`, the `done` that completes its group, a `done` that leaves no worker running (solo done included). Finished lines are tagged `[verified]`, `[unverified]`, `[verify failed]` or `[verifying]`; with plan files the digest adds `Plan <name>: N ready, M blocked. Run plan.sh next <name>…`.
- **Self-check:** a done the lead has seen but left for 15 min (marker still there, no `verdict.md` written since, not older than the wake start) wakes once more under `Waiting on you:` (≤ 3 lines; counts toward the cap; persisted per done id).
- **Never:** `progress`, `idle`, mid-group `done`, legacy lines, events for another lead, events older than the wake start. The start is persisted per lead: `/reload` keeps it (an event that lands during the reload still wakes), a fresh start or restart catches up on the last 30 min (or since the last wake) with one coalesced wake.
- **Coalesce:** wait 60 s after the first wake-worthy event (20 s for `need`/`failed`), then one wake; ≥ 3 min between wakes except `need`/`failed`; at most 8 per hour (then the footer shows `wake cap hit` and one `remind notify`).
- **Never interrupts the founder:** only when Pi is idle with nothing queued, not compacting (`session_before_compact` … `session_compact[_failed]`), and the founder has not sent input or changed the editor text for 90 s; otherwise retried on `agent_settled`, after compaction and on the 3 s poll. A mid-turn event is delivered right after the turn settles. A failing send backs off exponentially (5 s … 5 min).
- **Delivery:** `pi.sendMessage({customType: "lead-wake", content: digest, display: false}, {deliverAs: "followUp", triggerTurn: true})`. Pi renders custom messages only when `display` is true and starts a run for `triggerTurn` while idle (checked in the Pi 1.9.1 source), so the founder sees just the lead's reply. The digest (≤ 1200 chars; questions first, then problems, then finished; the question is clipped, never `rec`) ends with the running count (from worker status files) and "Continue your plan…". Lines that do not fit become `+N more (status.sh --inbox)`; the `/inbox` cursor only moves past lines that were shown, so the rest wake the lead again.
- **Lead restart (new `$HC_TERMINAL_ID`):** on start the extension runs `status.sh --adopt`: workers registered from the same cwd whose old lead terminal is gone or no longer a live Pi chat are re-pointed to this chat (`adoptedFrom` keeps the old id so their unread events still count; the `/inbox` cursor is carried over). A live Pi lead, another machine's lead, or an hc error never loses its workers.
- **Off switch:** `/autowake off|on` (persisted per lead in `state/worktree-watchers/lead-wake/<lead>.json`) or `LEAD_AUTOWAKE=0`. `--wake` on `spawn.sh`/`watch.sh` is a no-op.

## Added 2026-12-20

`hold.sh <slug> [on|off]` (no stall nudges for parked/finished workers), `LEAD_MAX_WORKERS` + `spawn.sh --allow-over-cap`, `LEAD_CONTEXT_WARN_TOKENS` (lead context warning, default 400k), `LEAD_UNMERGED_HOURS` (`where.sh` flags verified-but-unmerged), review packs include check results, `<repo>/.herdr/known-failing.txt` baseline, standing `deploy: auto|ask` per project, work-order **Target** section. Details: `skills/lead/SKILL.md`.
