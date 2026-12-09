---
name: headless-auth
description: Check or set up CLI logins/credentials (gh, Cloudflare/wrangler, Vercel, AWS, Nextcloud) on this headless box without pasting tokens into chat; use when a CLI says not logged in, 401/403, or before deploys.
---

# headless-auth

1. Run `bash ~/.pi/agent/skills/headless-auth/scripts/auth-status.sh` first.

## Hard rules

- Never ask the user to paste tokens, OAuth callback URLs, or codes into chat.
- If they paste one anyway, do not repeat it; tell them to revoke/rotate it.
- Never echo or `cat` credential files.

## Preferred storage

- API tokens: local keyring (`secret-tool store` in the user's own terminal) or mode-600 files outside any repo.
- Helpers (names only): `~/.pi/agent/state/set-secret.sh`, `~/.pi/agent/state/set-aws-setup.sh`.

## Where credentials live (paths only)

| Service | Location |
|---------|----------|
| gh | `~/.config/gh/hosts.yml` (never read) |
| wrangler | `CLOUDFLARE_API_TOKEN` or `~/.config/.wrangler` |
| vercel | `VERCEL_TOKEN` or `~/.local/share/com.vercel.cli` |
| aws | `~/.aws/config`, `~/.aws/credentials` (profile names only) |
| nextcloud | libsecret `service=nextcloud-agent`, `account=agent`; optional `NC_AGENT_TOKEN` |

Gh 403 / PAT issues: see `docs/agent-stack/GITHUB.md`.

## User login handoff

When login truly needs the user, give one exact command for their terminal (`gh auth login --web`, `wrangler login`, `vercel login`, `aws sso login --profile <name>`; prefer device-code flows), then **stop** until they confirm and you re-run `auth-status.sh`.
