# Machine hygiene

`files/home/.local/bin/machine-hygiene` lists **your** leftover dev servers and stray browsers. Read-only by default. **STALE** = older than `--older-than` (default `12h`) or missing/deleted CWD; prints memory/swap from `/proc/meminfo`.

`machine-hygiene` · `machine-hygiene --older-than 30m` · `machine-hygiene --kill PID …` (SIGTERM, 3s, SIGKILL). Skips the `pi`/`hc`/`herdr*`/`claude` processes themselves (matched by name, not substring). Kill refuses foreign owners, non-candidates, protected processes, self/ancestors, and processes younger than the threshold unless `--older-than 0`. Deleted CWD alone does not authorize kill.

**Not installed automatically** — link the script, then optionally:

**systemd user (journal):** `~/.config/systemd/user/machine-hygiene.service`
```ini
[Unit]
Description=List stale dev servers and browsers
[Service]
Type=oneshot
ExecStart=%h/.local/bin/machine-hygiene
```
`~/.config/systemd/user/machine-hygiene.timer`
```ini
[Unit]
Description=Daily machine-hygiene
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
```
`systemctl --user enable --now machine-hygiene.timer`

**Swap clear:** check memory line first (`swapoff` needs RAM free ≥ swap used). `/usr/local/sbin/swap-clear` as root (`#!/bin/sh` + `swapoff -a && swapon -a`, mode 755). `sudo visudo -f /etc/sudoers.d/swap-clear`:
```
baha ALL=(root) NOPASSWD: /usr/local/sbin/swap-clear
```
Then: `sudo /usr/local/sbin/swap-clear`
