#!/usr/bin/env python3
"""attention_reply — answer a Claude Code permission prompt from Frank's phone (wq#5169;
Hermux phase 1, extract_hermux_approvals.md s8; mechanism after claude-remote-approver).

A blocking `PermissionRequest` hook. When a request is one the phone may answer and Frank
is away from every terminal, it pushes the request to an access-controlled ntfy topic with
two buttons, waits for the tap, and returns Claude Code's own decision object. The answer
travels as a structured hook decision. Nothing is ever typed into the session.

  allow   {"behavior": "allow"}: this one call, once. Never a saved rule
          (`updatedPermissions`), never a rewritten input (`updatedInput`).
  deny    {"behavior": "deny"} with a message telling Claude it came from the phone.
  nothing every other outcome: disabled, not phone-answerable, Frank at a terminal,
          timeout, a transport or ACL failure. No output means Claude Code shows its
          usual dialog, so the session is exactly as safe as it was without this hook.

What may be allowed from the phone (design/wq5169_attention_follow_ons.md s2): only a
request whose decisive text fits on the notification unchanged: one printable-ASCII
line, under SHOW_CAP, untouched by masking, and off the house local-only list (Thor,
power, vault, cloudflared, credentials, docker, forced deletes, forced pushes, privilege,
indirect execution). File writes also have to land inside the session's cwd. Everything
else stays a terminal decision.

The one-time codes live in this process's memory and in the notification only. They are
sent in-process (never on a command line, never through ntfy-send, whose curl would put
them in argv) and the hook refuses to send them unless the topic rejects an anonymous
reader AND rejects a reader holding the publish token: an agent running as the same Unix
user can read every file this hook can, so the codes must not be readable with anything
on this box.

  attention_reply.py hook                       PermissionRequest hook entrypoint
  attention_reply.py classify                   same stdin, prints the verdict (no network)
  attention_reply.py install-hook --settings P  register (blocking, PermissionRequest only)

Off until ~/.config/agent-attention/reply.json says {"enabled": true}. Kill switch shared
with wq#5012: touch ~/.config/agent-attention/DISABLED.
"""
import argparse
import hmac
import json
import os
import re
import secrets
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import attention_state  # noqa: E402
import masking  # noqa: E402

CONF_DIR = attention_state.CONF_DIR
STATE_DIR = attention_state.STATE_DIR
SHOW_CAP = 400           # the decisive text must fit the notification whole
DEFAULTS = {
    "enabled": False,
    "base": "http://127.0.0.1:8080",            # how this host reaches ntfy
    "phone_base": "http://100.117.66.102:8080",  # how the phone reaches it (tailnet)
    "topic": "lumen-approve",                    # phone reads, hook writes, nobody else
    "reply_topic": "lumen-approve-reply",        # phone writes, hook reads
    "publish_token_file": "",                    # 0600; write-only on `topic`
    "reply_read_token_file": "",                 # 0600; read-only on `reply_topic`
    "reply_write_token_file": "",                # 0600; write-only on `reply_topic`, rides in the button
    "wait_s": 120,                               # then the terminal dialog takes over
    "away_s": 120,                               # a keystroke newer than this = Frank is here
    "poll_s": 2,
}
HOOK_TIMEOUT_S = 150     # settings.json timeout; must exceed wait_s
MAX_JUNK = 20            # wrong replies tolerated before the round is abandoned

