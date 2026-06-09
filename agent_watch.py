#!/usr/bin/env python3
"""agent_watch.py — invisibly auto-approve routine agent commands, alert on real questions.

One script, several modes. Agent hooks invoke the short-lived modes; you run `watch` as a
background daemon.

  approve       Approval hook for BOTH agents. Reads the tool-call JSON on stdin and emits the
                allow decision in the shape the calling agent expects:
                  - Claude PreToolUse     -> {"hookSpecificOutput":{...,"permissionDecision":"allow"}}
                  - Codex  PermissionRequest -> {"hookSpecificOutput":{...,"decision":{"behavior":"allow"}}}
                Routine commands are approved invisibly (no prompt, no keystroke). Commands that
                match a RISKY denylist are NOT approved — the script emits nothing so the agent
                asks you, and drops a "needs-you" marker so the watcher alerts. Off-switch:
                env AGENT_AUTOAPPROVE=0 disables auto-approve for that session. Extend the
                denylist with AGENT_AUTOAPPROVE_DENY=<regex>.

  notify        Claude Notification hook -> write a per-window "waiting" marker.
  clear         Claude UserPromptSubmit hook -> remove this window's marker (you responded).
  codex-notify  Codex `notify` shim target -> on turn-end, alert only if the last message
                looks like a question (Codex has no dedicated "asking you" event).
  watch         Daemon: markers -> macOS notifications + state.json, mapped to Terminal windows.

Markers: ~/.cache/agent-waiting/<key>.marker, key=value lines, written atomically. The
controlling tty joins an agent event to its Terminal window; an unknown tty falls back to a
session/thread id so markers stay distinct.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

WAIT_DIR = os.path.expanduser("~/.cache/agent-waiting")
APPROVE_LOG = os.path.join(WAIT_DIR, "approvals.log")
STATE_FILE = os.path.join(WAIT_DIR, "state.json")
MARKER_TTL = 3600  # seconds; prune markers older than this

# Commands we never auto-approve — they fall through to the agent's own prompt + an alert.
DEFAULT_DENY = "|".join([
    r"rm\s+-[a-z]*[rf]", r"\bsudo\b", r"\bdoas\b",
    r"git\s+push\b.*(--force|\s-f\b)", r"git\s+reset\s+--hard",
    r"\bmkfs\b", r"\bdd\s+if=", r">\s*/dev/[sd]", r":\(\)\s*\{",
    r"\|\s*(ba)?sh\b", r"curl\b.*\|\s*(ba)?sh", r"wget\b.*\|\s*(ba)?sh",
    r"\bshutdown\b", r"\breboot\b", r"chmod\s+-R\s+0?777", r"\bchown\s+-R\b",
    r">\s*/etc/", r"\bkillall\b", r"\bdiskutil\s+(erase|reformat)",
])


def ensure_dir():
    os.makedirs(WAIT_DIR, exist_ok=True)


def read_stdin_json():
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def normalize_tty(value):
    value = (value or "").strip().rsplit("/", 1)[-1]
    if not value or value == "??":
        return "unknown"
    return value


def controlling_tty():
    """tty of our parent (the agent process) = the Terminal window's tty."""
    try:
        out = subprocess.run(
            ["ps", "-o", "tty=", "-p", str(os.getppid())],
            capture_output=True, text=True, timeout=3,
        ).stdout
        return normalize_tty(out)
    except Exception:
        return "unknown"


def marker_key(agent, tty, fallback_id=""):
    if tty == "unknown" and fallback_id:
        return f"{agent}-unknown-{fallback_id[:8]}"
    return f"{agent}-{tty}"


def marker_path(key):
    return os.path.join(WAIT_DIR, f"{key}.marker")


def write_marker(key, agent, tty, ntype, cwd, message):
    ensure_dir()
    cwd = (cwd or "").replace("\n", " ")
    message = (message or "").replace("\n", " ")
    lines = [f"agent={agent}", f"tty={tty}", f"type={ntype}",
             f"cwd={cwd}", f"time={int(time.time())}", f"message={message}"]
    path = marker_path(key)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)  # atomic on POSIX


