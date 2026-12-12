# Agent Sandbox Architecture: LLM Agent Isolation, Egress Control, Tool Permissions

**Ticket**: wq#5415  
**Status**: Design specification  
**Scope**: Fleet-wide agent sandbox model — how foreman workers and Limpet agents are
isolated from each other, from fleet services, and from the network.

This document describes the security architecture that sandboxes every LLM agent session
the fleet runs. It maps the existing primitives, identifies the threat model they address,
names the gaps, and specifies the controls needed to close them.

## 0. Threat model

An LLM agent that executes tool calls (shell commands, file I/O, network requests, MCP
verbs) on a shared host is an attacker-equivalent process — it runs arbitrary code shaped
by an external model provider whose outputs are not deterministic and can be influenced by
prompt injection from untrusted inputs (issue descriptions, file contents, web pages).

### 0.1 Attack surface (OWASP Agentic Top 10, Dec 2025)

The fleet's agent sessions are exposed to five of the ten OWASP ASI risks most directly
(source: https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/,
fetched 2026-12-12):

| OWASP ID | Risk | Fleet exposure |
|---|---|---|
| ASI01 | Agent Goal Hijack | Injected instructions in ticket detail, file contents, web scrape results |
| ASI02 | Tool Misuse | Shell access, file writes, MCP calls — a hijacked agent can rm, exfiltrate, pivot |
| ASI04 | Unexpected Code Execution | Agent generates and runs code; a compromised session runs anything allowed |
| ASI05 | Identity & Privilege Abuse | Worker identity carries SSH keys, git credentials, API tokens |
| ASI06 | Excessive Agency | Agent has more permissions than any single task requires |

### 0.2 Blast-radius classes

| Class | Description | Current containment |
|---|---|---|
| **Data exfiltration** | Agent reads secrets and sends them out via curl, MCP, DNS | Egress proxy (§3), credential path deny (guard.sh), masking tripwire |
| **Lateral movement** | Agent SSHs to other fleet nodes, reads other worktrees | Capability preflight (capability.py), fleet-exec-policy.yaml |
| **Credential theft** | Agent reads token files, .env, ssh keys | Path deny in guard.sh, 0600 perms, token-engine scoped minting |
| **Host compromise** | Agent escapes sandbox, gains root, persists | Process-level (no root, no sudo), worktree scoping, host hardening |
| **Resource exhaustion** | Fork bomb, disk fill, runaway subprocess | cgroup limits (§2.4), worktree size cap, fworker timeout |
| **Cross-agent interference** | One session corrupts another's worktree or state | Worktree isolation, slock resource leases |

## 1. Isolation model — defense in depth

The fleet uses **Level 1.5 isolation** (process + namespace, short of full VM) with
compensating controls. Each layer is described below with its boundary and what it stops.

```
┌─────────────────────────────────────────────────────────────────┐
│ Host OS (Lumen / Set / Maksoor)                                 │
│                                                                 │
│  ┌────────────────────────────────────────────────────────────┐ │
│  │ Layer 4: Fleet policy (capability.py, fleet-exec-policy)   │ │
│  │  ┌─────────────────────────────────────────────────────┐   │ │
│  │  │ Layer 3: Tool-call gate (guard.sh, action_gate.py)  │   │ │
│  │  │  ┌──────────────────────────────────────────────┐   │   │ │
│  │  │  │ Layer 2: Permission profile (allowlist)      │   │   │ │
│  │  │  │  ┌───────────────────────────────────────┐   │   │   │ │
│  │  │  │  │ Layer 1: Process sandbox (worktree)   │   │   │   │ │
│  │  │  │  │  ┌────────────────────────────────┐   │   │   │   │ │
│  │  │  │  │  │ Layer 0: LLM session (claude)  │   │   │   │   │ │
│  │  │  │  │  └────────────────────────────────┘   │   │   │   │ │
│  │  │  │  └───────────────────────────────────────┘   │   │   │ │
│  │  │  └──────────────────────────────────────────────┘   │   │ │
│  │  └─────────────────────────────────────────────────────┘   │ │
│  └────────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────────┘
```

