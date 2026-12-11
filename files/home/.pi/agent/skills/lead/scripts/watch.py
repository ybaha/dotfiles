#!/usr/bin/env python3
"""Watch one worker terminal; quiet by default.

Every event is appended to ``$STATE/inbox/<slug>.jsonl`` (kinds: done, idle,
blocked, error, exited, stall, nudged). With ``wake`` false (default): nothing is
``hc send`` to the lead; ``blocked``/``error``/unexpected ``exited`` use
``remind notify`` once per worker per gap. With ``wake`` true: digest batching
and ``[lead-watch] … NEEDS YOU`` lines behave as before (no remind). Digest goes
only when the lead is idle/done and workers have settled (debounce) or the min gap
elapsed. Stall watchdog nudges the *worker* terminal once per episode.
``report-done.sh`` writes the ``done`` marker and inbox event. Exited with a done
marker is silent (status only). Writes PID under ``$STATE/watch-pid/``.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import select
import shlex
import subprocess
import sys
import time
from pathlib import Path

SETTLE = 5.0
UNBLOCK_WAIT = 6 * 3600
MAX_NOTICES = 100
STOPPED = ('done', 'idle')
NEEDS_PERSON = ('blocked', 'error')
DEFAULT_QUIET = int(os.environ.get('LEAD_WATCH_QUIET_SEC', 300))
DEFAULT_TTL = int(os.environ.get('LEAD_WATCH_TTL_SEC', 12 * 3600))
TIMER_POLL = 2.0
IMMEDIATE = ('blocked', 'error', 'exited')
BATCHED = ('done', 'idle', 'stall', 'nudged')
DIGEST_GAP = int(os.environ.get('LEAD_DIGEST_MIN_GAP_SEC', 900))
DIGEST_DEBOUNCE = int(os.environ.get('LEAD_DIGEST_DEBOUNCE_SEC', 30))
DIGEST_POLL = 5.0
STALL_MIN = float(os.environ.get('LEAD_STALL_MIN', 45))
STALL_POLL = float(os.environ.get('LEAD_STALL_POLL_SEC', 60))
NOTIFY_GAP = int(os.environ.get('LEAD_NOTIFY_GAP_SEC', 1800))
NOTIFY_CMD = shlex.split(os.environ.get('LEAD_NOTIFY_CMD', 'remind notify'))
FOUNDER_NOTIFY_KINDS = frozenset(('blocked', 'error', 'exited'))
SLUG_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
NUDGE_TEXT = ('You look stalled (no file or commit change for {n} min). Say what you wait on. '
              'If a command hangs, interrupt it. Never run servers in the foreground. Commit WIP.')
MAX_SEND_ATTEMPTS = 5
SEND_BACKOFF = (0.5, 1.0, 2.0, 4.0, 8.0)


def log(text):
    print(f'[{time.strftime("%H:%M:%S")}] {text}', file=sys.stderr, flush=True)


def hc(*args, timeout=130):
    return subprocess.run(['hc', *args], capture_output=True, text=True, timeout=timeout)


class Stream:
    """`hc events` lines, readable with a deadline."""

    def __init__(self, *args):
        self.proc = subprocess.Popen(
            ['hc', 'events', *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.fd, self.buffer, self.ended = self.proc.stdout.fileno(), b'', False

    def read(self, timeout):
        while True:
            line, found, rest = self.buffer.partition(b'\n')
            if found:
                self.buffer = rest
                try:
                    return json.loads(line)
                except ValueError:
                    continue
            if self.ended:
                return False
            ready, _, _ = select.select([self.fd], [], [], timeout)
            if not ready:
                return None
            chunk = os.read(self.fd, 65536)
            if not chunk:
                self.ended = True
            self.buffer += chunk

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.proc.stdout.close()


def state_of(event):
    if 'terminals' in event:
        return 'snapshot', {
            t['address']: (t.get('status') or {}).get('state')
            if t.get('state') == 'live' else 'finished'
            for t in event['terminals']
        }
    params = event.get('params') or {}
    if params.get('type') == 'status':
        return 'status', ((params.get('data') or {}).get('status') or {}).get('state')
    if params.get('type') == 'finished':
        return 'finished', None
    return None, None


def agents_running(address):
    screen = hc('read', '--lines', '10', address, timeout=30)
    tail = [line for line in screen.stdout.splitlines() if line.strip()][-6:]
    return screen.returncode == 0 and any(
        re.fullmatch(r'\s*[1-9]\d* running agents?\s*', line) for line in tail)


def git_counts(state):
    wt, base = state.get('worktreePath'), state.get('base') or 'master'
    slug = state['slug']
    parts = []
    try:
        ahead = subprocess.run(
            ['git', '-C', wt, 'rev-list', '--count', f'{base}..worktree/{slug}'],
            capture_output=True, text=True, timeout=15)
        dirty = subprocess.run(
            ['git', '-C', wt, 'status', '--porcelain'], capture_output=True, text=True, timeout=15)
        if ahead.returncode == 0:
            parts.append(f'worktree/{slug} is {ahead.stdout.strip()} commit(s) ahead of {base}')
        if dirty.returncode == 0:
            lines = [line for line in dirty.stdout.splitlines() if not line[3:].startswith('.herdr-')]
            parts.append(f'{len(lines)} uncommitted file(s)')
    except (OSError, subprocess.SubprocessError):
        pass
    return '; '.join(parts)


def git_fingerprint(state):
    wt, base = state.get('worktreePath'), state.get('base') or 'master'
    slug = state['slug']
    sha, ahead, dirty = '', '', ''
    try:
        head = subprocess.run(['git', '-C', wt, 'rev-parse', 'HEAD'],
                              capture_output=True, text=True, timeout=15)
        if head.returncode == 0:
            sha = head.stdout.strip()
        ac = subprocess.run(['git', '-C', wt, 'rev-list', '--count', f'{base}..worktree/{slug}'],
                            capture_output=True, text=True, timeout=15)
        if ac.returncode == 0:
            ahead = ac.stdout.strip()
        dc = subprocess.run(['git', '-C', wt, 'status', '--porcelain'],
                              capture_output=True, text=True, timeout=15)
        if dc.returncode == 0:
            lines = [line for line in dc.stdout.splitlines() if not line[3:].startswith('.herdr-')]
            dirty = str(len(lines))
    except (OSError, subprocess.SubprocessError):
        pass
    return sha, ahead, dirty


def screen_msg_hash(address):
    screen = hc('read', '--lines', '40', address, timeout=30)
    if screen.returncode != 0:
        return ''
    lines = [line for line in screen.stdout.splitlines() if line.strip()]
    body = '\n'.join(lines[:-8] if len(lines) > 8 else lines)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def idle_fingerprint(state, address):
    sha, ahead, dirty = git_fingerprint(state)
    msg = screen_msg_hash(address)
    return f'{sha}|{ahead}|{dirty}|{msg}'


def inbox_append(root, slug, kind, msg, sha=''):
    """Append one event line with a single O_APPEND write (atomic for short lines)."""
    directory = Path(root) / 'inbox'
    path = directory / f'{slug}.jsonl'
    if directory.is_symlink() or path.is_symlink():
        log(f'refuse: symlinked inbox path for {slug}')
        return False
    directory.mkdir(parents=True, exist_ok=True)
    clean = ''.join(ch for ch in str(msg) if ch >= ' ')[:200]
    event = {'ts': int(time.time()), 'slug': slug, 'kind': kind, 'msg': clean}
    if sha:
        event['sha'] = sha
    data = (json.dumps(event, separators=(',', ':')) + '\n').encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return True


def read_inbox(root, slug):
    path = Path(root) / 'inbox' / f'{slug}.jsonl'
    events = []
    try:
        if path.is_symlink():
            return events
        for line in path.read_text().splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                events.append({})
    except OSError:
        pass
    return events


def last_idle_msg(root, slug):
    for event in reversed(read_inbox(root, slug)):
        if event.get('kind') == 'idle':
            return event.get('msg')
    return None


def skip_duplicate_idle(root, slug, msg):
    prior = last_idle_msg(root, slug)
    return prior is not None and prior == msg


def write_status(root, slug, state):
    directory = Path(root) / 'status'
    try:
        if directory.is_symlink():
            return
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / f'.{slug}.{os.getpid()}'
        tmp.write_text(json.dumps({'slug': slug, 'state': state or 'unknown', 'ts': int(time.time())}))
        os.replace(tmp, directory / f'{slug}.json')
    except OSError:
        pass


def lead_key(lead):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', lead or 'default')


def load_json(path, default):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def lead_workers(root, lead):
    workers = []
    for path in sorted(Path(root).glob('*.json')):
        if path.name.startswith('.'):
            continue
        state = load_json(path, {})
        slug = state.get('slug') or ''
        if SLUG_RE.match(slug) and (state.get('lead') or {}).get('terminal') == lead:
            workers.append(state)
    return workers


def hc_json(*args):
    try:
        out = hc(*args, timeout=30)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def digest_text(pending):
    reports, stalled, nudged = [], [], []
    for ev in pending:
        slug = ev.get('slug', '?')
        bucket = {'done': reports, 'idle': reports, 'stall': stalled, 'nudged': nudged}.get(ev.get('kind'))
        if bucket is not None and slug not in bucket:
            bucket.append(slug)

    def names(items):
        shown = ', '.join(items[:5])
        return f'({shown}{f", +{len(items) - 5} more" if len(items) > 5 else ""})'

    parts = []
    if reports:
        parts.append(f'{len(reports)} report{"s" if len(reports) != 1 else ""} ready {names(reports)}')
    if stalled:
        parts.append(f'{len(stalled)} stalled {names(stalled)}')
    if nudged:
        parts.append(f'{len(nudged)} nudged {names(nudged)}')
    return f'[lead-inbox] {"; ".join(parts)}. Run: status.sh --inbox'


def digest_tick(root, lead, now=None, gap=None, debounce=None):
    """Send at most one batched digest to ``lead``; True if one was sent."""
    now = time.time() if now is None else now
    gap = DIGEST_GAP if gap is None else gap
    debounce = DIGEST_DEBOUNCE if debounce is None else debounce
    root = Path(root)
    if not lead:
        return False
    try:
        lock = open(root / 'digest.lock', 'a')
    except OSError:
        return False
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        key = lead_key(lead)
        dpath = root / 'digest' / f'{key}.json'
        dstate = load_json(dpath, {})
        digested = dstate.get('digested') if isinstance(dstate.get('digested'), dict) else {}
        seen = load_json(root / 'inbox-seen' / f'{key}.json', {})
        pending, totals = [], {}
        for worker in lead_workers(root, lead):
            slug = worker['slug']
            events = read_inbox(root, slug)
            totals[slug] = len(events)
            start = max(int(digested.get(slug) or 0), int(seen.get(slug) or 0))
            if start > len(events):
                start = 0
            pending += [ev for ev in events[start:] if ev.get('kind') in BATCHED]

        def save():
            dpath.parent.mkdir(parents=True, exist_ok=True)
            tmp = dpath.with_name(f'.{key}.{os.getpid()}')
            tmp.write_text(json.dumps(dstate))
            os.replace(tmp, dpath)

        if not pending:
            if dstate.pop('settled_since', None) is not None:
                save()
            return False
        info = hc_json('get', lead)
        if ((info or {}).get('status') or {}).get('state') not in ('idle', 'done'):
            return False
        listing = hc_json('ls') or {}
        names = {w['slug'] for w in lead_workers(root, lead)}
        addresses = {w.get('terminal') for w in lead_workers(root, lead)}
        working = any(
            t.get('status') == 'working' and (t.get('name') in names or t.get('address') in addresses)
            for t in listing.get('terminals', []))
        if working:
            if dstate.pop('settled_since', None) is not None:
                save()
        elif dstate.get('settled_since') is None:
            dstate['settled_since'] = now
            save()
        reference = max(float(dstate.get('last_ts') or 0), min(float(ev.get('ts') or now) for ev in pending))
        settled_ready = (not working and now - float(dstate.get('settled_since') or now) >= debounce)
        if not (settled_ready or now - reference >= gap):
            return False
        text = digest_text(pending)
        if hc('send', lead, text).returncode != 0:
            log(f'digest send to {lead} failed; will retry')
            return False
        log(f'digest to {lead}: {text}')
        dstate.update({'last_ts': now, 'digested': {**digested, **totals}})
        dstate.pop('settled_since', None)
        save()
        return True
    finally:
        lock.close()


class StallTracker:
    def __init__(self):
        self.episode = False
        self.nudged = False


def _dirty_info(wt):
    """(dirty count, newest mtime of dirty files) ignoring .herdr-* files."""
    out = subprocess.run(['git', '-C', wt, 'status', '--porcelain'],
                         capture_output=True, text=True, timeout=30)
    count, newest = 0, 0.0
    for line in out.stdout.splitlines()[:500]:
        name = line[3:].split(' -> ')[-1].strip('"')
        if not name or name.startswith('.herdr-'):
            continue
        count += 1
        try:
            newest = max(newest, os.stat(os.path.join(wt, name)).st_mtime)
        except OSError:
            pass
    return count, newest


def stall_tick(root, state, address, tracker, now=None, stall_min=None):
    """Record a ``stall`` event (and nudge a turn-ended worker once per episode)."""
    now = time.time() if now is None else now
    stall_sec = (STALL_MIN if stall_min is None else stall_min) * 60
    slug, wt = state['slug'], state.get('worktreePath')
    info = hc_json('get', address)
    if not info or info.get('state') == 'finished' or not wt:
        return False
    st = (info.get('status') or {}).get('state')
    if st not in ('working', 'idle', 'done'):
        return False
    try:
        dirty, newest = _dirty_info(wt)
        commit = subprocess.run(['git', '-C', wt, 'log', '-1', '--format=%ct'],
                                capture_output=True, text=True, timeout=30)
        commit_ts = float(commit.stdout.strip() or 0) if commit.returncode == 0 else 0.0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    status_ts = float(info.get('status_ms') or 0) / 1000
    activity = max(commit_ts, newest, status_ts)
    marker = (Path(root) / 'done' / f'{slug}.json').is_file()
    candidate = st == 'working' or (dirty > 0 and not marker)
    if not candidate or now - activity < stall_sec:
        tracker.episode = tracker.nudged = False
        return False
    minutes = int((now - activity) // 60)
    if not tracker.episode:
        tracker.episode, tracker.nudged = True, False
        inbox_append(root, slug, 'stall', f'{st}, no file or commit change for {minutes} min')
        log(f'stall: {slug} {st} for {minutes} min')
    if st in ('idle', 'done') and not tracker.nudged:
        if hc('send', address, NUDGE_TEXT.format(n=minutes)).returncode == 0:
            tracker.nudged = True
            inbox_append(root, slug, 'nudged', f'nudged after {minutes} min without changes')
            log(f'nudged {address} ({slug})')
    return True


def deliver(lead, text, slug):
    unblock_waited = False
    for attempt in range(MAX_SEND_ATTEMPTS):
        sent = hc('send', lead, text)
        if sent.returncode == 0:
            log(f'told {lead}: {text}')
            return True
        if sent.returncode == 9 and not unblock_waited:
            unblock_waited = True
            log(f'{lead} is blocked; waiting for it to continue before telling it')
            stream = Stream('--terminal', lead)
            try:
                deadline = time.monotonic() + UNBLOCK_WAIT
                while time.monotonic() < deadline:
                    event = stream.read(deadline - time.monotonic())
                    if event in (None, False):
                        break
                    kind, value = state_of(event)
                    if kind == 'finished' or (kind == 'status' and value != 'blocked'):
                        break
            finally:
                stream.close()
            continue
        if attempt + 1 < MAX_SEND_ATTEMPTS:
            delay = SEND_BACKOFF[min(attempt, len(SEND_BACKOFF) - 1)]
            log(f'send failed (attempt {attempt + 1}/{MAX_SEND_ATTEMPTS}); retry in {delay}s')
            time.sleep(delay)
            continue
        error = (sent.stderr or sent.stdout).strip()[:200]
        log(f'could not tell {lead} about {slug}: {error}')
        return False
    return False


def lead_of(state_file):
    try:
        with open(state_file) as handle:
            state = json.load(handle)
        return state, (state.get('lead') or {}).get('terminal') or ''
    except (OSError, ValueError, json.JSONDecodeError):
        return {}, ''


def wake_enabled(state_file):
    try:
        with open(state_file) as handle:
            return bool(json.load(handle).get('wake'))
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def founder_notify_text(slug, kind, project):
    verbs = {'blocked': 'is blocked', 'error': 'hit an error', 'exited': 'exited without a report'}
    verb = verbs.get(kind, kind)
    if project:
        text = f'[{project}] {slug} {verb}'
    else:
        text = f'{slug} {verb}'
    return text[:120]


def notify_founder(root, slug, kind, project=''):
    if kind not in FOUNDER_NOTIFY_KINDS:
        return
    root = Path(root)
    notified_dir = root / 'notified'
    path = notified_dir / f'{slug}.json'
    now = int(time.time())
    try:
        if path.is_file() and not path.is_symlink():
            prior = load_json(path, {})
            if now - int(prior.get('ts') or 0) < NOTIFY_GAP:
                log(f'founder notify suppressed for {slug} ({kind})')
                return
    except OSError:
        pass
    text = founder_notify_text(slug, kind, project)
    cmd = [*NOTIFY_CMD, text]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or '').strip()[:200]
            log(f'founder notify failed for {slug} (rc={result.returncode}): {detail}')
            return
    except (OSError, subprocess.SubprocessError) as err:
        log(f'founder notify failed for {slug}: {err}')
        return
    try:
        notified_dir.mkdir(parents=True, exist_ok=True)
        tmp = notified_dir / f'.{slug}.{os.getpid()}'
        tmp.write_text(json.dumps({'ts': now, 'kind': kind}))
        os.replace(tmp, path)
        log(f'founder notified: {text}')
    except OSError as err:
        log(f'founder notify state write failed: {err}')


def marker_paths(state_file, slug):
    root = Path(state_file).parent
    return root / 'done' / f'{slug}.json', root / 'watch-pid' / f'{slug}.pid'


def read_marker(path):
    try:
        text = path.read_text()
        return text, json.loads(text)
    except (OSError, json.JSONDecodeError, ValueError):
        return None, None


def proc_start_ticks(pid=None):
    pid = pid or os.getpid()
    try:
        with open(f'/proc/{pid}/stat') as handle:
            data = handle.read()
        end = data.rfind(')')
        fields = data[end + 2:].split()
        return fields[19]
    except (OSError, IndexError):
        return ''


def install_pid_file(pid_path, slug):
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    if pid_path.is_symlink():
        log(f'refuse: symlinked watcher PID file {pid_path}')
        raise SystemExit(2)
    ticks = proc_start_ticks()
    pid_path.write_text(f'{os.getpid()}\n{ticks}\n')


def remove_pid_file(pid_path):
    try:
        if not pid_path.is_file() or pid_path.is_symlink():
            return
        first = pid_path.read_text().splitlines()[:1]
        if not first or first[0].strip() != str(os.getpid()):
            log(f'leave PID file owned by pid {first[0] if first else "?"}')
            return
        pid_path.unlink(missing_ok=True)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slug', required=True)
    parser.add_argument('--state', required=True)
    parser.add_argument('--settle', type=float, default=SETTLE)
    parser.add_argument('--quiet', type=float, default=DEFAULT_QUIET,
                        help='idle seconds before heuristic notice (env LEAD_WATCH_QUIET_SEC)')
    parser.add_argument('--ttl', type=float, default=float(DEFAULT_TTL),
                        help='exit after this many seconds without state change (env LEAD_WATCH_TTL_SEC)')
    args = parser.parse_args()

    root = Path(args.state).parent
    marker_path, pid_path = marker_paths(args.state, args.slug)
    install_pid_file(pid_path, args.slug)

    last_marker_body = None
    heuristic_sent = set()
    idle_since = None
    last_change = time.monotonic()
    tracker = StallTracker()
    next_digest = next_stall = 0.0

    def touch_activity():
        nonlocal last_change
        last_change = time.monotonic()

    def notify_lead(kind, address):
        """Record inbox event; wake mode interrupts lead chat, else remind notify."""
        state, lead = lead_of(args.state)
        inbox_append(root, args.slug, kind, f'worker {address} {kind}')
        project = os.path.basename(state.get('repoRoot') or '')
        if wake_enabled(args.state):
            if not lead:
                log('no lead terminal recorded; nothing to tell')
                return False
            return deliver(lead, f'[lead-watch] {args.slug} NEEDS YOU: {kind}', args.slug)
        notify_founder(root, args.slug, kind, project)
        return False

    def maybe_marker_notice():
        """A new marker is only activity: report-done.sh already wrote the inbox event."""
        nonlocal last_marker_body
        body, _ = read_marker(marker_path)
        if not body or body == last_marker_body:
            return False
        last_marker_body = body
        touch_activity()
        return True

    def maybe_heuristic_notice(address):
        nonlocal idle_since
        if marker_path.is_file() or idle_since is None:
            return False
        if time.monotonic() - idle_since < args.quiet:
            return False
        if agents_running(address):
            idle_since = time.monotonic()
            return False
        state, _ = lead_of(args.state)
        fp = idle_fingerprint(state, address)
        if fp in heuristic_sent:
            return False
        heuristic_sent.add(fp)
        tail = git_counts(state)
        msg = f'idle, no report (heuristic). {tail}'.strip()
        if skip_duplicate_idle(root, args.slug, msg):
            touch_activity()
            return False
        inbox_append(root, args.slug, 'idle', msg)
        touch_activity()
        return True

    stream = Stream('--label', f'dotfiles.worker={args.slug}')
    status, worker, was_working, sent, pending = {}, None, False, 0, None
    try:
        while sent < MAX_NOTICES:
            if time.monotonic() - last_change >= args.ttl:
                log(f'no state change for {int(args.ttl)}s; exiting')
                return 0

            wait = TIMER_POLL
            if pending is not None:
                wait = min(wait, max(0.0, pending[1] - time.monotonic()))
            if idle_since is not None:
                wait = min(wait, max(0.0, (idle_since + args.quiet) - time.monotonic()))

            event = stream.read(wait if wait > 0 else TIMER_POLL)

            if worker:
                maybe_marker_notice()
                if status.get(worker) in STOPPED:
                    maybe_heuristic_notice(worker)
                now = time.monotonic()
                if now >= next_stall:
                    next_stall = now + STALL_POLL
                    state, _ = lead_of(args.state)
                    stall_tick(root, state, worker, tracker)
            now = time.monotonic()
            if now >= next_digest:
                next_digest = now + DIGEST_POLL
                if wake_enabled(args.state):
                    _, lead = lead_of(args.state)
                    digest_tick(root, lead)

            if event is None:
                if pending is not None and time.monotonic() >= pending[1]:
                    if agents_running(worker):
                        log('turn ended with background agents still running; waiting for the next done')
                        pending = None
                        continue
                    pending = None
                    idle_since = time.monotonic()
                    touch_activity()
                    maybe_marker_notice()
                continue

            if event is False:
                log('event stream ended')
                return 1

            kind, value = state_of(event)
            if kind == 'snapshot':
                live = {a: s for a, s in value.items() if s != 'finished'}
                if not live:
                    log('worker terminal is gone; nothing to watch')
                    return 0
                worker, current = sorted(live.items())[0]
                status[worker] = current
                write_status(root, args.slug, current)
                was_working = current == 'working'
                touch_activity()
                if current in NEEDS_PERSON:
                    notify_lead(current, worker)
                    sent += 1
                elif current in STOPPED:
                    idle_since = idle_since or time.monotonic()
                continue

            address = (event.get('params') or {}).get('terminal')
            if address is None or (worker and address != worker):
                continue
            worker = worker or address

            if kind == 'finished':
                write_status(root, args.slug, 'exited')
                if marker_path.is_file():
                    return 0
                notify_lead('exited', worker)
                return 0

            if kind != 'status' or value == status.get(worker):
                continue

            status[worker] = value
            write_status(root, args.slug, value)
            touch_activity()

            if value == 'working':
                was_working, pending, idle_since = True, None, None
            elif value in NEEDS_PERSON and was_working:
                pending = None
                idle_since = None
                notify_lead(value, worker)
                sent, was_working = sent + 1, False
            elif value in STOPPED and was_working:
                pending = (value, time.monotonic() + args.settle)
            elif value in STOPPED:
                idle_since = idle_since or time.monotonic()
            elif value not in STOPPED:
                idle_since = None

        log('notice limit reached; stopping')
        return 0
    finally:
        stream.close()
        remove_pid_file(pid_path)


if __name__ == '__main__':
    sys.exit(main())
