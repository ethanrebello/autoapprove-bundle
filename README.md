# agent_watch — autoapproval for Claude Code & Codex

Invisibly auto-approves routine agent commands, holds risky ones for your review, and (via the `watch` daemon) fires a macOS notification when an agent is waiting on you.

## Files

| File | Purpose |
|---|---|
| `agent_watch.py` | The single script; run as hook or daemon |
| `claude_hooks.json` | Hook config snippet to paste into `~/.claude/settings.json` |
| `codex_hooks.json` | Hook config snippet to merge into `~/.codex/hooks.json` |
| `notify-wrapper.sh` | Codex `notify` shim; wires up question-detection alerts |

## Quick setup

### 1. Place the script

```sh
cp agent_watch.py ~/agent_watch.py
```

### 2. Claude Code

Merge the `hooks` block from `claude_hooks.json` into `~/.claude/settings.json`.  
The two hooks needed are:

- **Notification** (matcher: `permission_prompt|idle_prompt|elicitation_dialog`) → `notify`  
  Writes a marker when Claude is waiting on you.
- **UserPromptSubmit** → `clear`  
  Removes the marker when you respond.

> Note: Claude Code in `bypassPermissions` mode auto-runs everything already.  
> These hooks handle the *notification* side only (so the watcher can alert you).  
> If you're NOT using `bypassPermissions`, add a `PreToolUse` hook too:  
> `"command": "python3 ~/agent_watch.py approve"`

### 3. Codex (optional)

Set `approval_policy = "on-request"` in `~/.codex/config.toml`.

Merge the hook from `codex_hooks.json` into `~/.codex/hooks.json`.

For question-detection alerts, install the notify wrapper:

```sh
cp notify-wrapper.sh ~/.codex/notify-wrapper.sh
chmod +x ~/.codex/notify-wrapper.sh
```

Then in `~/.codex/config.toml`:
```toml
notify = ["~/.codex/notify-wrapper.sh", "turn-ended"]
```

> Editing `hooks.json` changes its trust hash — Codex will ask you to re-trust the hook on next launch.

### 4. Watcher daemon (optional)

The watcher polls markers and fires macOS notifications:

```sh
python3 ~/agent_watch.py watch
```

Run it in a spare terminal or add it to your login items.

## Environment variables

| Variable | Effect |
|---|---|
| `AGENT_AUTOAPPROVE=0` | Disable auto-approve for this shell session |
| `AGENT_AUTOAPPROVE_DENY=<regex>` | Extra patterns to hold (appended to built-in denylist) |

## Built-in denylist (never auto-approved)

`rm -rf`, `sudo`/`doas`, `git push --force`, `git reset --hard`, `mkfs`, `dd if=`,
pipe-to-shell (`curl … | sh`, etc.), `shutdown`, `reboot`, `chmod -R 777`, `chown -R`,
writes to `/etc/`, `killall`, `diskutil erase/reformat`.

## Logs

Approval decisions are written to `~/.cache/agent-waiting/approvals.log`.