### 1.1 Layer 0: LLM session boundary

The Claude CLI (`claude -p`) process. The model can only act through tool calls; there is
no direct shell access outside the tool framework.

**What it stops**: nothing on its own — the model is the threat source.  
**What it provides**: a choke point where every action is a structured tool call that
higher layers can inspect.

### 1.2 Layer 1: Process sandbox (worktree isolation)

Each fworker session gets a dedicated git worktree at `/home/lumen/worktrees/wq<id>-<attempt>/`.
The Claude CLI's `--add-dir` flags and the settings-pack's `addDirectoryPaths` constrain
filesystem access to:

- The worktree itself (read/write)
- Explicitly granted read-only directories (`/home/lumen/kb`, `/home/lumen/fleet-intel`, etc.)
- `/tmp/fworker-wq<id>` (scratch space)

**Implementation**: `harness/fworker.py` — worktree creation, `--add-dir` assembly.  
**What it stops**: cross-worktree reads/writes, access to other sessions' state.  
**Residual risk**: the `lumen` user's home directory is reachable by absolute path if not
denied at Layer 2/3; shared `/tmp` without per-session namespacing.

### 1.3 Layer 2: Permission profile (command allowlist)

The settings pack rendered by `harness/permission_profiles.py` defines which tool calls
the Claude CLI will even present to the model. The allowlist is **positive-only** — anything
not listed is denied before it reaches the model.

**Structure** (`harness/permission-profiles/`):
- `base.json` — cross-toolchain: git, wq, inspection commands, file tools
- `python.json` / `node-ts.json` / `shell.json` — toolchain-specific additions
- `ops-apply.json` — fleet-exec verbs for ops-lane tickets
- `verify-probe.json` — read-only subset for verify-pass sessions
- `repos.d/<repo>.json` — per-repo profile declarations

**What it stops**: tool calls the session has no business making (e.g. a Python repo worker
cannot run `npm publish`).  
**Residual risk**: the allowlist is pattern-matched (`Bash(git *)`) — a sufficiently
creative command within an allowed pattern can still be hostile. Layer 3 compensates.

### 1.4 Layer 3: Tool-call gate (guard.sh + action_gate.py)

A `PreToolUse` hook (`harness/guard.sh`) that inspects every tool call that passed Layer 2.
Fail-closed: unparseable input, missing fields, unknown host, or any internal error = deny.

**Deny classes** (from guard.sh):
- **Denied verbs**: `sudo`, `reboot`, `shutdown`, `poweroff`, `halt`, `init 0|6`
- **systemctl stop/disable/mask**: fleet services cannot be stopped by agents
- **Credential-shaped literals**: pattern match on `ghp_`, `sk-ant-`, `AKIA`, token KV pairs
- **Path denials**: `/home/lumen/.secrets`, credential files, other workers' worktrees
- **rm -rf scope**: only allowed within the session's own worktree or `/tmp/fworker-wq<id>`
- **Nested hookless sessions**: `--safe-mode`, `--restricted`, `--bare`, `disableAllHooks`
- **Docker mutations**: only `docker ps` and `docker logs` allowed
- **MAC spoofing**: `ip link set`, `macchanger` denied
- **Force push**: `git push --force` / `--force-with-lease` denied fleet-wide

**What it stops**: the hostile commands a hijacked agent would need for damage — privilege
escalation, credential exfiltration, service disruption, evidence destruction.  
**Residual risk**: string-matching on shell commands is fundamentally bypassable
(encoding, indirection). The deny list is a wall, not a proof.

### 1.5 Layer 4: Fleet policy (capability preflight + fleet-exec-policy)

Before a worker session starts, `harness/capability.py` runs a preflight check:

