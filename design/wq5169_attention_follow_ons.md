# wq#5169: attention follow-ons to wq#5012

wq#5012 shipped the phone push (`bin/agent-attention-notify`, lumen-bin 690068d). It left
four items for CCC v2. This document records what was found for each, what this branch
ships, and what is left as a deploy step or a ticket in another repo.

External facts carry their URL and the date fetched. Anything not checked from this worker
is marked UNVERIFIED with the reason.

## Summary

| Item | Finding | Shipped here | Left |
|---|---|---|---|
| 1. Desktop toasts, tile badge | The toast transport already exists. The missing piece was state. | `harness/attention_state.py`: hook-fed state per session, 15-minute decay, `list --json` | Register the hooks on Lumen (wq#5523). Badge in lumen/ccc (wq#5525). |
| 2. Answer from phone | Answer through the `PermissionRequest` hook decision, never by typing into the session. | `harness/attention_reply.py`: policy, one-time codes, ntfy buttons, off by default | ntfy ACL, tokens, enable, live test (wq#5524). |
| 3. tmux private socket, ControlMaster | The private socket already exists (`tmux -L shared`, wq#4395, wq#4606). | The state record carries the tmux socket and pane. | ControlMaster on the client nodes, in the Thor task (wq#5526). |
| 4. Thor hook | Not answerable from Lumen: Thor is read-denied to this worker. | Nothing on Thor. | Explicit Thor task (wq#5526). |

Nothing in this branch is live. `~/.claude/settings.json` is frozen for the life of a
worker session, so hook registration is a separate step.

## 1. Attention state

### What already delivers a toast

wq#5012 publishes to `lumen-fleet`. Two desktop consumers already read that topic:

- Thor's `ntfy-client.service` (systemd user unit) subscribes to `lumen-alerts`,
  `lumen-updates`, `lumen-briefing` and `lumen-fleet` (lumen_state `thor.ntfy_client`, since
  2026-08-10). UNVERIFIED that it raises a desktop notification for each message:
  `fleet-exec run thor ...` was refused from this worker (`grant_missing_env`). wq#5526
  carries the check.
- CCC streams `lumen-fleet` and `lumen-alerts` into its bottom-bar bell feed
  (lumen/ccc `src/config.js` `NTFY_TOPICS`, `src/ntfy.js`, wq#4607).

So a blocked session already reaches the desktop by the same message that reaches the
phone. A second toast transport would duplicate it.

### What was missing

`agent-attention-notify` sends an event and keeps nothing. A tile badge needs the state as
of now, including the case where the hooks have stopped reporting. `attention_state.py`
keeps one record per session and derives the state on read.

| State | Meaning | Stored or derived |
|---|---|---|
| working | a turn is running | stored |
| blocked | a permission prompt or elicitation is open | derived: any open block |
| idle | the turn ended, or the session just started | stored |
| unknown | said `working`, then no tracked event for 15 minutes | derived on read |
| gone | the claude process that owned the record is not running | derived on read |

`unknown` and `gone` are never stored, because a session whose hooks died cannot write its
own decay. The 15 minutes is muxflow's figure (`extract_muxflow_localix_ccc.md`, "Working
decay").

Transitions (`apply()` in `harness/attention_state.py`):

| Event | Effect |
|---|---|
| `SessionStart` | idle, blocks cleared |
| `UserPromptSubmit`, `UserPromptExpansion` | working, blocks cleared |
| `PreToolUse`, `SubagentStart`, `SubagentStop`, `PreCompact`, `PostCompact` | working. Never clears a block: `PreToolUse` fires before its own prompt and beside a sibling's. |
| `PermissionRequest` | opens a block keyed on tool name plus a hash of the input |
| `PostToolUse`, `PostToolUseFailure`, `PermissionDenied` | closes the block with the same key |
| `PostToolBatch` | closes every permission block. This is what ends a denied prompt. |
| `Notification` `permission_prompt` | opens a block only if none is open (a sandboxed network prompt has no `PermissionRequest`) |
| `Notification` `elicitation_dialog`, `elicitation_url_dialog`, `agent_needs_input` | opens a block of that kind |
| `Notification` `idle_prompt` | idle, unless a block is open |
| `Elicitation` / `ElicitationResult` | opens / closes the elicitation block |
| `Stop`, `StopFailure`, `Interrupt` | idle, blocks cleared |
| `SessionEnd` | record deleted |
| anything else | no change, and it does not refresh the decay clock |

Event names and payload fields are from the Claude Code hooks reference
(https://code.claude.com/docs/en/hooks.md, fetched 2026-12-13): `PermissionRequest` carries
`tool_name` and `tool_input` but no `tool_use_id`, which is why the block is matched on a
hash of the input; `PermissionDenied` fires for auto-mode denials only, not for a denied
dialog.

### Read contract for the badge

`python3 /home/lumen/foreman/harness/attention_state.py list --json` prints:

```json
{"generated_at": 1797190000.0, "host": "lumen", "decay_s": 900,
 "counts": {"blocked": 1, "working": 0, "unknown": 0, "idle": 0, "gone": 0},
 "sessions": [{"session": "<id>", "label": "foreman", "cwd": "/home/lumen/foreman",
               "state": "blocked", "raw_state": "working", "since": 1797189990.0,
               "last_event": "PermissionRequest", "last_event_at": 1797189990.0, "age_s": 10,
               "blocks": [{"kind": "permission", "tool": "Bash", "since": 1797189990.0}],
               "turns": 3, "error": false, "pid": 4242,
               "tmux": {"socket": "/tmp/tmux-1000/shared", "pane": "%3"}}]}
```

Sessions are ordered blocked, working, unknown, idle. `--all` adds `gone` rows. The record
on disk (0600, in a 0700 directory) holds the tool name and the input hash for an open
block and nothing else from the request: no tool input, prompt, notification text or
transcript. Non-interactive sessions and fworkers are skipped with the same test wq#5012
uses.

### Limits

- Two parallel calls with the same tool and identical input share one key; the first to
  finish closes the block for both. The `permission_prompt` notification does not reopen it.
- A denied dialog is closed by `PostToolBatch`, `Stop` or the next prompt. UNVERIFIED on a
  live session that `PostToolBatch` fires after a denial; the unit tests assert the state
  machine, not Claude Code. wq#5523 carries the live check.
- The hooks are async, so two events of one session can be folded out of order. The only
  visible case is a `PostToolUse` folded after `Stop`, which shows `working` until the
  `idle_prompt` notice a minute later.

### Deploy (wq#5523)

```
ssh lumen@100.117.66.102 'python3 /home/lumen/foreman/harness/attention_state.py install-hooks --settings /home/lumen/.claude/settings.json --dry-run'
ssh lumen@100.117.66.102 'python3 /home/lumen/foreman/harness/attention_state.py install-hooks --settings /home/lumen/.claude/settings.json'
```

The installer writes a timestamped backup beside the file, adds one async handler per event,
leaves every other hook as it was, and `--remove` restores the file exactly.

## 2. Answer from the phone

### Mechanism

Prior art: claude-remote-approver
(https://github.com/yuuichieguchi/claude-remote-approver, README fetched 2026-12-13). A
`PermissionRequest` hook pushes to ntfy with action buttons, listens on a response topic,
and prints the decision object Claude Code defines for that event
(https://code.claude.com/docs/en/hooks.md, "PermissionRequest decision control", fetched
2026-12-13). No answer falls back to the terminal dialog.

`attention_reply.py` uses that mechanism. The ticket asked for a "Lumen listener" on a
reply topic; the hook process is that listener for its own request, so there is no daemon
to deploy and no shared listener state.

Typing an answer into the session (`tmux send-keys` to the pane showing the dialog) was
rejected. The keys go to whatever has focus when they arrive: if the dialog was already
answered or a different one replaced it, the same keystroke approves something else.

### Which answers are safe

| Answer | From the phone | Why |
|---|---|---|
| Deny | Always, for any request that reached the phone | It can only stop a call. |
| Allow once | Only when every condition below holds | |
| Always allow, saved rules (`updatedPermissions`) | Never | Hermux decision 4: no permanent approval from the phone. |
| Rewritten input (`updatedInput`) | Never | The call that runs must be the call that was shown. |
| `AskUserQuestion`, `ExitPlanMode`, MCP tools, `Agent`, elicitations, free text | Never | Their input cannot be shown whole in a notification, or the answer is open-ended. |
| No answer, any failure | The terminal dialog decides | See "Timeout" below. |

Allow-once conditions (`classify()`):

1. The decisive text is shown whole. `Bash`: the command. `WebFetch`: the URL.
   `WebSearch`: the query. `Read`, `Edit`, `Write`, `MultiEdit`, `NotebookEdit`: the path.
2. It is one line of printable ASCII, at most 400 characters. This excludes heredocs,
   multi-line scripts and Unicode that renders differently from what runs.
3. Masking leaves it unchanged (`masking.mask_text`). A command carrying a credential
   shape never leaves the box, and the phone never shows text that differs from what runs.
4. It is off the local-only list: Thor by name or address; vault, cloudflared, Commander;
   credential paths and words; agent instruction and guardrail files; and for a shell
   command, power state, `systemctl stop|disable|mask`, privilege escalation, raw disk
   tools, recursive, forced or globbed deletes, forced pushes, containers other than
   `ps`/`logs`, MAC and firewall changes, indirect execution (`| sh`, `eval`, `bash -c`,
   heredocs, `xargs`), and quoting or expansion that can spell a listed word unseen
   (backslash, `$`, backtick, brace, a quote with word text on both sides).
5. A file write lands inside the session's cwd after symlinks are resolved, and not under
   `.git/`, a system directory or a unit file. The content of the write is not shown, so
   the blast radius is held to the working tree.

Condition 1 is the boundary. With the whole text on screen, tapping Allow gives Frank the
same information the terminal dialog gives him. Condition 4 is margin against a hurried
tap on a small screen. It is a pattern list over shell text and makes no claim to be
complete: a command it misses still has to be read and allowed by Frank.

### Who can read the codes

Every agent on Lumen runs as the same Unix user as the hook. Anything the hook can read
from disk, a blocked agent can read too, and `curl` is on most allowlists. If the answer
code were readable on this box, a session could approve its own request. So:

- The two codes (192 random bits each) exist only in the hook's memory and in the
  notification. They are never written to disk or to the log.
- The hook publishes in-process over HTTP. It does not use `ntfy-send`, the usual choke
  point, because `ntfy-send` passes the message to `curl -d` and the codes would sit in
  that process's argv.
- Before publishing, the hook reads the request topic twice, once anonymously and once
  with its own publish token. Unless both are refused (401 or 403) it sends nothing. The
  topic must be readable with Frank's ntfy login only, and that login is not on Lumen.
- A code answers one request. A replayed code, a code for another request, and a truncated
  code are ignored; more than 20 wrong replies abandon the round.

State today (read-only probes from Lumen, 2026-12-13): an anonymous read of
`http://127.0.0.1:8080/lumen-approve/json?poll=1` returns 403, while `lumen-fleet` and
`ccc` return 200. Lumen's ntfy already has per-user access control (lumen_state
`ntfy.frank_acl`: user `frank` has `rw lumen-commands` and read-only on the four fleet
topics). The buttons carry a write-only token for the reply topic in an `Authorization`
header, which ntfy's `http` action supports (https://docs.ntfy.sh/publish/, fetched
2026-12-13).

Residual risks, accepted:

- This closes self-approval by reading, which needs only an allow-listed `curl`. It does
  not close self-approval by writing. `reply.json` and `settings.json` belong to the same
  user, so an agent whose file writes are not themselves gated can point the hook at a
  server it runs, or register a hook that allows everything. That hole exists without
  this hook and is Claude Code's permission system to hold. The phone cannot widen it:
  the hook's config, its code and the settings files are on the local-only list.
- An agent can read the publish token and send Frank a fake request. Its buttons cannot
  answer a real one, because it does not hold a real code.
- Frank's phone, unlocked, can allow a request. ntfy has no biometric step (Hermux PR #76
  has one). That belongs to phase 2, the Messenger PWA with WebAuthn.
- Traffic to ntfy is plain HTTP inside the tailnet. Tailscale encrypts it between nodes.

### Presence and timeout

The hook blocks while it waits, and the prior-art README describes the terminal prompt as
the fallback after the hook returns. UNVERIFIED on a live session whether the dialog
is drawn while a blocking `PermissionRequest` hook is still running. The design holds
either way:

- The hook only goes to the phone when no terminal owned by this user has had input for
  `away_s` (120 s). Input time is the pty's atime, the figure `w` reports as IDLE; the
  kernel stamps it in 8-second steps. The test suite checks this against a real pty on
  this kernel (7.0.0-44).
- While waiting, a keystroke on any of those terminals ends the round at the next poll
  (2 s) and hands the prompt back.
- After `wait_s` (120 s) with no tap, the hook prints nothing and the dialog takes over.

Hermux treats no-answer as denial. Here no-answer returns the session to its ordinary
dialog, which is the closed state for an interactive session: nothing runs until a person
answers. Auto-denying would instead push the model down a different path while Frank is
walking back to the desk.

### Deploy (wq#5524)

The steps need Docker and a decision on token file paths, neither available to a worker.
Commands from https://docs.ntfy.sh/config/ (fetched 2026-12-13), to run inside the ntfy
container; the container name is UNVERIFIED (Docker is denied to this worker beyond
`ps`/`logs`):

```
ntfy user add attn-pub      && ntfy access attn-pub   lumen-approve       write-only
ntfy user add attn-button   && ntfy access attn-button lumen-approve-reply write-only
ntfy user add attn-reader   && ntfy access attn-reader lumen-approve-reply read-only
ntfy access frank lumen-approve read-only
ntfy token add attn-pub ; ntfy token add attn-button ; ntfy token add attn-reader
```

Each token goes into its own 0600 file, written from stdin, never on a command line. Then
`~/.config/agent-attention/reply.json` on Lumen:

```json
{"enabled": true,
 "publish_token_file": "<path>", "reply_write_token_file": "<path>",
 "reply_read_token_file": "<path>"}
```

and `python3 /home/lumen/foreman/harness/attention_reply.py install-hook --settings
/home/lumen/.claude/settings.json` (blocking handler, 150 s, `PermissionRequest` only).
Frank's one physical step is subscribing the phone's ntfy app to `lumen-approve`.

Live checks for that ticket: an allow and a deny from the phone; a local-only command
shows the dialog at once; a keystroke during the wait brings the dialog back; whether the
dialog is visible during the wait; and `attention_reply.py hook` leaves a
`reply.log.jsonl` row with no command text.

Kill switch: `touch ~/.config/agent-attention/DISABLED` (shared with wq#5012), or
`"enabled": false`.

## 3. tmux private socket and SSH ControlMaster

The private socket exists. `bin/shared-terminal` (lumen-bin, wq#4395) runs every shared
session on a dedicated tmux server, `tmux -L shared`, whose socket is
`/tmp/tmux-<uid>/shared`. The CCC terminal tile attaches to it:
`deploy/ccc-ttyd.service` in lumen/ccc runs
`ttyd -i 100.117.66.102 -p 7681 -W -O ... tmux -L shared new-session -A -s ccc` (wq#4606).
A session started there survives an SSH drop, a CCC restart and a Thor reboot.

Not confirmed from this worker: `/tmp/tmux-1000` did not exist when checked on 2026-12-13,
and the user systemd bus is not reachable from a worker, so whether `ccc-ttyd` is running
is open. wq#5523 carries the check.

What this branch adds: the attention record stores `$TMUX`'s socket path and `$TMUX_PANE`,
so a tile showing a blocked session can attach to the exact pane. A session started outside
tmux has `"tmux": null` and does not survive a disconnect; the badge can say so.

ControlMaster is a client-side setting and belongs on the machines Frank types from. The
recommendation is to scope it to an interactive alias, not to every connection to Lumen:

```
Host lumen-i
    HostName 100.117.66.102
    User lumen
    ControlMaster auto
    ControlPath ~/.ssh/cm-%C
    ControlPersist 10m
    ServerAliveInterval 30
    ServerAliveCountMax 3
```

A global `ControlMaster auto` for the Lumen address would also multiplex Thor's sshfs mount
and every automation call over one TCP connection. sshd caps sessions per connection
(`MaxSessions`, OpenSSH default 10; UNVERIFIED on Lumen, `sshd -T` is not on the worker
allowlist), and a stale master after a tailnet flap hangs every client that shares it. The
alias keeps that risk to the interactive path. tmux gives the persistence; ControlMaster
only makes re-attach instant.

## 4. Thor

The ticket's condition is "if Frank's interactive sessions run on Thor". What is known
from Lumen:

- Interactive Claude Code sessions run on Lumen: the wq#5012 hook log there shows a
  `permission_prompt` and an `idle_prompt` sent on 2026-12-13.
- CCC on Thor is the Electron build (lumen_state `ccc.deployed_stack`). Its terminal tile
  is a view onto Lumen's tmux (section 3), so those sessions are Lumen sessions and
  already covered.
- Whether Claude Code also runs interactively on Thor itself could not be read: Thor is
  read-denied to this worker.

Instinct 2 and the ticket both put Thor changes in an explicit task. wq#5526 holds it:
check for `claude` and a `~/.claude/settings.json` on Thor; if present, install
`agent-attention-notify` with its `ntfy-send` and `mask-secrets` dependencies and register
the `Notification` hook; confirm `ntfy-client.service` toasts a `lumen-fleet` message; add
the `lumen-i` alias. None of it restarts anything.

The reply hook stays on Lumen. Its local-only list refuses anything that names Thor, and
on Thor every path under `/home/thor` does, so it would send nothing there. That is the
intended behaviour: nothing on Thor is approved remotely.

## Tests

`harness/tests/test_wq5169_attention.py`, 103 cases: the state machine and decay window,
store permissions and the no-tool-input guarantee, hook registration (additive, idempotent,
reversible against a settings file holding other hooks), the policy table (10 phone-answerable
requests, 44 terminal-only), presence against a real pty, and the request round against a
local ntfy stand-in that enforces the read/write split above, including an open topic, a
publisher that can read, replayed and guessed codes, timeout and keystroke hand-back.

Ten mutants (ACL check skipped, `PreToolUse` clears blocks, no decay, replayed code
accepted, presence ignored, quote rule dropped, deny-list skipped, timeout allows, writer
may leave cwd, tool input stored) were each applied to the module and the suite failed on
every one.