# Local-only, whatever the tool: (pattern, reason). A match never reaches the phone.
SENSITIVE = [
    (r"\bthor\b|100\.112\.151\.100", "names Thor"),
    (r"\b(vault|vaultwarden|cloudflared|commander)\b", "vault, cloudflared or Commander"),
    (r"\.secrets\b|credential|\.env\b|id_rsa|id_ed25519|\.ssh\b|authorized_keys|\.aws\b|\.gnupg\b"
     r"|token|passw|secret|api[_-]?key|\bpat\b", "credential material"),
    # includes this hook's own config and code: the phone must not approve its own rewiring
    (r"CLAUDE\.md|settings(\.local)?\.json|\.claude\b|instincts\.yaml|claude_memory|guard\.sh"
     r"|worker-settings|agent-attention|attention_(reply|state)", "agent instructions or guardrails"),
]
# Local-only for a shell command.
NEVER_BASH = [
    (r"\b(reboot|shutdown|poweroff|halt|suspend|hibernate)\b", "power state"),
    (r"\bsystemctl\b.*\b(stop|disable|mask|kill|isolate)\b", "stops or disables a unit"),
    (r"\b(sudo|doas|pkexec)\b|\bsu\s+-", "privilege escalation"),
    (r"\b(dd|mkfs\S*|wipefs|fdisk|parted|sgdisk|shred|blkdiscard)\b", "raw disk write"),
    (r"\brm\b[^|;&]*(\s-(-(recursive|force)\b|\w*[rRf])|[*?\[])|\bfind\b.*\s-delete\b"
     r"|\bgit\s+clean\b|\bgit\s+reset\s+--hard\b", "recursive, forced or globbed delete"),
    (r"\bgit\s+push\b.*(\s--force\S*|\s-f\b|\s--mirror\b|\s--delete\b|\s\+\S|\s:\S)",
     "forced or deleting push"),
    (r"\b(docker|podman)\b(?!\s+(ps|logs)\b)", "container change"),
    (r"\bmacchanger\b|\bip\s+link\s+set\b|\b(iptables|nft|ufw)\b|\btailscale\s+(down|logout)\b",
     "network identity or firewall"),
    (r"\|\s*(sudo\s+)?(ba|z|da|k)?sh\b|\|\s*(python3?|perl|node|ruby)\b|\b(ba|z|da)?sh\s+-c\b"
     r"|\beval\b|<<|\bbase64\b.*(-d\b|--decode)|\bxargs\b",
     "what runs is not what is shown"),
    # Quoting and expansion can spell any word on this list so that no pattern sees it
    # (`re""boot`, `r\m`, `$X`, `{rm,-rf}`). A phone-answerable command has none of it:
    # no backslash, `$`, backtick or brace, and no quote with word text on both sides.
    (r"[\\$`{]|[\w.\-/]['\"][\w.\-/'\"]", "quoting or expansion that can hide a word"),
]
SHOWN_FIELD = {"Bash": "command", "WebFetch": "url", "WebSearch": "query"}
PATH_FIELD = {"Read": "file_path", "Edit": "file_path", "Write": "file_path",
              "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
WRITERS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SYSTEM_PATH = r"(^|/)\.git(/|$)|^/(etc|usr|boot|bin|sbin|lib\w*|var|root|sys|proc|dev)(/|$)|\.(service|timer|socket)$"


# --------------------------------------------------------------------------
# policy: which requests the phone may answer
# --------------------------------------------------------------------------

def _first(rules, text):
    for pattern, reason in rules:
        if re.search(pattern, text, re.I):
            return reason
    return None


def classify(event):
    """{"phone": bool, "reason": str, "summary": str}. `summary` is the exact text the
    notification shows and is empty unless phone is True. Pure: no I/O but realpath."""
    tool = str(event.get("tool_name") or "")
    tin = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    no = lambda reason: {"phone": False, "reason": reason, "summary": ""}
    field = SHOWN_FIELD.get(tool) or PATH_FIELD.get(tool)
    if field is None:
        return no("%s input cannot be shown in full" % (tool or "this tool"))
    text = tin.get(field)
    if not isinstance(text, str) or not text.strip():
        return no("no %s to show" % field)
    if len(text) > SHOW_CAP:
        return no("longer than %d characters" % SHOW_CAP)
    if not all(32 <= ord(c) < 127 for c in text):
        return no("multi-line or non-ASCII text")
    if masking.mask_text(text)[0] != text:
        return no("masking would alter the text")
    hit = _first(SENSITIVE, text)
    if hit is None and tool == "Bash":
        hit = _first(NEVER_BASH, text)
    if hit is None and tool in PATH_FIELD:
        real = os.path.realpath(os.path.join(str(event.get("cwd") or "/"), text))
        if re.search(SYSTEM_PATH, real) or _first(SENSITIVE, real):
            hit = "system or guarded path"
        elif tool in WRITERS:
            cwd = os.path.realpath(str(event.get("cwd") or "/"))
            if cwd == "/" or not (real + "/").startswith(cwd.rstrip("/") + "/"):
                hit = "writes outside the session directory"
    if hit:
        return no(hit)
    return {"phone": True, "reason": "shown in full", "summary": "%s: %s" % (tool, text)}


def decision(behavior):
    """The PermissionRequest decision object, as a JSON string."""
    body = {"behavior": behavior}
    if behavior == "deny":
        body["message"] = ("Denied by Frank from his phone. Do not retry this call; "
                           "continue without it or stop and say what you need.")
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                              "decision": body}})


# --------------------------------------------------------------------------
# presence: is Frank at a terminal
# --------------------------------------------------------------------------