- **Path reachability**: every directory the ticket's `needs` field references must exist
  and be within the allowed set
- **Node authorization**: SSH/copy/restart targets must be known fleet nodes with
  Tailscale IPs; `fleet-exec-policy.yaml` can deny specific nodes or unit patterns
- **THOR hardlock**: Thor (100.112.151.100) is unconditionally denied for restart/reboot

**What it stops**: a ticket that names unreachable paths or unauthorized nodes is refused
before a worker slot is burned.

## 2. Agent identity and credential scoping

### 2.1 Token engine (scoped credential minting)

The token-engine daemon (`token-engine/token_engine_daemon.py`) mints short-lived,
scope-limited credentials for each worker session:

- **Per-ticket scoping**: tokens are minted against a specific ticket ID and revoked at
  session end (`guard.sh` SessionEnd lifecycle hook → `te_client.py --verb ticket-end`)
- **Grant-based authorization**: the daemon only mints tokens that match the worker's
  grant file (capability preflight determines what the grant contains)
- **Automatic revocation**: on session end, on kill-switch activation, and on daemon
  restart (reaper sweep)

### 2.2 Credential isolation rules

| Credential class | Storage | Agent access | Rotation trigger |
|---|---|---|---|
| Git push tokens | token-engine mint | Per-ticket, auto-revoked | Session end |
| SSH keys | `~/.ssh/` (0600) | Denied by guard.sh path deny | Manual |
| API keys (Anthropic, etc.) | `/home/lumen/.secrets/` (0600) | Denied by guard.sh path deny | On exposure |
| MCP server tokens | Environment variables | Set by fworker, not readable by agent shell | Session-scoped |
| Fleet service tokens | Vault / systemd credentials | Never exposed to agent process | Rotation policy |

### 2.3 Kill switch (incident response)

`security/agent_kill.py` performs an eight-step atomic shutdown of a compromised agent:
stop process → revoke credentials → invalidate MCP → cancel work → release leases →
prevent restart → preserve audit → quarantine workspace. Every step is idempotent and
logged to a tamper-evident incident timeline.

### 2.4 Resource limits

| Resource | Limit | Mechanism |
|---|---|---|
| Wall-clock runtime | Lease TTL (default 240 min) | fworker lease expiry |
| Bash command timeout | 600s foreground / 7200s background | Claude CLI timeout |
| Worktree disk | Monitored, no hard cap (gap — see §5) | — |
| Subprocess count | No hard cap (gap — see §5) | — |
| Memory | No per-session cap (gap — see §5) | — |

## 3. Egress control

### 3.1 Current state

Network egress from agent sessions is **partially controlled**:

**Controlled paths**:
- `guard.sh` denies `curl` to known credential-exfiltration patterns (not comprehensive)
- The masking tripwire (`harness/masking.py`) detects credential-shaped strings in command
  output and flags them for rotation
- MCP server connections are pre-configured; agents cannot register new MCP servers
- `fleet-search` proxies web searches through SearXNG on localhost — the agent never
  touches the upstream search engine directly

**Uncontrolled paths** (gaps):
- Arbitrary `curl`/`wget` to any destination is allowed by the base permission profile
- Python `requests`, `urllib`, `socket` in generated code have no egress filter
- DNS exfiltration (encoding data in DNS queries) is not monitored
- MCP tool calls that happen to make outbound requests (firecrawl, etc.) have no
  destination allowlist

### 3.2 Target architecture: egress proxy

The target state is a transparent egress proxy that all agent-originated traffic passes
through, with a default-deny policy and an allowlist of approved destinations.

```
Agent session ──► iptables REDIRECT ──► Egress proxy (per-session) ──► Internet
                   (port 80/443)         ├─ Allowlist check
                                         ├─ Request logging
                                         ├─ Rate limiting
                                         └─ Credential scanning
```

