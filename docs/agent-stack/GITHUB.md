# GitHub auth (`gh`)

`gh`'s keyring login for `ybaha` is an OAuth token (`repo`, `read:org`), so `gh pr create`, forks and issue comments work on other owners' repos.

A fine-grained PAT (keyring entry `purpose=dell-fine-grained`, injected only by the interactive-zsh `gh()` wrapper in `~/.config/zsh/local.zsh`) cannot write to repositories owned by someone else: it returns 403 `Resource not accessible by personal access token`.

If that 403 appears, `GH_TOKEN` is set somewhere: run `/usr/bin/gh` with `env -u GH_TOKEN`, and never print or log a token.

Re-login without a browser: device flow with `gh`'s client id, piped into `gh auth login --with-token`.
