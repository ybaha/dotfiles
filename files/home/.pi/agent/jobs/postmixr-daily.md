---
name: postmixr-daily
schedule: *-*-* 07:30:00
cwd: /home/baha/code/postmixr
model: claude-bridge/claude-sonnet-5-5:high
timeout: 45m
enabled: true
notify: on-action
max_quota_used: 85
---
Check how Postmixr did in the last 24 hours and tell me what needs action.

This is a READ-ONLY health and analytics check of production (the Hetzner VPS `root@vps1`, pm2 apps `postmixr-server`, `postmixr-worker`, `postmixr-pgboss-dashboard`). The user has authorised read-only access. You may only look and propose. You must NOT change code, edit or delete anything on the VPS, restart or reload pm2 processes, run migrations, deploy, push, touch Stripe, or run any SQL that is not a plain SELECT. Do not create credentials or scripts on the VPS: send SQL and Python to it on stdin as shown below. Never print secrets, env contents, emails, user ids, anonymous ids, IPs, URLs, filenames, Stripe ids or any personal data: counts, rates, medians and error codes only. If a result contains something personal, leave it out of the report.

## How to read production (only these paths; verified to work)

1. Health (HTTP GET only):
   `curl -s -m 15 -w ' http=%{http_code}\n' https://api.postmixr.com/api/healthz`
   `curl -s -m 15 -w ' http=%{http_code}\n' https://api.postmixr.com/api/readyz`
   Expected: `{"ok":true} http=200`. readyz also checks the database.

2. Database, SELECT only. Put the SQL in a local heredoc and pipe it to psql through ssh (the session is forced read-only; do not try to override that):
   ```
   ssh -q -o BatchMode=yes -o ConnectTimeout=10 root@vps1 'cd /root/code/postmixr/apps/server && set -a && . ./.env.local && set +a && PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=45000" timeout 60 psql "$DATABASE_URL" -X -A -F"|" -v ON_ERROR_STOP=0' <<'SQL'
   ...queries...
   SQL
   ```
   Always filter `NOT is_internal` on `product_events`. Exclude manual subscriptions (`stripe_subscription_id like 'manual%'`). Distinct people = `coalesce(user_id::text, anonymous_id)`. Query shapes that work (adapt them if a column changed; check `packages/db/src/schema/` in your cwd if a query errors):
   - Signups: `select count(*) filter (where created_at >= now()-interval '24 hours') last24h, count(*) filter (where created_at >= now()-interval '48 hours' and created_at < now()-interval '24 hours') prev24h from "user";`
   - Active people: `select count(distinct coalesce(user_id::text, anonymous_id)) filter (where created_at >= now()-interval '24 hours') last24h, count(distinct coalesce(user_id::text, anonymous_id)) filter (where created_at < now()-interval '24 hours') prev24h from product_events where not is_internal and created_at >= now()-interval '48 hours';`
   - Jobs per tool and status (last24h vs prev24h) from `video_tool_jobs` grouped by `tool_slug, status`; median seconds to complete: `percentile_cont(0.5) within group (order by extract(epoch from completed_at-created_at))` for `status='completed'`; failures grouped by `error_code` with last24h and prev24h counts. Known user-caused codes (not product bugs): SOURCE_NOT_VIDEO, VIDEO_TOO_LONG, SOURCE_UNAVAILABLE, YOUTUBE_*/INSTAGRAM_* private/age/region/login codes, AUDIT_ACCOUNT_NOT_FOUND, AUDIT_INVALID_HANDLE, AUDIT_TOO_FEW_VIDEOS. Treat SOURCE_FETCH_FAILED, AUDIT_TOO_FEW_DEEP_DIVES and any new code as possible product or upstream problems.
   - Queue health (pg-boss, schema `pgboss`): overdue work `select name, state, count(*), min(start_after) from pgboss.job where state in ('created','retry') and start_after < now()-interval '10 minutes' group by 1,2;` and stuck work `select name, count(*) from pgboss.job where state='active' and started_on < now()-interval '30 minutes' group by 1;` plus failed counts in the last 24h by queue. Queues of interest: publish-post, video-tools, video-tools-failed, lifecycle-email, analytics-snapshot. Known: `lifecycle-email` rows in state `created` are expected while lifecycle emails are disabled; and `publish-post` rows in `created` with a future `start_after` are scheduled posts. Only overdue ones matter.
   - Errors: `product_events where name='error' and not is_internal` grouped by `props->>'kind'`, `props->>'area'`, `coalesce(props->>'errorCode', props->>'code')`, `severity`, last24h vs prev24h; exclude `coalesce(props->>'outcome','') in ('recovered','prevented')` and `coalesce(props->>'class','unknown') = 'user_input'`. Also `publish_failures` grouped by `platform, error_kind`.
   - Money: `subscriptions` (not manual) grouped by `plan, status` with counts created/updated in the last 24h; `credit_grants` count and sum of `credits` last24h vs prev24h; `product_events` names `checkout_started`, `checkout_completed`, `limit_hit`, `pricing_viewed` (last24h vs prev24h). A checkout with no matching subscription/credit grant, a `past_due`/`canceled` jump, or a drop to zero in a normally non-zero stream is an anomaly.