def last_keystroke(dev_dir="/dev/pts"):
    """Unix time of the newest input on any terminal this user owns, or None when that
    cannot be read. The kernel stamps a pty's atime when its reader consumes input (the
    figure `w` shows as IDLE), in 8-second steps."""
    newest = None
    try:
        names = os.listdir(dev_dir)
    except OSError:
        return None
    for name in names:
        if not name.isdigit():
            continue
        try:
            st = os.stat(os.path.join(dev_dir, name))
        except OSError:
            continue
        if st.st_uid == os.getuid():
            newest = st.st_atime if newest is None else max(newest, st.st_atime)
    return newest


# --------------------------------------------------------------------------
# ntfy, in-process
# --------------------------------------------------------------------------

def read_token(path):
    """Token from a 0600 file; "" when no file is configured. A file readable by group or
    other is refused: the reply path is only as private as its tokens."""
    if not path:
        return ""
    st = os.stat(path)
    if st.st_mode & 0o077:
        raise PermissionError("%s is mode %o, want 600" % (path, st.st_mode & 0o777))
    with open(path) as fh:
        return fh.read().strip()


def http(method, url, bearer="", body=None, timeout=10):
    """(status, text). A refused request is a status, not an exception."""
    req = urllib.request.Request(url, data=body, method=method)
    if bearer:
        req.add_header("Authorization", "Bearer " + bearer)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(1 << 20).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def _poll_url(cfg, topic, since):
    return "%s/%s/json?poll=1&since=%s" % (cfg["base"].rstrip("/"),
                                           urllib.parse.quote(topic), since)


def topic_is_private(cfg, publish_bearer, http_fn=http):
    """True only when the request topic refuses BOTH an anonymous reader and a reader
    holding the publish token. Anything else (open topic, error, odd status) is False."""
    for bearer in ("", publish_bearer):
        status, _ = http_fn("GET", _poll_url(cfg, cfg["topic"], "1s"), bearer)
        if status not in (401, 403):
            return False
        if not publish_bearer:
            break
    return True


def replies(cfg, bearer, since, http_fn=http):
    """Message bodies published to the reply topic at or after `since` (unix seconds)."""
    status, text = http_fn("GET", _poll_url(cfg, cfg["reply_topic"], int(since)), bearer)
    if status != 200:
        raise OSError("reply topic read: HTTP %s" % status)
    out = []
    for line in text.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict) and msg.get("event") == "message":
            out.append(str(msg.get("message") or "").strip())
    return out


def notification(cfg, event, summary, rid, codes, reply_bearer, expires):
    """The ntfy JSON publish body: the request in full and one button per answer."""
    cwd = str(event.get("cwd") or "")
    label = os.environ.get("WQ_AGENT") or os.path.basename(cwd.rstrip("/")) or "?"
    host = socket.gethostname().split(".")[0]
    url = "%s/%s" % (cfg["phone_base"].rstrip("/"), cfg["reply_topic"])
    headers = {"Authorization": "Bearer " + reply_bearer} if reply_bearer else {}

    def button(label_text, answer):
        return {"action": "http", "label": label_text, "url": url, "method": "POST",
                "headers": headers, "body": "%s.%s" % (rid, codes[answer]), "clear": True}

    return {"topic": cfg["topic"], "priority": 4, "tags": ["lock"],
            "title": "Allow? %s/%s" % (host, label),
            "message": "%s\n%s · session %s · request %s\nNo answer by %s: decide at the terminal."
                       % (summary, host, str(event.get("session_id") or "")[:8], rid,
                          time.strftime("%H:%M:%S", time.localtime(expires))),
            "actions": [button("Allow once", "allow"), button("Deny", "deny")]}


def ask_phone(cfg, event, summary, http_fn=http, now_fn=time.time, sleep_fn=time.sleep,
              keystroke_fn=last_keystroke):
    """Run one request round. Returns ("allow"|"deny"|None, why)."""
    publish_bearer = read_token(cfg["publish_token_file"])
    if not topic_is_private(cfg, publish_bearer, http_fn):
        return None, "request topic is readable without Frank's login"
    rid = secrets.token_hex(4)
    codes = {"allow": secrets.token_urlsafe(24), "deny": secrets.token_urlsafe(24)}
    start = now_fn()
    body = notification(cfg, event, summary, rid, codes,
                        read_token(cfg["reply_write_token_file"]), start + cfg["wait_s"])
    status, _ = http_fn("POST", cfg["base"].rstrip("/") + "/", publish_bearer,
                        json.dumps(body).encode())
    if status != 200:
        return None, "publish failed: HTTP %s" % status
    read_bearer = read_token(cfg["reply_read_token_file"])
    seen, junk = set(), 0
    while now_fn() - start < cfg["wait_s"]:
        sleep_fn(cfg["poll_s"])
        typed = keystroke_fn()
        if typed is not None and typed > start:
            return None, "terminal in use: handing back to the dialog"
        for text in replies(cfg, read_bearer, start - 1, http_fn):
            if text in seen:
                continue
            seen.add(text)
            for answer, code in codes.items():
                if hmac.compare_digest(text.encode(), ("%s.%s" % (rid, code)).encode()):
                    return answer, "answered from the phone"
            junk += 1
            if junk > MAX_JUNK:
                return None, "too many wrong replies"
    return None, "no answer in %ds" % cfg["wait_s"]


