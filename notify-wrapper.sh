#!/bin/sh
# Codex `notify` wrapper — paste into ~/.codex/notify-wrapper.sh and make executable.
#
# In ~/.codex/config.toml set:
#   notify = ["~/.codex/notify-wrapper.sh", "turn-ended"]
#
# Alerts only when a turn ends on a question (heuristic: last assistant message ends with "?").
# Edit the SCC path below to match your Codex Computer Use installation.

SCC="$HOME/.codex/computer-use/Codex Computer Use.app/Contents/SharedSupport/SkyComputerUseClient.app/Contents/MacOS/SkyComputerUseClient"

tty=$(ps -o tty= -p "$PPID" 2>/dev/null | tr -d ' ')
tty=${tty##*/}
[ -z "$tty" ] || [ "$tty" = "??" ] && tty="unknown"

python3 "$HOME/agent_watch.py" codex-notify --tty "$tty" "$@" 2>/dev/null || true

# Only exec SCC if it actually exists (skip on machines without Codex Computer Use)
[ -x "$SCC" ] && exec "$SCC" "$@"