3. Server logs: pm2 writes JSON log lines (info and errors alike) to the error stream. Use this exact aggregation, which prints counts only, never message text:
   ```
   ssh -q -o BatchMode=yes root@vps1 'python3 -' <<'PY'
   import json, glob, re, collections, datetime as dt
   now = dt.datetime.now(dt.timezone.utc)
   bad = re.compile(r"fail|error|exception|timeout|retry|warn|crash|unhandled|reject", re.I)
   for proc in ("server", "worker"):
       files = sorted(glob.glob(f"/root/.pm2/logs/postmixr-{proc}-error-*__*.log"))[-3:]
       files += glob.glob(f"/root/.pm2/logs/postmixr-{proc}-error-[0-9]*[0-9].log")
       c = collections.defaultdict(collections.Counter)
       for f in sorted(set(files)):
           for line in open(f, errors="replace"):
               try: o = json.loads(line)
               except Exception: continue
               ts = o.get("ts")
               if not ts: continue
               age = (now - dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))).total_seconds()
               w = "last24h" if age < 86400 else ("prev24h" if age < 172800 else None)
               kind = o.get("errorKind") or o.get("failureKind")
               if not w or not (kind or o.get("code") or bad.search(str(o.get("msg")))): continue
               c[(proc, o.get("scope"), o.get("msg"), kind, o.get("code"))][w] += 1
       print(f"== {proc} (scope|msg|kind|code|last24h|prev24h)")
       for k, v in sorted(c.items(), key=lambda kv: -kv[1]["last24h"])[:12]:
           print("|".join(str(x) for x in k[1:]), v["last24h"], v["prev24h"], sep="|")
   PY
   ```
   For a quick tail you may also run `ssh -q -o BatchMode=yes root@vps1 'pm2 logs postmixr-server --lines 100 --nostream'` (same for `postmixr-worker`). Treat raw lines as sensitive: summarise, never paste them. Known baseline noise: `rpc|procedure_error|orpc|UNAUTHORIZED` is roughly 500 a day (logged-out visitors); only a big change matters.

4. Process health: `ssh -q -o BatchMode=yes root@vps1 'pm2 jlist'` piped through a tiny local python filter that prints, for the three postmixr apps only, `name status restart_time` and uptime in hours (`(now_ms - pm2_env.pm_uptime)/3.6e6`). A restart in the last 24 hours (uptime under 24h) or any status other than `online` is worth reporting. Other apps on that VPS are not yours: ignore them.

Do not run heavy queries more than once. Put `timeout` on everything. If ssh or psql fails, say so in the report with the exact failing step (no secrets) and give verdict FAILED for that area, but continue with the other areas.

## What to cover in the report
- Verdict first, then a 5-10 line "numbers" section: signups (and active people) vs the previous 24h; analyzer/tool jobs, success rate and median time per tool; new failure codes versus the previous 24h; queue health; payments/credits; health URLs and restarts.
- Decide the verdict: OK when health is up, no new failure code, no queue backlog or stuck job, and nothing moved more than about 30% on a stream with at least 30 events (small samples are noise: say so). ACTION NEEDED when anything needs a human. FAILED only when you could not complete the check.
- Regressions versus the previous 24h and anything new since yesterday's report (read the last report in `~/.pi/agent/state/job-runs/postmixr-daily/` if present and say what changed).
- For EVERY problem: what you saw (numbers), likely cause (label guesses as guesses), severity (P1 = users blocked or money at risk now, P2 = needs fixing this week, P3 = watch), the exact proposed fix (file/area in the postmixr repo, or the exact command a human would run) and whether a code change is needed. Propose only; never apply.
- Aggregates only: no emails, ids, URLs, filenames or raw log lines in the report.
