#!/usr/bin/env python3
"""Watch one worker terminal; never types into the lead.

Every observation becomes a typed v1 event (``events.py``) in
``$STATE/inbox/<slug>.jsonl`` with ``source: watcher``: ``idle`` (heuristic),
``stalled`` (hc ``blocked`` or the stall watchdog), ``failed`` (hc ``error``),
``exited`` and ``progress`` (stall nudge sent). The lead chat wakes itself from
the inbox (``extensions/lead-inbox.ts``). ``blocked``/``error``/unexpected
``exited`` also ``remind notify`` the founder once per worker per gap. The stall
watchdog nudges the *worker* terminal once per episode. ``report.sh`` writes the
``done`` marker and worker events; exited with a done marker is silent (status
only). Writes PID under ``$STATE/watch-pid/``.

Every write under the state dir (status, notified, pid, tmp files) first asks
``lib/statepath.py``: in a test run (``PI_LEAD_TEST=1``) a write into the founder's real state dir
is one refused line and exit 3, never a stray file.
"""
import argparse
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'lib'))
import activity  # noqa: E402
import events  # noqa: E402
import statepath  # noqa: E402

SETTLE = 5.0
MAX_NOTICES = 100
STOPPED = ('done', 'idle')
NEEDS_PERSON = ('blocked', 'error')
DEFAULT_QUIET = int(os.environ.get('LEAD_WATCH_QUIET_SEC', 300))
DEFAULT_TTL = int(os.environ.get('LEAD_WATCH_TTL_SEC', 12 * 3600))
TIMER_POLL = 2.0
STALL_MIN = float(os.environ.get('LEAD_STALL_MIN', 25))
STALL_POLL = float(os.environ.get('LEAD_STALL_POLL_SEC', 60))
NOTIFY_GAP = int(os.environ.get('LEAD_NOTIFY_GAP_SEC', 1800))
NOTIFY_CMD = shlex.split(os.environ.get('LEAD_NOTIFY_CMD', 'remind notify'))
FOUNDER_NOTIFY_KINDS = frozenset(('blocked', 'error', 'exited'))
# Typed input into the watcher itself means the sender missed tell.sh; report it, throttled.
STDIN_GAP = 600.0
WATCHER_NAME = 'lw-{}'
STDIN_MSG = 'message for {slug} went to its watcher {name}; resend with tell.sh {slug}'
GUARD_EXIT = 3
# Set by guard_write, so the ``finally`` cleanup does not repeat the refusal it already logged.
guard_refused = False
SLUG_RE = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
NUDGE_TEXT = ('You look stalled (no file or commit change for {n} min). Say what you wait on. '
              'If a command hangs, interrupt it. Never run servers in the foreground. Commit WIP.')
# Watcher observations → v1 kinds (``events.Kind``) and their one-line summaries.
WATCH_KINDS = {
    'blocked': ('stalled', 'blocked on a prompt or dialog'),
    'error': ('failed', 'worker terminal reports an error'),
    'exited': ('exited', 'terminal exited without a report'),
    'stall': ('stalled', None),
    'nudged': ('progress', None),
    'idle': ('idle', None),
    'done': ('done', None),
}
# The worker already told the lead; do not flag its quiet tree as a stall.
WAITING_KINDS = ('need', 'failed', 'done')


def log(text):
    print(f'[{time.strftime("%H:%M:%S")}] {text}', file=sys.stderr, flush=True)


def guard_write(path):
    """Refuse a state write into the founder's real state dir during a test run.

    One line, then exit: the watcher's root is the state file's dir, so a test that forgot to point
    ``WORKTREE_WATCHERS_DIR`` at a temp dir stops before it creates a pid or status file. The flag
    keeps the ``finally`` cleanup from logging the same refusal a second time.
    """
    global guard_refused
    try:
        statepath.guard_write(path)
    except statepath.StateGuardError as err:
        log(str(err))
        guard_refused = True
        raise SystemExit(GUARD_EXIT)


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