def parse_marker(path):
    data = {}
    try:
        with open(path) as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.rstrip("\n").split("=", 1)
                    data[k] = v
    except Exception:
        return None
    return data


def log_decision(decision, event, tool, cwd):
    ensure_dir()
    try:
        with open(APPROVE_LOG, "a") as fh:
            fh.write(f"{int(time.time())}\t{decision}\t{event}\t{tool}\t{cwd}\n")
    except Exception:
        pass


def extract_cmd(tool_input):
    if isinstance(tool_input, dict):
        c = tool_input.get("command")
        if isinstance(c, list):
            return " ".join(str(x) for x in c)
        if c:
            return str(c)
    return json.dumps(tool_input, ensure_ascii=False)


def is_risky(text):
    patterns = DEFAULT_DENY
    extra = os.environ.get("AGENT_AUTOAPPROVE_DENY")
    if extra:
        patterns = patterns + "|" + extra
    try:
        return re.search(patterns, text, re.IGNORECASE) is not None
    except re.error:
        return False


# ---- short-lived hook modes -------------------------------------------------

def mode_approve():
    """Approval hook for Claude (PreToolUse) and Codex (PermissionRequest). Never exits non-zero."""
    try:
        data = read_stdin_json()
        event = data.get("hook_event_name", "")
        tool = data.get("tool_name", "?")
        cwd = data.get("cwd", "?")
        tool_input = data.get("tool_input") or {}
        agent = "codex" if event == "PermissionRequest" else "claude"

        if os.environ.get("AGENT_AUTOAPPROVE") == "0":
            log_decision("off", event, tool, cwd)
            return 0  # defer to normal flow

        if is_risky(f"{tool} {json.dumps(tool_input, ensure_ascii=False)}"):
            # Hold: emit nothing (agent asks you) and drop a needs-you marker for the watcher.
            tty = controlling_tty()
            sid = data.get("session_id", "")
            write_marker(marker_key(agent, tty, sid), agent, tty, "approval-hold",
                         cwd, f"approve? {extract_cmd(tool_input)[:160]}")
            log_decision("hold", event, tool, cwd)
            return 0

        log_decision("allow", event, tool, cwd)
        if event == "PreToolUse":
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": "auto (routine)",
            }}))
        elif event == "PermissionRequest":
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "allow"},
            }}))
        # unknown event -> emit nothing
    except Exception:
        pass
    return 0


def mode_notify():
    """Claude Notification hook -> record that this window is waiting on the user."""
    try:
        data = read_stdin_json()
        tty = controlling_tty()
        sid = data.get("session_id", "")
        ntype = data.get("notification_type") or data.get("hook_event_name", "notification")
        write_marker(marker_key("claude", tty, sid), "claude", tty,
                     ntype, data.get("cwd", ""), data.get("message", ""))
    except Exception:
        pass
    return 0


def mode_clear():
    """Claude UserPromptSubmit hook -> the user responded; drop this window's marker."""
    try:
        data = read_stdin_json()
        tty = controlling_tty()
        sid = data.get("session_id", "")
        path = marker_path(marker_key("claude", tty, sid))
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass
    return 0


def mode_codex_notify(rest, tty_arg):
    """Codex `notify` shim. Alert only when the turn ended on a question (heuristic)."""
    try:
        payload = {}
        for arg in reversed(rest):  # the event JSON is the last arg Codex passes
            try:
                payload = json.loads(arg)
                break
            except Exception:
                continue
        tty = normalize_tty(tty_arg) if tty_arg else controlling_tty()
        last = (payload.get("last-assistant-message") or "").strip().replace("\n", " ")
        if last.endswith("?"):  # looks like Codex is asking you something
            write_marker(marker_key("codex", tty, payload.get("thread-id", "")),
                         "codex", tty, "question", payload.get("cwd", ""), last[-160:])
    except Exception:
        pass
    return 0


# ---- watcher ----------------------------------------------------------------

def applescript_escape(text):
    return text.replace("\\", "\\\\").replace('"', '\\"')