# --------------------------------------------------------------------------
# hook
# --------------------------------------------------------------------------

def load_config(conf_dir=None):
    """The merged config, or None when the reply path is off."""
    conf_dir = conf_dir or CONF_DIR
    if os.path.exists(os.path.join(conf_dir, "DISABLED")):
        return None
    try:
        with open(os.path.join(conf_dir, "reply.json")) as fh:
            user = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(user, dict) or user.get("enabled") is not True:
        return None
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in user.items() if k in DEFAULTS})
    cfg["wait_s"] = max(10, min(int(cfg["wait_s"]), HOOK_TIMEOUT_S - 20))
    return cfg


def _log(row):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(os.path.join(STATE_DIR, "reply.log.jsonl"), "a") as fh:
            fh.write(json.dumps(dict(row, ts=time.strftime("%Y-%m-%dT%H:%M:%S%z")),
                                sort_keys=True) + "\n")
    except OSError:
        pass


def run_hook(event, cfg, interactive_fn=attention_state.interactive_claude,
             keystroke_fn=last_keystroke, now_fn=time.time, **ask):
    """(stdout text, log row). stdout is "" unless the phone answered."""
    row = {"session": str(event.get("session_id") or "")[:8], "tool": event.get("tool_name")}
    if event.get("hook_event_name") != "PermissionRequest":
        return "", None
    if cfg is None:
        return "", None
    if os.environ.get("WQ_AGENT", "").startswith("fworker-") or interactive_fn() is None:
        return "", dict(row, outcome="skip", why="non-interactive")
    verdict = classify(event)
    if not verdict["phone"]:
        return "", dict(row, outcome="local", why=verdict["reason"])
    typed = keystroke_fn()
    if typed is None or now_fn() - typed < cfg["away_s"]:
        return "", dict(row, outcome="local", why="Frank is at a terminal")
    start = now_fn()
    answer, why = ask_phone(cfg, event, verdict["summary"], now_fn=now_fn,
                            keystroke_fn=keystroke_fn, **ask)
    row = dict(row, outcome=answer or "local", why=why, waited_s=int(now_fn() - start))
    return (decision(answer) if answer else ""), row


def main(argv=None):
    ap = argparse.ArgumentParser(prog="attention_reply.py", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hook", help="PermissionRequest hook entrypoint (hook JSON on stdin)")
    sub.add_parser("classify", help="print the phone/local verdict for a hook JSON on stdin")
    ih = sub.add_parser("install-hook", help="register or remove the blocking hook")
    ih.add_argument("--settings", required=True)
    ih.add_argument("--remove", action="store_true")
    ih.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "install-hook":
        command = "python3 " + os.path.abspath(__file__) + " hook"
        try:
            outcome, backup = attention_state.install_hooks(
                args.settings, remove=args.remove, dry_run=args.dry_run, command=command,
                events=("PermissionRequest",),
                handler={"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S})
        except (OSError, ValueError) as exc:
            print("attention_reply: %s; nothing changed" % exc, file=sys.stderr)
            return 2
        print("attention_reply hook: %s in %s%s" % (outcome, args.settings,
                                                    " (backup %s)" % backup if backup else ""))
        return 0
    try:
        event = json.loads(sys.stdin.read(1 << 20) or "{}")
        if not isinstance(event, dict):
            return 0
        if args.cmd == "classify":
            print(json.dumps(classify(event), sort_keys=True))
            return 0
        out, row = run_hook(event, load_config())
        if row:
            _log(row)
        if out:
            print(out)
    except Exception as exc:   # any failure = no output = the terminal dialog decides
        _log({"outcome": "error", "why": "%s: %s" % (type(exc).__name__, str(exc)[:200])})
    return 0


if __name__ == "__main__":
    sys.exit(main())
