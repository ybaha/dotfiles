#!/usr/bin/env python3
"""Tell the lead when a worker reports ready (done marker) or needs a person.

Follows hc events for the worker terminal. Authoritative completion is
``$STATE/done/<slug>.json`` (written by ``report-done.sh``): one notice per
distinct marker body. Without a marker, at most one heuristic ``idle, no report``
notice per git/screen fingerprint after a quiet idle period (no background
subagents). Also reports blocked, error, and exit. Writes a PID file under
``$STATE/watch-pid/`` and exits when the worker is gone, when signalled, or after
TTL with no relevant state change.
"""
import argparse
import hashlib
import json
import os
import re
import select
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


def message(kind, state, address, extra=''):
    slug = state['slug']
    head = f'[lead-watch] worker {slug} ({address}) '
    read = f'hc read --lines 80 {address}'
    tail = git_counts(state)
    suffix = f'. {tail}.' if tail else '.'
    if kind == 'blocked':
        return head + f'is blocked and needs a person; read it with: {read}. Ask the user; do not force input.'
    if kind == 'error':
        return head + f'hit an error; read it with: {read}.'
    if kind == 'exited':
        return head + f'has exited; its last screen is gone, check the branch: {tail or "no git info"}.'
    if kind == 'marker':
        note = f' {extra}' if extra else ''
        return head + f'REPORT READY (marker); report: {read}{note}{suffix}'
    if kind == 'heuristic':
        return head + f'idle, no report (heuristic); report: {read}{suffix}'
    return head + f'{kind}; report: {read}{suffix}'


def send_once(lead, text):
    sent = hc('send', lead, text)
    return sent.returncode == 0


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
    with open(state_file) as handle:
        state = json.load(handle)
    return state, (state.get('lead') or {}).get('terminal') or ''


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

    marker_path, pid_path = marker_paths(args.state, args.slug)
    install_pid_file(pid_path, args.slug)

    last_marker_body = None
    heuristic_sent = set()
    pending_heuristic = None
    idle_since = None
    last_change = time.monotonic()

    def touch_activity():
        nonlocal last_change
        last_change = time.monotonic()

    def notify(kind, address, extra='', once=False):
        state, lead = lead_of(args.state)
        if not lead:
            log('no lead terminal recorded; nothing to tell')
            return False
        text = message(kind, state, address, extra)
        if once:
            return send_once(lead, text)
        return deliver(lead, text, args.slug)

    def maybe_marker_notice(address):
        nonlocal last_marker_body, sent
        body, parsed = read_marker(marker_path)
        if not body or body == last_marker_body:
            return False
        note = (parsed or {}).get('note') or ''
        extra = f' note={note}' if note else ''
        if notify('marker', address, extra):
            last_marker_body = body
            sent += 1
            touch_activity()
            return True
        return False

    def maybe_heuristic_notice(address, fp=None, send_attempt=0, from_retry=False):
        nonlocal idle_since, sent, pending_heuristic
        if marker_path.is_file():
            pending_heuristic = None
            return False
        if pending_heuristic is not None and not from_retry:
            return False
        if fp is None:
            if idle_since is None:
                return False
            if time.monotonic() - idle_since < args.quiet:
                return False
            if agents_running(address):
                idle_since = time.monotonic()
                return False
            state, _ = lead_of(args.state)
            fp = idle_fingerprint(state, address)
        if fp in heuristic_sent:
            pending_heuristic = None
            return False
        if notify('heuristic', address, once=True):
            heuristic_sent.add(fp)
            pending_heuristic = None
            sent += 1
            touch_activity()
            return True
        send_attempt += 1
        if send_attempt >= MAX_SEND_ATTEMPTS:
            log(f'giving up heuristic notice for {args.slug} fingerprint {fp}')
            heuristic_sent.add(fp)
            pending_heuristic = None
            return False
        delay = SEND_BACKOFF[min(send_attempt - 1, len(SEND_BACKOFF) - 1)]
        log(f'heuristic send failed (attempt {send_attempt}/{MAX_SEND_ATTEMPTS}); retry in {delay}s')
        pending_heuristic = {
            'address': address,
            'fp': fp,
            'attempt': send_attempt,
            'next_try_at': time.monotonic() + delay,
        }
        return False

    def retry_pending_heuristic():
        if pending_heuristic is None:
            return False
        if time.monotonic() < pending_heuristic['next_try_at']:
            return False
        p = pending_heuristic
        return maybe_heuristic_notice(
            p['address'], p['fp'], p['attempt'], from_retry=True)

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
            if pending_heuristic is not None:
                wait = min(wait, max(0.0, pending_heuristic['next_try_at'] - time.monotonic()))

            event = stream.read(wait if wait > 0 else TIMER_POLL)

            if worker:
                maybe_marker_notice(worker)
                if status.get(worker) in STOPPED:
                    maybe_heuristic_notice(worker)
                retry_pending_heuristic()

            if event is None:
                if pending is not None and time.monotonic() >= pending[1]:
                    if agents_running(worker):
                        log('turn ended with background agents still running; waiting for the next done')
                        pending = None
                        continue
                    pending = None
                    idle_since = time.monotonic()
                    touch_activity()
                    maybe_marker_notice(worker)
                retry_pending_heuristic()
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
                was_working = current == 'working'
                touch_activity()
                if current in NEEDS_PERSON:
                    notify(current, worker)
                    sent += 1
                elif current in STOPPED:
                    idle_since = idle_since or time.monotonic()
                continue

            address = (event.get('params') or {}).get('terminal')
            if address is None or (worker and address != worker):
                continue
            worker = worker or address

            if kind == 'finished':
                notify('exited', worker)
                return 0

            if kind != 'status' or value == status.get(worker):
                continue

            status[worker] = value
            touch_activity()

            if value == 'working':
                was_working, pending, idle_since = True, None, None
            elif value in NEEDS_PERSON and was_working:
                pending = None
                idle_since = None
                notify(value, worker)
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