**Implementation options** (ranked by fleet fit):

| Option | Mechanism | Pros | Cons |
|---|---|---|---|
| **iptables + squid** | Per-UID REDIRECT to squid with ACLs | Simple, well-understood, no kernel patches | UID-based (all fworkers share `lumen` user) |
| **network namespace per session** | `ip netns` with veth pair + proxy | True network isolation per session | Operational complexity, requires root setup |
| **eBPF egress filter** | BPF program on cgroup attached per-session | Fine-grained, low overhead, per-cgroup | Requires eBPF toolchain, kernel 5.8+ |
| **Landlock + seccomp** | Restrict `connect()` syscall destinations | Kernel-native, no proxy needed | Limited to IP/port, no domain-level filtering |

**Recommended approach**: network namespace per session (option 2), because the fleet
already runs multiple concurrent agent sessions under the same `lumen` user, and UID-based
filtering cannot distinguish them. Each fworker session would:

1. Create a network namespace at session start
2. Configure a veth pair with the host
3. Route traffic through a per-session squid instance (or shared squid with per-ns ACLs)
4. Apply a default-deny policy with an allowlist: `github.com`, `api.anthropic.com`,
   `registry.npmjs.org`, `pypi.org`, fleet Tailscale IPs, `localhost`
5. Tear down the namespace at session end

The namespace boundary also isolates DNS, preventing DNS exfiltration without a separate
DNS filter.

## 4. Tool permissions model

### 4.1 Current permission layers

Tool permissions are enforced at three levels, each narrower than the last:

```
Claude CLI built-in ──► Permission profile (allowlist) ──► guard.sh (deny list)
     (broadest)              (per-repo positive list)         (fleet-wide deny)
```

1. **Claude CLI**: the `--permission-mode` and `--settings` flags determine which tools the
   CLI exposes. Workers run in a restricted mode where the settings pack is authoritative.

2. **Permission profiles**: `permission_profiles.py` renders a merged allowlist from
   toolchain profiles + per-repo overrides + archetype grants. The allowlist is **closed** —
   anything not explicitly listed is denied at the CLI level before the model sees it.

3. **guard.sh**: a `PreToolUse` hook that inspects the content of allowed tool calls.
   This is the **semantic** layer — it understands what a command does, not just what tool
   category it falls in. It is fail-closed: any error in parsing or matching = deny.

### 4.2 Permission scoping by context

| Context | Profile | Additional grants | Additional denials |
|---|---|---|---|
| Standard build ticket | `base` + toolchain | — | — |
| Ops-apply ticket | `base` + `ops-apply` | `fleet-exec`, `lumen-run`, SSH | — |
| Verify-pass probe | `base` + `verify-probe` | — | Write, Edit (read-only) |
| Fire-lane (manual approval) | `base` + toolchain | — | FIRE_TOKEN_FILE path |
| Limpet RE session | Limpet-specific | MCP RE tools | No fleet-exec |

### 4.3 Principle of least privilege enforcement

The current model enforces least privilege at the **toolchain** level (a Python ticket
cannot run npm) but not at the **task** level (a Python ticket that only needs to read
files gets the same shell access as one that needs to run tests). The gap is noted in §5.

### 4.4 MCP tool permissions

MCP servers are configured in the settings pack, not by the agent. An agent cannot:
- Register a new MCP server
- Modify an existing server's configuration
- Access an MCP server not in its settings pack

Each MCP server's tools are individually allowlisted in the permission profile. The
`guard.sh` hook inspects MCP tool calls the same way it inspects Bash commands.

## 5. Identified gaps and roadmap

