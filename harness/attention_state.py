#!/usr/bin/env python3
"""attention_state — per-session attention state for interactive Claude Code sessions
(wq#5169, follow-on to wq#5012's phone push; state machine after muxflow, wq#4972).

wq#5012's `agent-attention-notify` pushes an event ("blocked", "waiting") and keeps
nothing. A tile badge needs the current state, so this module keeps one small record per
session, fed by the Claude Code hooks, and answers `list` with the state as of now:

  working   a turn is running (prompt submitted, tools running)
  blocked   a permission prompt or elicitation is waiting on Frank
  idle      the turn ended, or the session has only just started
  unknown   it said `working` and then nothing for DECAY_S (15 min): the hooks stopped
            reporting, so the badge must stop claiming it works
  gone      the claude process that owned the record is no longer running

`unknown` and `gone` are computed at read time, never stored: a session whose hooks died
cannot write its own decay.

  attention_state.py ingest                 hook entrypoint, hook JSON on stdin, always exit 0
  attention_state.py list [--json] [--all]  current states; --all keeps `gone` rows
  attention_state.py install-hooks --settings PATH [--remove] [--dry-run]

What is stored (0600, under ~/.local/state/agent-attention/sessions/): host, a session
label, the session id, cwd, the claude pid, the tmux socket and pane if there is one, event
names and times, and for an open permission request the tool NAME plus a hash of its
input. Never tool input, prompt text, notification text or the transcript.

Skipped: fworkers and other non-interactive sessions (`claude -p`, no terminal on the
claude process), same test as wq#5012; foreman already tracks those. Kill switch shared
with wq#5012: touch ~/.config/agent-attention/DISABLED.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import socket
import sys
import time

HOME = os.path.expanduser("~")
CONF_DIR = os.environ.get("AGENT_ATTENTION_CONF", os.path.join(HOME, ".config", "agent-attention"))
STATE_DIR = os.environ.get("AGENT_ATTENTION_STATE",
                           os.path.join(HOME, ".local", "state", "agent-attention"))

WORKING, BLOCKED, IDLE, UNKNOWN, GONE = "working", "blocked", "idle", "unknown", "gone"
DECAY_S = 900            # muxflow: Working with no new event for 15 minutes decays to Unknown
GONE_KEEP_S = 3600       # a dead session's record is pruned an hour after its last event
RECORD_KEEP_S = 7 * 86400

# Hook events that mean "the model is doing something" and nothing more specific.
ACTIVITY = {"PreToolUse", "SubagentStart", "SubagentStop", "PreCompact", "PostCompact"}
TURN_START = {"UserPromptSubmit", "UserPromptExpansion"}
TURN_END = {"Stop", "StopFailure", "Interrupt"}
TOOL_DONE = {"PostToolUse", "PostToolUseFailure", "PermissionDenied"}
BLOCKING_NOTICE = {"permission_prompt": "permission", "elicitation_dialog": "elicitation",
                   "elicitation_url_dialog": "elicitation", "agent_needs_input": "input"}
UNBLOCKING_NOTICE = {"elicitation_complete": "elicitation", "elicitation_response": "elicitation"}
# Every event install-hooks registers. PostToolBatch is what closes a denied prompt: a
# denied dialog fires no PostToolUse and no PermissionDenied (that one is auto mode only).
HOOK_EVENTS = ("SessionStart", "SessionEnd", "UserPromptSubmit", "PreToolUse",
               "PermissionRequest", "PermissionDenied", "PostToolUse", "PostToolUseFailure",
               "PostToolBatch", "Notification", "Elicitation", "ElicitationResult",
               "SubagentStart", "SubagentStop", "Stop", "StopFailure", "Interrupt")
HOOK_COMMAND = "python3 " + os.path.abspath(__file__) + " ingest"
NOTICE_KEY = "notice"    # key of a block known only from a Notification (no tool call to match)


# --------------------------------------------------------------------------
# the state machine: pure, no clock, no filesystem
# --------------------------------------------------------------------------

def call_key(event):
    """Identity of one tool call as both PermissionRequest and PostToolUse see it.
    PermissionRequest carries no tool_use_id, so the pair is matched on the tool name and
    a hash of the input. Only the hash is kept."""
    blob = json.dumps(event.get("tool_input"), sort_keys=True, default=str)
    return "%s:%s" % (event.get("tool_name") or "?",
                      hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()[:16])


def _block(rec, key, kind, tool, now):
    if not any(b["key"] == key for b in rec["blocks"]):
        rec["blocks"].append({"key": key, "kind": kind, "tool": tool, "since": now})


def _unblock(rec, keep):
    rec["blocks"] = [b for b in rec["blocks"] if keep(b)]


def _set(rec, state, now):
    if rec["state"] != state:
        rec["state"], rec["since"] = state, now


def apply(rec, event, now):
    """Fold one hook event into `rec` (mutated and returned). Returns None for SessionEnd:
    the record is to be deleted. An event this machine does not track leaves the record
    untouched, including its last_event time, so it cannot hold off the decay."""
    name = str(event.get("hook_event_name") or "")
    ntype = str(event.get("notification_type") or "")
    touched = True
    if name == "SessionEnd":
        return None
    if name == "SessionStart":
        rec["blocks"] = []
        _set(rec, IDLE, now)
    elif name in TURN_START:
        rec["blocks"] = []
        rec["error"] = False
        _set(rec, WORKING, now)
    elif name in ACTIVITY:
        # PreToolUse comes BEFORE its own permission prompt and alongside a sibling's, so
        # it is never evidence that an open prompt was answered.
        _set(rec, WORKING, now)
    elif name == "PermissionRequest":
        _block(rec, call_key(event), "permission", str(event.get("tool_name") or "?"), now)
        _set(rec, WORKING, now)
    elif name in TOOL_DONE:
        key = call_key(event)
        _unblock(rec, lambda b: b["key"] != key)
        if not any(b["kind"] == "permission" and b["key"] != NOTICE_KEY for b in rec["blocks"]):
            # the prompt a bare notification announced was for a call that has now ended
            _unblock(rec, lambda b: not (b["kind"] == "permission" and b["key"] == NOTICE_KEY))
        _set(rec, WORKING, now)
    elif name == "PostToolBatch":
        _unblock(rec, lambda b: b["kind"] != "permission")
        _set(rec, WORKING, now)
    elif name == "Elicitation":
        _block(rec, "elicitation", "elicitation", None, now)
    elif name == "ElicitationResult":
        _unblock(rec, lambda b: b["kind"] != "elicitation")
    elif name in TURN_END:
        rec["blocks"] = []
        rec["error"] = name == "StopFailure"
        if name == "Stop":
            rec["turns"] = int(rec.get("turns", 0)) + 1
        _set(rec, IDLE, now)
    elif name == "Notification" and ntype in BLOCKING_NOTICE:
        kind = BLOCKING_NOTICE[ntype]
        if not any(b["kind"] == kind for b in rec["blocks"]):
            _block(rec, NOTICE_KEY if kind == "permission" else kind, kind, None, now)
    elif name == "Notification" and ntype in UNBLOCKING_NOTICE:
        _unblock(rec, lambda b: b["kind"] != UNBLOCKING_NOTICE[ntype])
    elif name == "Notification" and ntype == "idle_prompt":
        # a real permission request stays blocked even if an idle notice follows (muxflow)
        if not rec["blocks"]:
            _set(rec, IDLE, now)
    else:
        touched = False
    if touched:
        rec["last_event"], rec["last_event_name"] = now, name + (":" + ntype if ntype else "")
    return rec


def effective(rec, now, alive=True):
    """The state to show at `now`. Decay and liveness are read-side facts."""
    if not alive:
        return GONE
    if rec.get("blocks"):
        return BLOCKED
    if rec.get("state") == WORKING and now - float(rec.get("last_event") or 0) > DECAY_S:
        return UNKNOWN
    return rec.get("state") or UNKNOWN


def new_record(event, now, proc=None, env=None):
    env = os.environ if env is None else env
    cwd = str(event.get("cwd") or "")
    tmux = None
    if env.get("TMUX"):
        tmux = {"socket": env["TMUX"].split(",")[0], "pane": env.get("TMUX_PANE") or None}
    pid, start = proc or (None, None)
    return {"session": str(event.get("session_id") or ""),
            "host": socket.gethostname().split(".")[0],
            "label": env.get("WQ_AGENT") or os.path.basename(cwd.rstrip("/")) or "?",
            "cwd": cwd, "pid": pid, "pid_start": start, "tmux": tmux,
            "state": IDLE, "since": now, "blocks": [], "turns": 0, "error": False,
            "created": now, "last_event": now, "last_event_name": ""}


# --------------------------------------------------------------------------
# process facts
# --------------------------------------------------------------------------

def _proc(pid):
    """(argv, ppid, starttime) from /proc, or None when the process is not there."""
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        with open("/proc/%d/stat" % pid) as fh:
            fields = fh.read().rsplit(")", 1)[1].split()
        return argv, int(fields[1]), int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def claude_ancestor():
    """(pid, starttime, argv) of the nearest ancestor that is the claude CLI, else None.
    Hook commands may run under a shell, so the direct parent is not reliably claude."""
    pid = os.getppid()
    for _ in range(8):
        if pid <= 1:
            break
        info = _proc(pid)
        if info is None:
            break
        argv, ppid, start = info
        if any(os.path.basename(a) in ("claude", "claude.exe") or a.endswith("/claude-code/cli.js")
               for a in argv[:2]):
            return pid, start, argv
        pid = ppid
    return None


def interactive_claude():
    """(pid, starttime) of the interactive claude behind this hook, else None: not
    `-p/--print`, and its stdin is a terminal. AGENT_ATTENTION_ASSUME_TTY=1/0 overrides,
    as in wq#5012 (tests, and a host whose /proc is not readable)."""
    forced = os.environ.get("AGENT_ATTENTION_ASSUME_TTY")
    found = claude_ancestor()
    if forced == "0":
        return None
    if forced == "1":
        return (found[0], found[1]) if found else (None, None)
    if found is None or any(a in ("-p", "--print") for a in found[2]):
        return None
    try:
        target = os.readlink("/proc/%d/fd/0" % found[0])
    except OSError:
        return None
    if target.startswith("/dev/pts/") or target.startswith("/dev/tty"):
        return found[0], found[1]
    return None