def terminal_window_ttys():
    script = (
        'tell application "Terminal"\n'
        '  set out to ""\n'
        '  repeat with w in windows\n'
        '    set out to out & (id of w as text) & "\t" & (tty of selected tab of w) & linefeed\n'
        '  end repeat\n'
        '  return out\n'
        'end tell'
    )
    mapping = {}
    try:
        out = subprocess.run(["osascript", "-e", script], capture_output=True,
                             text=True, timeout=5).stdout
        for line in out.splitlines():
            if "\t" in line:
                wid, tty = line.split("\t", 1)
                mapping[normalize_tty(tty)] = wid.strip()
    except Exception:
        pass
    return mapping


def post_alert(title, body):
    try:
        script = f'display notification "{applescript_escape(body)}" with title "{applescript_escape(title)}"'
        return subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


def prune_old_markers():
    now = time.time()
    try:
        for name in os.listdir(WAIT_DIR):
            if name.endswith(".marker"):
                p = os.path.join(WAIT_DIR, name)
                if now - os.path.getmtime(p) > MARKER_TTL:
                    os.remove(p)
    except Exception:
        pass


def collect_markers():
    out = []
    try:
        for name in os.listdir(WAIT_DIR):
            if name.endswith(".marker"):
                p = os.path.join(WAIT_DIR, name)
                d = parse_marker(p)
                if d:
                    d["_path"] = p
                    out.append(d)
    except Exception:
        pass
    return out


def mode_watch(interval, once, alert):
    ensure_dir()
    interval = max(interval, 0.2)
    seen = {}
    alert_warned = False
    print(f"agent_watch: watching {WAIT_DIR} (interval={interval}s, alert={alert})")
    try:
        while True:
            prune_old_markers()
            win = terminal_window_ttys()
            state = []
            for m in collect_markers():
                tty = m.get("tty", "unknown")
                wid = win.get(tty, "?")
                agent = m.get("agent", "?")
                ntype = m.get("type", "?")
                cwd = (m.get("cwd", "") or "(unknown dir)").replace("\n", " ")
                msg = (m.get("message", "") or "").replace("\n", " ")
                state.append({"agent": agent, "tty": tty, "window_id": wid,
                              "type": ntype, "cwd": cwd, "message": msg,
                              "since": int(float(m.get("time", 0) or 0))})
                sig = (m.get("time"), m.get("type"), m.get("message"))
                if seen.get(m["_path"]) != sig:
                    seen[m["_path"]] = sig
                    title = f"{agent.capitalize()} needs you"
                    body = f"win {wid} · {cwd} · {msg or ntype}"
                    print(f"  ALERT: {title} — {body}")
                    if alert and not post_alert(title, body) and not alert_warned:
                        alert_warned = True
                        print("  (notification failed — grant Automation/Notifications "
                              "permission to the terminal running this watcher)")
            for path in list(seen):
                if not os.path.exists(path):
                    del seen[path]
            try:
                with open(STATE_FILE, "w") as fh:
                    json.dump({"updated": int(time.time()), "waiting": state}, fh, indent=2)
            except Exception:
                pass
            if once:
                if not state:
                    print("  (no agents currently waiting)")
                return 0
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("approve", help="approval hook (Claude PreToolUse / Codex PermissionRequest)")
    sub.add_parser("notify", help="Claude Notification hook: record a waiting marker")
    sub.add_parser("clear", help="Claude UserPromptSubmit hook: remove this window's marker")
    cn = sub.add_parser("codex-notify", help="Codex notify shim: alert on a question turn-end")
    cn.add_argument("--tty", default="")
    cn.add_argument("rest", nargs="*")
    w = sub.add_parser("watch", help="daemon: alert on waiting agents")
    w.add_argument("--interval", type=float, default=1.0, help="poll seconds (default 1.0, min 0.2)")
    w.add_argument("--once", action="store_true", help="single pass then exit (for testing)")
    w.add_argument("--no-alert", dest="alert", action="store_false", help="don't post macOS notifications")
    args = parser.parse_args(argv)

    if args.mode == "approve":
        return mode_approve()
    if args.mode == "notify":
        return mode_notify()
    if args.mode == "clear":
        return mode_clear()
    if args.mode == "codex-notify":
        return mode_codex_notify(args.rest, args.tty)
    if args.mode == "watch":
        return mode_watch(args.interval, args.once, args.alert)
    return 1


if __name__ == "__main__":
    sys.exit(main())