| # | Gap | Risk | Mitigation | Priority |
|---|---|---|---|---|
| G1 | No network namespace / egress proxy | Data exfiltration via arbitrary outbound requests | §3.2 egress proxy implementation | P1 |
| G2 | No per-session cgroup limits (CPU, memory, PID) | Resource exhaustion, fork bomb | cgroup v2 per-session scope | P1 |
| G3 | No task-level permission scoping | Read-only tickets get write access | Ticket `needs` field → dynamic profile narrowing | P2 |
| G4 | Shared `/tmp` without per-session namespace | Cross-session information leakage via `/tmp` | Per-session tmpdir (already partially done: `/tmp/fworker-wq<id>`) | P2 |
| G5 | String-matching guard is bypassable | Encoded/indirect commands evade deny list | eBPF syscall audit as secondary signal | P3 |
| G6 | No runtime integrity monitoring | A compromised session could modify its own guard | Read-only bind mount of harness directory | P3 |
| G7 | DNS exfiltration not monitored | Data leakage via DNS queries | Network namespace (§3.2) isolates DNS | P1 (covered by G1) |
| G8 | No disk quota per worktree | Disk fill attack | Per-worktree quota via project quotas or btrfs subvolume | P2 |

## 6. Comparison with industry sandbox approaches

The fleet's isolation model maps to the broader agent-sandbox landscape as follows
(sources: https://grigio.org/ai-agent-sandbox-technologies-a-complete-2026-comparison/,
https://www.pandastack.ai/blog/best-secure-sandbox-for-llm-agents-2026/, both fetched
2026-12-12):

| Isolation level | Industry examples | Fleet equivalent |
|---|---|---|
| L0: No sandbox | Raw exec on host | — (never used) |
| L1: Container | Docker, LXC | — (not used for agent sessions) |
| L1.5: Process + namespace + guard | Daytona, OpenHands | **Current fleet model** |
| L2: microVM (Firecracker/gVisor) | PandaStack, E2B, CubeSandbox | — (future consideration) |
| L3: Full VM | Kata Containers, cloud VMs | — (overkill for fleet scale) |

The fleet sits at L1.5 with strong compensating controls (guard.sh, token-engine, kill
switch) that bring its effective security posture above a naive L2 deployment that lacks
those controls. The primary gap is egress (§3, G1) — most L2+ solutions include
default-deny networking, which the fleet does not yet enforce.

**Upgrade path**: the fleet does not need to jump to microVMs to close the gaps. The
recommended sequence is:
1. Network namespace per session (G1, G7) — biggest risk reduction per effort
2. cgroup v2 scoping (G2) — prevents resource exhaustion
3. Per-session tmpdir enforcement (G4) — low effort, closes cross-session leak
4. Task-level profile narrowing (G3) — requires ticket metadata enrichment
5. eBPF audit layer (G5) — secondary signal, not a gate

## 7. References

- OWASP Top 10 for Agentic Applications (2026): https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/ (fetched 2026-12-12)
- Permit.io OWASP Agentic Top 10 Controls Map: https://www.permit.io/blog/owasp-agentic-top-10-coding-agents (fetched 2026-12-12)
- AI Agent Sandbox Technologies Comparison: https://grigio.org/ai-agent-sandbox-technologies-a-complete-2026-comparison/ (fetched 2026-12-12)
- PandaStack Secure Sandboxes Roundup: https://www.pandastack.ai/blog/best-secure-sandbox-for-llm-agents-2026/ (fetched 2026-12-12)
- DeepStrike Agentic AI Security Testing: https://deepstrike.io/blog/agentic-ai-security (fetched 2026-12-12)
- Fleet internal: `harness/guard.sh` — PreToolUse fail-closed guard
- Fleet internal: `harness/capability.py` — capability preflight
- Fleet internal: `harness/permission_profiles.py` — per-repo permission rendering
- Fleet internal: `security/agent_kill.py` — incident response kill switch
- Fleet internal: `security/skill-admission-pipeline.md` — skill supply-chain defense
- Fleet internal: `token-engine/token_engine_daemon.py` — scoped credential minting
- Fleet internal: `docs/agent-security-spec.md` — Limpet prompt-injection defense