def drain_stdin(fd: int) -> bool | None:
    """Read whatever is already typed into our own terminal.

    True when bytes were drained, False when the fd is quiet, None at end of input (stop checking).
    """
    drained = False
    while True:
        try:
            ready, _, _ = select.select([fd], [], [], 0)
        except (OSError, ValueError):
            return drained
        if not ready:
            return drained
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            return drained
        if not chunk:
            # Bytes and end of input in the same call: report the bytes now instead of losing them,
            # so the notice is emitted. A pipe or hung-up tty stays readable at EOF, so the next
            # call returns None and the caller stops checking.
            return True if drained else None
        drained = True


def notice_due(now: float, last: float, gap: float = STDIN_GAP) -> bool:
    """At most one notice per ``gap`` seconds."""
    return now - last >= gap


def check_typed_input(fd: int, root: Path, slug: str, last_notice: float,
                      now: float) -> tuple[int, float]:
    """The main-loop stdin step: report input typed into the watcher itself, throttled.

    Returns the possibly disabled fd (-1 once stdin is done) and the last notice time, so a
    message the sender typed into the watcher tab is never silently dropped.
    """
    if fd < 0:
        return fd, last_notice
    typed = drain_stdin(fd)
    if typed is None:
        return -1, last_notice
    if not typed or not notice_due(now, last_notice):
        return fd, last_notice
    msg = STDIN_MSG.format(slug=slug, name=WATCHER_NAME.format(slug))
    inbox_append(root, slug, 'failed', msg)
    log(f'typed input ignored: {msg}')
    return fd, now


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


def inbox_append(root, slug, kind, msg='', sha=''):
    """Append one typed watcher event (via events.py); ``kind`` may be a watcher name like ``stall``."""
    v1_kind, default = WATCH_KINDS.get(kind, (kind, None))
    # One clean line: control characters (incl. DEL) become spaces before validation.
    summary = ' '.join(re.sub(r'[\x00-\x1f\x7f]', ' ', str(msg or default or kind)).split())
    summary = summary[:events.LIMITS['summary']]
    raw = events.from_state(Path(root), slug, v1_kind, summary or kind,
                            source=events.Source.WATCHER.value, sha=sha or None)
    try:
        events.submit(Path(root), raw)
    except events.EventError as err:
        log(f'rejected {kind} event for {slug}: {err}')
        return False
    except OSError as err:
        log(f'inbox write failed for {slug}: {err}')
        return False
    return True


def read_inbox(root, slug):
    return events.read_inbox(Path(root), slug)


def is_held(root, slug):
    """True when the lead put this worker on hold (hold.sh SLUG on)."""
    path = Path(root) / 'hold' / slug
    return path.is_file() and not path.is_symlink()


def waiting_on_lead(root, slug):
    """True when the worker's latest own report is need/failed/done (it is waiting, not stalled)."""
    for event in reversed(read_inbox(root, slug)):
        if event.get('legacy') or event.get('source') != 'worker' or event.get('kind') == 'progress':
            continue
        return event.get('kind') in WAITING_KINDS
    return False


def reported_final(root, slug):
    """True when the worker itself last reported done or failed (its exit is not news)."""
    for event in reversed(read_inbox(root, slug)):
        if event.get('legacy') or event.get('source') != 'worker' or event.get('kind') == 'progress':
            continue
        return event.get('kind') in ('done', 'failed')
    return False


def last_idle_msg(root, slug):
    for event in reversed(read_inbox(root, slug)):
        if event.get('kind') == 'idle':
            return event.get('summary')
    return None


def skip_duplicate_idle(root, slug, msg):
    prior = last_idle_msg(root, slug)
    return prior is not None and prior == msg


def write_status(root, slug, state):
    directory = Path(root) / 'status'
    guard_write(directory)
    try:
        if directory.is_symlink():
            return
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / f'.{slug}.{os.getpid()}'
        tmp.write_text(json.dumps({'slug': slug, 'state': state or 'unknown', 'ts': int(time.time())}))
        os.replace(tmp, directory / f'{slug}.json')
    except OSError:
        pass


