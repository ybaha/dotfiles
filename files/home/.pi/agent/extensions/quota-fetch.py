#!/usr/bin/env python3
"""One-shot quota fetcher used by the quota-cache extension.

Reads a single provider and prints a JSON snapshot on stdout:

    {"fetchedAt": 1234567890000, "live": true, ...fields...}

Never prints tokens or raw response bodies. Exit code 0 on success, non-zero
on transport failure; the cache layer keeps the previous reading in either
case. Designed to run under `python3` (any modern 3.x).
"""

import json
import math
import os
import re
import select
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path.home()
# Codex is HIDDEN (subscription expired). Restore with:
#   touch ~/.pi/agent/extensions/codex-quota.enabled
CODEX_FLAG = HOME / ".pi" / "agent" / "extensions" / "codex-quota.enabled"
NOW_MS = int(time.time() * 1000)


def bail(message: str) -> "None":
    sys.stderr.write(f"{message}\n")
    sys.exit(1)


def bail_if_unknown(provider: str) -> None:
    if provider not in {"claude", "codex", "minimax", "opencode", "deepseek", "cursor"}:
        bail(f"unknown provider: {provider}")
    if provider == "codex" and not CODEX_FLAG.exists():
        bail("codex: disabled (subscription expired; touch ~/.pi/agent/extensions/codex-quota.enabled to restore)")


def fetch_claude() -> dict:
    """OAuth usage endpoint; read-only and never sends a model prompt."""
    path = HOME / ".claude" / ".credentials.json"
    token = None
    try:
        token = json.loads(path.read_text())["claudeAiOauth"]["accessToken"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    if not token and shutil.which("security"):
        try:
            result = subprocess.run(
                ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                check=True, capture_output=True, text=True, timeout=5,
            )
            token = json.loads(result.stdout)["claudeAiOauth"]["accessToken"]
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
            pass
    if not token:
        bail("claude: no credential")
    request = urllib.request.Request(
        "https://api.anthropic.com/api/oauth/usage",
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        bail(f"claude: http {exc.code}")
    except (OSError, ValueError, urllib.error.URLError) as exc:
        bail(f"claude: transport {exc}")
    five_hour = payload.get("five_hour") or {}
    seven_day = payload.get("seven_day") or {}
    def resets_to_epoch(value):
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return int(round(float(value)))
        try:
            from datetime import datetime
            return int(round(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()))
        except (TypeError, ValueError, OSError):
            return None

    return {
        "fetchedAt": NOW_MS,
        "live": True,
        "primaryLeft": 100 - int(round(float(five_hour.get("utilization", 0)))),
        "weeklyLeft": 100 - int(round(float(seven_day.get("utilization", 0)))),
        "primaryResetsAt": resets_to_epoch(five_hour.get("resets_at")),
        "weeklyResetsAt": resets_to_epoch(seven_day.get("resets_at")),
    }


def codex_snapshot(payload: dict, *, pi_oauth: bool) -> dict:
    """Normalize both quota APIs without inventing missing quota values."""
    try:
        limits = payload["rate_limit"] if pi_oauth else payload
        primary = limits["primary_window" if pi_oauth else "primary"]
        secondary = limits["secondary_window" if pi_oauth else "secondary"]
        percent_key = "used_percent" if pi_oauth else "usedPercent"
        reset_key = "reset_at" if pi_oauth else "resetsAt"

        def remaining(window):
            value = window[percent_key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError
            if not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError
            return 100 - int(round(value))

        return {
            "fetchedAt": int(time.time() * 1000),
            "live": True,
            "plan": str(payload.get("plan_type" if pi_oauth else "planType") or "subscription").title(),
            "primaryLeft": remaining(primary),
            "weeklyLeft": remaining(secondary),
            "primaryResetsAt": primary.get(reset_key),
            "weeklyResetsAt": secondary.get(reset_key),
        }
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        bail("codex: invalid rate-limit response")


def fetch_codex() -> dict:
    """Use Pi's login; the independent Codex CLI login is only a fallback."""
    try:
        credentials = json.loads((HOME / ".pi" / "agent" / "auth.json").read_text())
        oauth = credentials.get("openai-codex")
    except FileNotFoundError:
        oauth = None
    except (OSError, ValueError, AttributeError):
        bail("codex: unable to read Pi authentication")
    if oauth and oauth.get("type") == "oauth":
        token, account_id = oauth.get("access"), oauth.get("accountId")
        if not isinstance(token, str) or not token or not isinstance(account_id, str) or not account_id:
            bail("codex: incomplete Pi authentication")
        request = urllib.request.Request(
            "https://chatgpt.com/backend-api/wham/usage",
            headers={
                "Authorization": f"Bearer {token}",
                "ChatGPT-Account-Id": account_id,
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            bail(f"codex: usage http {exc.code}")
        except (OSError, ValueError, urllib.error.URLError):
            bail("codex: usage request failed")
        return codex_snapshot(payload, pi_oauth=True)
    return fetch_codex_cli()


def fetch_codex_cli() -> dict:
    """Local Codex app-server's documented account/rateLimits/read request."""
    if not shutil.which("codex"):
        bail("codex: cli missing")
    process = subprocess.Popen(
        ["codex", "app-server", "--stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
    )
    try:
        def send(payload):
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()

        def receive(request_id, timeout=15):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                readable, _, _ = select.select([process.stdout], [], [], deadline - time.monotonic())
                if not readable:
                    break
                line = process.stdout.readline()
                if not line:
                    break
                message = json.loads(line)
                if message.get("id") == request_id:
                    if "error" in message:
                        raise RuntimeError(message["error"].get("message", "codex error"))
                    return message["result"]
            raise RuntimeError("codex timeout")

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"clientInfo": {"name": "pi-quota-cache", "version": "1.0"}, "capabilities": {}}})
        receive(1)
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}})
        payload = receive(2)["rateLimits"]
    except Exception:
        bail("codex: CLI rate-limit request failed (check codex login status)")
    finally:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    return codex_snapshot(payload, pi_oauth=False)


