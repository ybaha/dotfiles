# Lead sessions: ledger, /status and the quiet inbox

A lead (`/skill:lead`) spawns worktree workers, reviews them and merges. Two things keep the founder informed without noise: a per-project **ledger** of decisions and open work, and an inbox that **never types into the lead's chat**.

## Ledger

`~/.pi/agent/skills/lead/scripts/ledger.sh` (override dir with `LEDGER_DIR`; project = main git repo basename of cwd, override `--project`). One JSON file per project under `~/.pi/agent/state/ledger/`, written atomically under flock; item ids are numeric and never reused. Kinds: `need` (decision only the founder can make), `only-you` (task only the founder can do), `decided` (lead decided, reversible, `undo ID`), `running`, `parked` (with a revive condition).

```
ledger.sh add need "text" --rec "recommended answer" --unblocks "what waits"
ledger.sh reply "ok 1 3, park 2, defaults for the rest"   # applies the founder's reply
ledger.sh ls [--kind K] [--open] [--json] | render | answer | park | undo | done | reopen
```

Rules for the lead (exact text in the lead skill): record every question before asking; ask only about money/quota beyond plan, publishing, production/deploys, irreversible actions, credentials, personal data, or founder-only tasks; decide and record `decided` for everything else; use `/status`, not memory, after a gap.

## Where things show up

| Where | What | Notes |
| --- | --- | --- |
| Footer | `N need you · N running · N ready` | need you = unread blocked/error/exited/stall events + open ledger `need`/`only-you` |
| `/status` | `where.sh`: needs, ready to ship, running, parked, decided (≤ 15 lines) | merges ledger with registry/hc/git facts; `nothing open` if empty |
| `/inbox` | unread worker events (`status.sh --inbox`) | marks them seen; `--peek` does not |
| Feed tab | `feed-<lead>`: live `HH:MM slug kind message` | read-only terminal created once per lead by `spawn.sh`, own tab next to the lead |
| Telegram/desktop | one line for `blocked`, `error`, unexpected `exited` | `remind notify`, ≤ 1 per worker per 30 min (`LEAD_NOTIFY_GAP_SEC`) |
| Hidden note | e.g. `hidden: 2 worker reports unread, 1 needs the founder; run where.sh` | appended to each founder message by `lead-inbox.ts` (`display: false`, system prompt untouched) |

Worker and watcher text is never delivered into the lead chat. An `exited` event after a done report is silent; repeated identical `idle` events collapse into one.

## Wake mode

`spawn.sh --wake` (or `watch.sh <slug> --wake`, `--no-wake` to clear) records `wake: true` in the worker registration. Only then does the watcher type a batched digest line and `[lead-watch] <slug> NEEDS YOU: …` into the lead with `hc send` (Pi treats this as user input). Use it for unattended runs (`/skill:overnight`); the flag is read live per worker.