def alive(rec):
    """False only when the recorded claude process is provably gone or its pid was reused.
    A record with no pid (forced-interactive test runs) is taken as alive."""
    if not rec.get("pid"):
        return True
    info = _proc(int(rec["pid"]))
    return info is not None and (rec.get("pid_start") is None or info[2] == rec["pid_start"])


# --------------------------------------------------------------------------
# store
# --------------------------------------------------------------------------

def sessions_dir():
    return os.path.join(STATE_DIR, "sessions")


def _path(session):
    safe = "".join(c for c in session if c.isalnum() or c in "-_")[:80] or "nosession"
    return os.path.join(sessions_dir(), safe + ".json")


def _load(path):
    try:
        with open(path) as fh:
            rec = json.load(fh)
        return rec if isinstance(rec, dict) and isinstance(rec.get("blocks"), list) else None
    except (OSError, ValueError):
        return None


def record_event(event, now=None, proc=None):
    """Read-modify-write one session record under its lock. Returns the new record, or
    None when the session ended."""
    now = time.time() if now is None else now
    os.makedirs(sessions_dir(), mode=0o700, exist_ok=True)
    path = _path(str(event.get("session_id") or ""))
    with open(path + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        rec = _load(path)
        if rec is None or str(event.get("hook_event_name")) == "SessionStart":
            fresh = new_record(event, now, proc)
            if rec is not None:
                fresh.update(created=rec.get("created", now), turns=rec.get("turns", 0))
            rec = fresh
        elif proc and proc[0]:
            rec["pid"], rec["pid_start"] = proc       # a resumed session has a new process
        rec = apply(rec, event, now)
        if rec is None:
            for p in (path, path + ".lock"):
                try:
                    os.unlink(p)
                except OSError:
                    pass
            return None
        tmp = "%s.%d.tmp" % (path, os.getpid())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(rec, fh, sort_keys=True)
        os.replace(tmp, path)
    return rec


def snapshot(now=None, keep_gone=False, prune=True, alive_fn=alive):
    """Every session with its effective state. Prunes records that are dead and stale."""
    now = time.time() if now is None else now
    rows = []
    try:
        names = sorted(n for n in os.listdir(sessions_dir()) if n.endswith(".json"))
    except OSError:
        names = []
    for name in names:
        path = os.path.join(sessions_dir(), name)
        rec = _load(path)
        if rec is None:
            continue
        state = effective(rec, now, alive_fn(rec))
        age = now - float(rec.get("last_event") or 0)
        if prune and ((state == GONE and age > GONE_KEEP_S) or age > RECORD_KEEP_S):
            for p in (path, path + ".lock"):
                try:
                    os.unlink(p)
                except OSError:
                    pass
            continue
        if state == GONE and not keep_gone:
            continue
        rows.append({"session": rec.get("session"), "host": rec.get("host"),
                     "label": rec.get("label"), "cwd": rec.get("cwd"), "state": state,
                     "raw_state": rec.get("state"), "since": rec.get("since"),
                     "last_event_at": rec.get("last_event"),
                     "last_event": rec.get("last_event_name"), "age_s": int(age),
                     "blocks": [{"kind": b.get("kind"), "tool": b.get("tool"),
                                 "since": b.get("since")} for b in rec["blocks"]],
                     "turns": rec.get("turns", 0), "error": bool(rec.get("error")),
                     "pid": rec.get("pid"), "tmux": rec.get("tmux")})
    order = {BLOCKED: 0, WORKING: 1, UNKNOWN: 2, IDLE: 3, GONE: 4}
    rows.sort(key=lambda r: (order.get(r["state"], 9), -(r["last_event_at"] or 0)))
    counts = {s: sum(1 for r in rows if r["state"] == s) for s in order}
    return {"generated_at": now, "host": socket.gethostname().split(".")[0],
            "decay_s": DECAY_S, "counts": counts, "sessions": rows}


# --------------------------------------------------------------------------
# hook registration (never run by ingest; an operator step)
# --------------------------------------------------------------------------

def plan_hooks(settings, remove=False, command=HOOK_COMMAND, events=HOOK_EVENTS,
               handler=None):
    """Return (new_settings, changed). Touches only the handlers that run this command's
    script: every other key, hook and matcher is left as it was. `handler` overrides the
    default async handler (attention_reply registers a blocking one)."""
    script = os.path.basename(command.split()[1]) if len(command.split()) > 1 else command
    out = json.loads(json.dumps(settings))
    hooks = out.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("existing 'hooks' is not an object")
    for event in list(hooks):
        groups = []
        for group in hooks[event] if isinstance(hooks[event], list) else []:
            if isinstance(group, dict) and isinstance(group.get("hooks"), list):
                kept = [h for h in group["hooks"]
                        if not (isinstance(h, dict) and script in str(h.get("command", "")))]
                if not kept:
                    continue
                group = dict(group, hooks=kept)
            groups.append(group)
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if not remove:
        handler = handler or {"type": "command", "command": command, "async": True, "timeout": 10}
        for event in events:
            hooks.setdefault(event, []).append({"hooks": [dict(handler)]})
    if not hooks:
        del out["hooks"]
    return out, out != settings


def install_hooks(path, remove=False, dry_run=False, **plan):
    with open(path) as fh:
        settings = json.load(fh)
    new, changed = plan_hooks(settings, remove=remove, **plan)
    if not changed:
        return "unchanged", None
    if dry_run:
        return "would-change", None
    backup = "%s.bak.%s" % (path, time.strftime("%Y%m%d_%H%M%S"))
    shutil.copy2(path, backup)
    tmp = path + ".attention.tmp"
    with open(tmp, "w") as fh:
        json.dump(new, fh, indent=2)
        fh.write("\n")
    shutil.copymode(path, tmp)
    os.replace(tmp, path)
    return "changed", backup


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _log(row):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(os.path.join(STATE_DIR, "state.log.jsonl"), "a") as fh:
            fh.write(json.dumps(dict(row, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z")),
                                sort_keys=True) + "\n")
    except OSError:
        pass


def ingest(stdin):
    try:
        event = json.loads(stdin.read(1 << 20) or "{}")
    except ValueError:
        return
    if not isinstance(event, dict) or not event.get("hook_event_name") or not event.get("session_id"):
        return
    if os.environ.get("WQ_AGENT", "").startswith("fworker-"):
        return
    if os.path.exists(os.path.join(CONF_DIR, "DISABLED")):
        return
    proc = interactive_claude()
    if proc is None:
        return
    record_event(event, proc=proc)


def _fmt_age(seconds):
    seconds = int(max(0, seconds))
    return "%ds" % seconds if seconds < 90 else "%dm" % (seconds // 60) if seconds < 5400 \
        else "%dh" % (seconds // 3600)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="attention_state.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest", help="hook entrypoint: hook JSON on stdin, always exits 0")
    ls = sub.add_parser("list", help="current state of every tracked session")
    ls.add_argument("--json", action="store_true")
    ls.add_argument("--all", action="store_true", help="include sessions whose process is gone")
    ih = sub.add_parser("install-hooks", help="register or remove the ingest hook")
    ih.add_argument("--settings", required=True, help="a Claude Code settings.json")
    ih.add_argument("--remove", action="store_true")
    ih.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "ingest":
        try:
            ingest(sys.stdin)
        except Exception as exc:      # a state hook must never surface as a hook error
            _log({"decision": "error", "why": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
        return 0
    if args.cmd == "list":
        snap = snapshot(keep_gone=args.all)
        if args.json:
            print(json.dumps(snap, sort_keys=True))
            return 0
        now = snap["generated_at"]
        for r in snap["sessions"]:
            what = ",".join(b["tool"] or b["kind"] for b in r["blocks"])
            print("%-8s %-24s %-8s %5s  %s" % (r["state"].upper(), (r["label"] or "?")[:24],
                                               (r["session"] or "")[:8],
                                               _fmt_age(now - (r["since"] or now)), what))
        print("  ".join("%s=%d" % kv for kv in snap["counts"].items() if kv[1]) or "no sessions")
        return 0
    try:
        outcome, backup = install_hooks(args.settings, remove=args.remove, dry_run=args.dry_run)
    except (OSError, ValueError) as exc:
        print("attention_state: %s; nothing changed" % exc, file=sys.stderr)
        return 2
    print("attention_state hooks: %s in %s%s" % (outcome, args.settings,
                                                 " (backup %s)" % backup if backup else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