def fetch_minimax() -> dict:
    """Coding-plan remaining endpoint."""
    auth_path = HOME / ".pi" / "agent" / "auth.json"
    try:
        key = json.loads(auth_path.read_text())["minimax"]["key"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        bail(f"minimax: auth missing ({exc})")
    request = urllib.request.Request(
        "https://api.minimax.io/v1/api/openplatform/coding_plan/remains",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except (OSError, ValueError, urllib.error.URLError) as exc:
        bail(f"minimax: transport {exc}")
    if payload.get("base_resp", {}).get("status_code") not in (None, 0):
        bail(f"minimax: {payload['base_resp'].get('status_msg')}")
    general = next(item for item in payload["model_remains"] if item.get("model_name") == "general")
    return {
        "fetchedAt": NOW_MS,
        "live": True,
        "currentLeft": int(round(float(general["current_interval_remaining_percent"]))),
        "weeklyLeft": int(round(float(general["current_weekly_remaining_percent"]))),
        "currentResetsAt": general.get("end_time"),
        "weeklyResetsAt": general.get("weekly_end_time"),
    }


def iso_to_ms(value) -> "int | None":
    """`2026-12-11T23:13:03.919Z` -> epoch milliseconds (what quota-status.sh expects)."""
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except (TypeError, ValueError):
        return None


def fetch_opencode() -> dict:
    """OpenCode Go plan usage (rolling 5h / weekly / monthly). Read-only; never sends a model prompt."""
    auth_path = HOME / ".pi" / "agent" / "auth.json"
    try:
        key = json.loads(auth_path.read_text())["opencode-go"]["key"]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        bail(f"opencode: auth missing ({exc})")
    request = urllib.request.Request(
        "https://opencode.ai/zen/go/v1/usage",
        # The endpoint's CDN rejects Python's default User-Agent with 403.
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": "pi-quota/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
        usage = payload["usage"]
        windows = {name: usage[name] for name in ("rolling", "weekly", "monthly")}
    except (OSError, KeyError, TypeError, ValueError, urllib.error.URLError) as exc:
        bail(f"opencode: transport {exc}")

    def left(window: dict) -> int:
        return max(0, min(100, 100 - int(round(float(window.get("percent", 0))))))

    snap = {"fetchedAt": NOW_MS, "live": True}
    for name, window in windows.items():
        snap[f"{name}Left"] = left(window)
        snap[f"{name}ResetsAt"] = iso_to_ms(window.get("resetsAt"))
        snap[f"{name}Status"] = window.get("status", "ok")
    return snap


def fetch_cursor() -> dict:
    """Just the service state — `running`/`stopped` for the IDE proxy (launchd or systemd --user)."""
    if not shutil.which("launchctl"):
        if not shutil.which("systemctl"):
            return {"fetchedAt": NOW_MS, "live": False, "state": "unknown", "detail": "no launchctl or systemctl"}
        try:
            result = subprocess.run(
                ["systemctl", "--user", "is-active", "cursor2api-ide.service"],
                capture_output=True, text=True, timeout=3,
            )
            running = result.stdout.strip() == "active"
            return {"fetchedAt": NOW_MS, "live": True, "state": "running" if running else "stopped"}
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"fetchedAt": NOW_MS, "live": False, "state": "unknown", "detail": str(exc)}
    try:
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/com.baha.cursor2api-ide"],
            capture_output=True, text=True, timeout=3,
        )
        running = result.returncode == 0 and bool(re.search(r"^\s*state = running\s*$", result.stdout, re.M))
        return {"fetchedAt": NOW_MS, "live": True, "state": "running" if running else "stopped"}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"fetchedAt": NOW_MS, "live": False, "state": "unknown", "detail": str(exc)}


