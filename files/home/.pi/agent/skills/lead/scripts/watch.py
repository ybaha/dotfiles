#!/usr/bin/env python3
"""Tell a lead terminal, once per turn, that its worker stopped working.

Runs as a small hc terminal started by watch.sh (spawn.sh does this). It follows
the worker's hc events (no polling, no sleeping) and, when a turn ends in done
(unless its footer still shows running background agents: it resumes), blocked or
error, or the worker exits, sends ONE short line to the lead with `hc send`. It never forces input into a blocked lead, never repeats a notice, and
exits when the worker's terminal is gone. The line holds only the slug, addresses
and git counts, never the worker's own text.
"""
import argparse
import json
import os
import re
import select
import subprocess
import sys
import time

SETTLE = 5.0          # seconds a done/idle stays unchanged before it counts as the end of a turn
UNBLOCK_WAIT = 6 * 3600
MAX_NOTICES = 100
STOPPED = ('done', 'idle')
NEEDS_PERSON = ('blocked', 'error')


def log(text):
    print(f'[{time.strftime("%H:%M:%S")}] {text}', file=sys.stderr, flush=True)


def hc(*args, timeout=130):
    return subprocess.run(['hc', *args], capture_output=True, text=True, timeout=timeout)


class Stream:
    """`hc events` lines, readable with a deadline. Reads the pipe itself: lines already buffered must
    count as ready, which select() on a buffered text file would hide."""

    def __init__(self, *args):
        self.proc = subprocess.Popen(['hc', 'events', *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.fd, self.buffer, self.ended = self.proc.stdout.fileno(), b'', False

    def read(self, timeout):
        """One decoded line, None on timeout, False when the stream ended."""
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
    """('status', state|None) / ('snapshot', {address: state}) / ('finished', None) / (None, None)."""
    if 'terminals' in event:
        return 'snapshot', {t['address']: (t.get('status') or {}).get('state') if t.get('state') == 'live' else 'finished'
                            for t in event['terminals']}
    params = event.get('params') or {}
    if params.get('type') == 'status':
        return 'status', ((params.get('data') or {}).get('status') or {}).get('state')
    if params.get('type') == 'finished':
        return 'finished', None
    return None, None


def agents_running(address):
    """True while the worker's footer still shows `N running agent(s)` (Pi background subagents).
    hc reports `done` when the turn ends, but the worker resumes once those finish. Only a yes/no
    leaves here: screen text is never forwarded."""
    screen = hc('read', '--lines', '10', address, timeout=30)
    tail = [line for line in screen.stdout.splitlines() if line.strip()][-6:]
    return screen.returncode == 0 and any(re.fullmatch(r'\s*[1-9]\d* running agents?\s*', line) for line in tail)


def git_counts(state):
    wt, base = state.get('worktreePath'), state.get('base') or 'master'
    slug = state['slug']
    parts = []
    try:
        ahead = subprocess.run(['git', '-C', wt, 'rev-list', '--count', f'{base}..worktree/{slug}'], capture_output=True, text=True, timeout=15)
        dirty = subprocess.run(['git', '-C', wt, 'status', '--porcelain'], capture_output=True, text=True, timeout=15)
        if ahead.returncode == 0:
            parts.append(f'worktree/{slug} is {ahead.stdout.strip()} commit(s) ahead of {base}')
        if dirty.returncode == 0:
            lines = [line for line in dirty.stdout.splitlines() if not line[3:].startswith('.herdr-')]
            parts.append(f'{len(lines)} uncommitted file(s)')
    except (OSError, subprocess.SubprocessError):
        pass
    return '; '.join(parts)


def message(kind, state, address):
    slug = state['slug']
    head = f'[lead-watch] worker {slug} ({address}) '
    read = f'hc read --lines 80 {address}'
    if kind == 'blocked':
        return head + f'is blocked and needs a person; read it with: {read}. Ask the user; do not force input.'
    if kind == 'error':
        return head + f'hit an error; read it with: {read}.'
    if kind == 'exited':
        return head + f'has exited; its last screen is gone, check the branch: {git_counts(state) or "no git info"}.'
    tail = git_counts(state)
    what = 'is done' if kind == 'done' else 'stopped (idle)'
    return head + f'{what}; report: {read}' + (f'. {tail}.' if tail else '.')


def deliver(lead, text, slug):
    """One hc send; if the lead is blocked, wait for it to move on and try once more. Never --force."""
    for attempt in (1, 2):
        sent = hc('send', lead, text)
        if sent.returncode == 0:
            log(f'told {lead}: {text}')
            return True
        error = (sent.stderr or sent.stdout).strip()[:200]
        if attempt == 1 and sent.returncode == 9:  # hc: blocked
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
        log(f'could not tell {lead} about {slug}: {error}')
        return False
    log(f'could not tell {lead} about {slug}: still blocked')
    return False


def lead_of(state_file):
    with open(state_file) as handle:
        state = json.load(handle)
    return state, (state.get('lead') or {}).get('terminal') or ''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slug', required=True)
    parser.add_argument('--state', required=True, help='worker state file written by spawn.sh')
    parser.add_argument('--settle', type=float, default=SETTLE)
    args = parser.parse_args()

    def notify(kind, address):
        state, lead = lead_of(args.state)
        if not lead:
            log('no lead terminal recorded; nothing to tell')
            return
        deliver(lead, message(kind, state, address), args.slug)

    stream = Stream('--label', f'dotfiles.worker={args.slug}')
    status, worker, was_working, sent, pending = {}, None, False, 0, None
    try:
        while sent < MAX_NOTICES:
            wait = None if pending is None else max(0.0, pending[1] - time.monotonic())
            event = stream.read(wait)
            if event is None:  # a done/idle stood still for the settle time: the turn ended
                if agents_running(worker):  # not the worker's end: it resumes, and its next done is announced
                    log('turn ended with background agents still running; waiting for the next done')
                    pending = None
                    continue
                notify(pending[0], worker)
                sent, pending, was_working = sent + 1, None, False
                continue
            if event is False:
                if pending:  # the core went away right after a turn ended: still say so
                    notify(pending[0], worker)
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
                if current in NEEDS_PERSON:
                    notify(current, worker)
                    sent += 1
                continue
            address = (event.get('params') or {}).get('terminal')
            if address is None or (worker and address != worker):
                continue
            worker = worker or address
            if kind == 'finished':
                if pending:
                    notify(pending[0], worker)
                    sent += 1
                notify('exited', worker)
                return 0
            if kind != 'status' or value == status.get(worker):
                continue
            status[worker] = value
            if value == 'working':
                was_working, pending = True, None
            elif value in NEEDS_PERSON and was_working:
                pending = None
                notify(value, worker)
                sent, was_working = sent + 1, False
            elif value in STOPPED and was_working:
                pending = (value, time.monotonic() + args.settle)
        log('notice limit reached; stopping')
        return 0
    finally:
        stream.close()


if __name__ == '__main__':
    sys.exit(main())