def load_json(path, default):
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def hc_json(*args):
    try:
        out = hc(*args, timeout=30)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class StallTracker:
    # In-memory only: one idle episode gets at most one nudge, but a watcher restart starts fresh.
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
    if is_held(root, slug):
        tracker.episode = tracker.nudged = False
        return False
    info = hc_json('get', address)
    if not info or info.get('state') == 'finished' or not wt:
        return False
    st = (info.get('status') or {}).get('state')
    if st not in ('working', 'idle', 'done'):
        return False
    try:
        _, newest = _dirty_info(wt)
        commit = subprocess.run(['git', '-C', wt, 'log', '-1', '--format=%ct'],
                                capture_output=True, text=True, timeout=30)
        commit_ts = float(commit.stdout.strip() or 0) if commit.returncode == 0 else 0.0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    status_ts = float(info.get('status_ms') or 0) / 1000
    activity = max(commit_ts, newest, status_ts)
    marker = (Path(root) / 'done' / f'{slug}.json').is_file()
    # Idle without any report is a stall too, even with a clean tree: that worker never told the lead,
    # so its group would never complete. A worker waiting on its own need/failed/done report is not.
    candidate = st == 'working' or not marker
    if candidate and st != 'working' and waiting_on_lead(root, slug):
        candidate = False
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


def lead_of(state_file):
    try:
        with open(state_file) as handle:
            state = json.load(handle)
        return state, (state.get('lead') or {}).get('terminal') or ''
    except (OSError, ValueError, json.JSONDecodeError):
        return {}, ''


def worker_worktree(state, startup_worktree):
    """The worker worktree from the freshly read state, else the one read at startup."""
    return state.get('worktreePath') or startup_worktree or ''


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
    guard_write(path)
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
    guard_write(pid_path)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    if pid_path.is_symlink():
        log(f'refuse: symlinked watcher PID file {pid_path}')
        raise SystemExit(2)
    ticks = proc_start_ticks()
    pid_path.write_text(f'{os.getpid()}\n{ticks}\n')


def remove_pid_file(pid_path):
    guard_write(pid_path)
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
    # The state file may become unreadable later; the path read now still tells us where
    # this worker's background subagents write their task output.
    startup_worktree = str(lead_of(args.state)[0].get('worktreePath') or '')
    no_worktree_logged = False

    last_marker_body = None
    heuristic_sent = set()
    idle_since = None
    last_change = time.monotonic()
    tracker = StallTracker()
    next_stall = 0.0

    def touch_activity():
        nonlocal last_change
        last_change = time.monotonic()

    def notify_lead(kind, address):
        """Record a typed inbox event (the lead wakes itself) and remind-notify the founder."""
        state, _ = lead_of(args.state)
        inbox_append(root, args.slug, kind)
        log(f'{args.slug} ({address}): {kind}')
        project = os.path.basename(state.get('repoRoot') or '')
        notify_founder(root, args.slug, kind, project)
        return False

    def helpers_active():
        """True while this worker's Pi background subagents still write output.

        An unknown worktree path cannot be checked, so it counts as not active.
        """
        nonlocal no_worktree_logged
        worktree = worker_worktree(lead_of(args.state)[0], startup_worktree)
        if not worktree:
            if not no_worktree_logged:
                no_worktree_logged = True
                log('no worktreePath; helper check skipped')
            return False
        return activity.helpers_active(worktree)

    def maybe_marker_notice():
        """A new marker is only activity: report.sh already wrote the inbox event."""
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
        # Its background subagents keep working after the turn ends: not idle yet.
        if helpers_active():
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
    stdin_fd = sys.stdin.fileno() if sys.stdin.isatty() else -1
    last_stdin_notice: float = float('-inf')
    try:
        while sent < MAX_NOTICES:
            if time.monotonic() - last_change >= args.ttl:
                log(f'no state change for {int(args.ttl)}s; exiting')
                return 0

            if stdin_fd >= 0:
                stdin_fd, last_stdin_notice = check_typed_input(
                    stdin_fd, root, args.slug, last_stdin_notice, time.monotonic())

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

            if event is None:
                if pending is not None and time.monotonic() >= pending[1]:
                    if helpers_active():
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
                if marker_path.is_file() or reported_final(root, args.slug):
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
        if not guard_refused:
            remove_pid_file(pid_path)


if __name__ == '__main__':
    sys.exit(main())