DS_KEY = HOME / ".config" / "pi" / "deepseek.key"
DS_STATE = HOME / ".pi" / "agent" / "state" / "deepseek-spend.json"


def fetch_deepseek() -> dict:
    """Direct DeepSeek API balance. Spend since the recorded baseline, in USD.

    The key lives in ~/.config/pi/deepseek.key (0600) and is never printed.
    The baseline is written on the first successful fetch and kept afterwards,
    so the footer can show what the direct account has spent since then.
    """
    try:
        key = DS_KEY.read_text().strip()
    except OSError:
        bail("deepseek: no key file")
    if not key:
        bail("deepseek: empty key file")
    request = urllib.request.Request(
        "https://api.deepseek.com/user/balance",
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        bail(f"deepseek: http {exc.code}")
    except (OSError, ValueError, urllib.error.URLError) as exc:
        bail(f"deepseek: transport {exc}")
    balance = None
    currency = "USD"
    for info in payload.get("balance_infos") or []:
        if str(info.get("currency", "USD")).upper() == "USD":
            balance = float(info.get("total_balance", 0))
            break
    if balance is None:
        bail("deepseek: no USD balance in response")
    # Spend accumulates on every drop of the balance. A rise is a top-up, so the
    # reference level moves up instead of counting as negative spend.
    baseline, spent = balance, 0.0
    try:
        state = json.loads(DS_STATE.read_text())
        baseline = float(state.get("baseline", balance))
        spent = float(state.get("spent", 0.0))
    except (OSError, ValueError, TypeError):
        pass
    if balance < baseline:
        spent += baseline - balance
        baseline = balance
    elif balance > baseline:
        baseline = balance
    try:
        DS_STATE.parent.mkdir(parents=True, exist_ok=True)
        DS_STATE.write_text(json.dumps({"baseline": baseline, "spent": spent, "baselineAt": NOW_MS}, indent=2) + "\n")
    except OSError:
        pass
    return {
        "fetchedAt": NOW_MS,
        "live": True,
        "balance": balance,
        "baseline": baseline,
        "spent": round(spent, 6),
        "currency": currency,
    }


HANDLERS = {
    "claude": fetch_claude,
    "codex": fetch_codex,
    "minimax": fetch_minimax,
    "opencode": fetch_opencode,
    "deepseek": fetch_deepseek,
    "cursor": fetch_cursor,
}


def main() -> None:
    if len(sys.argv) != 2:
        bail("usage: quota-fetch.py <claude|codex|minimax|opencode|deepseek|cursor>")
    bail_if_unknown(sys.argv[1])
    snap = HANDLERS[sys.argv[1]]()
    json.dump(snap, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
