# Zero-drop MCP transport and LiteLLM terminal-local routing

*Architecture spec, Batch S4, 2026-12-28. Covers the Horus MCP bridge, its Cloudflare path, and the LiteLLM gateway on Lumen. Nothing here is deployed.*

**Evidence level.** "Measured" means run on 2026-12-28: bridge and router tests in a sandbox pinned to fleet versions, restart and hang tests under Lumen's systemd user manager (throwaway units, since removed), and one 20 s framing check on live Horus. "Fleet record" means a ticket or episode. Bracketed numbers are web sources.

## Bottom line

1. **The live drop risk on Horus is silence, not SSE.** The bridge sends nothing until a tool call finishes, so any call longer than the shortest timeout on the path dies. A newer mcp-proxy plus one flag fixes it.
2. **Do not build session resumption.** MCP revision 2026-07-28 removed sessions and `Last-Event-ID` replay [1][2]. Survive broken streams with job handles.
3. **Socket activation plus a draining stop gives zero-loss restarts.** Measured: 0 failed calls, against 134 of 726 for a plain unit.
4. **No live local or free rung spills to a paid API.** But cloud chains do not end on a local rung, and the current gate misses two ways to introduce a spill.
5. **One failed DeepSeek call can cost 32 upstream attempts.** A flat fallback graph cuts that to 6.

## Corrections to the brief

| Brief | Actual state |
|---|---|
| Horus uses `supergateway` | Replaced 2026-10-07 by mcp-proxy 0.12.0, stateless, one shared child. supergateway 4.1.0 remains only on Lumen's memory MCP |
| Long-lived SSE streams drop when idle | Horus serves none. It returns plain JSON per POST |
| 100 s Cloudflare read timeout | Now 125 s on the limits page [3], 120 s on the 524 page [4]; fixed below Enterprise. Design to 100 s |
| Qwen Cloud is a live provider | Rungs deleted 2026-12-03 (key returned 401). Qwen models run on Groq, OpenRouter and Ollama |
| Free chains end locally | They end on `or-free-router`, a cloud rung |

## 1. Why calls drop

### 1.1 Taxonomy

| # | Cause | Evidence | Fix |
|---|---|---|---|
| R1 | **Silent response.** mcp-proxy 0.12.0 hard-codes JSON mode: headers and body arrive together at the end | Measured: 40 s call, first byte at 40.0 s; same on live Horus at 20 s | SSE response with heartbeat |
| R2 | **Caller gives up.** The old Worker aborted at 70 s; Claude Code allows 60 s to first byte by default [6] | wq#3264: 28 of 32 cancels at 66–72 s | Early first byte; handles for long work |
| R3 | **Child reaped with the call.** Stateless supergateway spawns one child per request | Measured: 4 calls, 4 PIDs. Fleet record: 24 leaked children in 100 s | One shared child |
| R4 | **Bridge restart.** Nobody listens on the port | Origin refused 2026-12-25 06:52:57 UTC, the second the gateway restarted | systemd holds the socket |
| R5 | **Frozen child behind a live listener** | Measured: `initialize` returns 200 while `tools/list` hangs. Today's watchdog probes only `initialize` | Probe through the child |
| R6 | **Edge loss.** One cloudflared replica | QUIC dial timeouts across 41 s on 2026-12-22 | Second replica |
| R7 | **Worker lifecycle.** Client disconnect cancels the request; runtime updates allow 20 minutes to finish [5] | Not on the current connector path | None |

In 14 days Horus's cloudflared logged 20 client-side cancels, one origin refusal and one edge outage. The cancels cannot be split between R1 and R2, because cloudflared does not log duration. The same change addresses both.

### 1.2 What the protocol now says

Revision 2026-07-28 makes every request a self-contained POST, with no `initialize`, `Mcp-Session-Id` or standalone GET stream [1][2]. Consequences:

- **A broken stream loses the request**, and the client must reissue it under a new ID [2]. A retried `start_process` runs twice unless the tool is idempotent.
- **Closing the stream means cancel** [1]. A proxy timeout therefore also tells the server to stop.
- **Heartbeats are SSE comment lines** [1]; the `ping` method is gone [2].
- **HTTP+SSE is formally deprecated** [2].

FastMCP's `EventStore` still offers replay for older clients [12]. Skip it: the fleet's stateless Commander rule already matches the new model.

### 1.3 Bridges compared (measured, small FastMCP child)

| Bridge, stateless | First byte, slow call | Heartbeat | Children per 4 calls | Serves 2026-07-28 |
|---|---|---|---|---|
| mcp-proxy 0.12.0 (live) | At completion | None | 1 | No |
| mcp-proxy 0.15.4 `--no-json-response` | Immediate | 15 s | 1 | No |
| supergateway 4.5.0 | Immediate | 15 s | 4 | Not with a legacy child |
| FastMCP 4.2.12 `create_proxy(mode="legacy")` | Immediate; 15 s for modern clients | 15 s | 1 | Yes |

Without the flag, 0.15.4 is as silent as 0.12.0.

### 1.4 Migration steps

1. **Stage mcp-proxy 0.15.4** beside the live copy on a spare loopback port. Keep 0.12.0 for rollback.
2. **Allow-list the tunnel hostname.** Measured: 0.15.4 answers 421 to any non-local `Host` header, which 0.12.0 accepted. Without `--allowed-host`, cutover breaks every tunneled call.
3. **Cut over with the units in section 2**, attended.
4. **Move long work to handles.** Anything that may pass 55 s goes through `lumen-run start`, which returns a job name to poll. This survives every row in 1.1. MCP's tasks extension standardizes the pattern [2].
5. **Make state-changing tools retry-safe:** accept a request key and return the earlier result on a repeat.
6. **Then go dual-era** with the FastMCP proxy. Set `mode="legacy"`; by default it mirrors the client's era, and modern calls to a legacy child failed.

The memory MCP can stay on supergateway: it heartbeats correctly, at the cost of one process per call.

### 1.5 Cloudflare Tunnel or Tailscale Funnel

Keep Cloudflare as primary: it enforces Zero Trust policy at the edge, and the heartbeat handles its response limit. Funnel relays raw TCP with TLS ending on the node, so it has no HTTP timeout that I could find documented. It is limited to three ports, has an unpublished bandwidth cap, and is still labeled beta [7]. Its use is break-glass access that shares no failure mode with Cloudflare. It has no edge policy, so never put a shell behind it without authentication in the bridge.

Fleet nodes running Claude Code need neither. Point them at the bridge over the tailnet.

## 2. Supervised bridge topology

```
client -> tunnel or tailnet -> 127.0.0.1:3100   mcp-bridge.socket (systemd holds the port)
                                    | fd 3
                               mcp-bridge.service   bridge.py = mcp-proxy + probe thread
                                    | stdio
                               one Desktop Commander child
```

During a restart, new connections wait in the kernel queue instead of being refused.

```ini
# /etc/systemd/system/mcp-bridge.socket
[Socket]
ListenStream=127.0.0.1:3100
Backlog=256

[Install]
WantedBy=sockets.target
```

```ini
# /etc/systemd/system/mcp-bridge.service
[Unit]
Description=MCP bridge: Streamable HTTP to one stdio child
Requires=mcp-bridge.socket
After=mcp-bridge.socket
StartLimitIntervalSec=0

[Service]
Type=notify
User=horus
Environment=PYTHONPATH=/home/horus/opt/mcp-bridge/lib
Environment=PATH=/home/horus/.npm-global/bin:/usr/local/bin:/usr/bin:/bin
Environment=BRIDGE_PROBE_URL=http://127.0.0.1:3100/mcp
# defines BRIDGE_PUBLIC_HOST, the tunnel hostname
EnvironmentFile=/etc/default/mcp-bridge
ExecStart=/usr/bin/python3 /home/horus/opt/mcp-bridge/bridge.py --host 127.0.0.1 --port 3100 --stateless --no-json-response --allowed-host ${BRIDGE_PUBLIC_HOST} --pass-environment -- /home/horus/.npm-global/bin/desktop-commander
WatchdogSec=45
TimeoutStartSec=90
TimeoutStopSec=60
KillMode=mixed
Restart=always
RestartSec=1
RestartSteps=5
RestartMaxDelaySec=30
MemoryHigh=4G
MemoryMax=5G

[Install]
WantedBy=multi-user.target
```

- **`KillMode=mixed`** signals only the bridge, so in-flight calls finish while the child is alive. The default kills the child too and loses them.
- **`Type=notify`** reports "started" only after a probe has crossed HTTP, proxy and child.
- **`WatchdogSec`** must exceed the longest time the child may legitimately block `tools/list`.
- **`StartLimitIntervalSec=0`** keeps a crash loop from failing the unit for good.

```python
#!/usr/bin/env python3
"""mcp-bridge: mcp-proxy on a systemd socket, with end-to-end readiness and watchdog."""
import json, os, socket, sys, threading, time, urllib.request
import uvicorn

URL = os.environ["BRIDGE_PROBE_URL"]
PERIOD = int(os.environ.get("WATCHDOG_USEC", "45000000")) / 3e6      # probe 3x per window

if os.environ.get("LISTEN_FDS") == "1":                              # inherit systemd's socket
    _init = uvicorn.Config.__init__
    uvicorn.Config.__init__ = lambda self, *a, **k: _init(self, *a, **{**k, "fd": 3})

def notify(state):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.connect(os.environ["NOTIFY_SOCKET"].replace("@", "\0", 1))
        s.send(state.encode())

def probe():                                                         # HTTP -> proxy -> stdio child
    body = json.dumps({"jsonrpc": "2.0", "id": "wd", "method": "tools/list", "params": {}})
    req = urllib.request.Request(URL, body.encode(), {"Content-Type": "application/json",
                                 "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=PERIOD) as r:
        return b'"tools"' in r.read()

def watch():
    ready = False
    while True:
        try:
            if probe():
                notify("WATCHDOG=1" if ready else "READY=1")
                ready = True
        except Exception as e:
            print(f"bridge probe failed: {e!r}", file=sys.stderr, flush=True)
        time.sleep(PERIOD if ready else 0.5)

threading.Thread(target=watch, daemon=True).start()
from mcp_proxy.__main__ import main                                  # noqa: E402
sys.exit(main())
```

**Measured under systemd 259** (four looping clients plus one 4 s call in flight; mcp-proxy 0.12.0; `WatchdogSec=6`):

| Scenario | OK | Failed | Slowest | In-flight call |
|---|---|---|---|---|
| Plain unit, restart | 592 | 134 | 0.1 s | Lost |
| Socket unit, restart | 340 | 0 | 4.6 s | Completed |
| Socket unit, child frozen | 907 | 4 | 5.9 s | Lost |

A hang still loses whatever was inside the frozen child. Only handles cover that case.

**Client reconnection.** Claude Code retries a dropped HTTP server five times, doubling from one second, then keeps trying in the background after transient errors [6]. A per-server `timeout` above 60000 also raises its first-byte limit [6]. claude.ai connectors expose no such setting, so they depend on the early first byte. For stdio-only clients, mcp-proxy 0.14.0 or later recovers a lost session on the next request without replaying the last [13].

**Before cutover:** carry over `launch.py`'s `/health` route and `dc-gateway`'s `ExecStartPre`, logging and hardening drop-ins. Stop `mcp-gateway-watchdog` from restarting this unit, so two supervisors do not fight.

**Second replica:** run the same units on another node and join its cloudflared to the same tunnel. Handles are node-local, so handle tools must return the hostname.

## 3. LiteLLM: enforced terminal-local rungs

### 3.1 How a spill can happen

Tested on the pinned 1.83.10 with counting stub servers. "Gate" is `check_recipe.py` (wq#5347), which correctly passes the live config.

| Vector | Reaches paid | Gate catches it |
|---|---|---|
| Free or local → paid edge, direct or through a second hop | Yes | Yes |
| `default_fallbacks` | Yes | Yes |
| **`"*"` key inside `fallbacks`** | Yes | **No** |
| **Paid deployment sharing a local group's name** | Yes, 8 of 20 calls | **No** |
| `fallbacks` in the request body | Yes | Scoped keys block it |
| **`context_window_fallbacks` or `content_policy_fallbacks` in the request body** | Yes | **No: 1.83.10 skips the key's model list.** Fixed by 1.115.1 |

### 3.2 Flat graph

Each fallback target runs its own list and retries, so nested lists multiply. Worst case measured, every upstream failing:

| Request to | Live attempts | Flat |
|---|---|---|
| `deepseek-v4-flash` | 32 (8 paid, 24 free-tier) | 6 |
| `gemini-flash` | 22 | 5 |
| `lumen/free` pool | 16 | 10 |

```yaml
# Merge into litellm_config.yaml; other router_settings stay.
model_list:
  - model_name: lumen/terminal          # api_base from nun1-qwen25coder7b
    litellm_params: &term {model: ollama_chat/qwen2.5-coder:7b, order: 1, timeout: 60, num_retries: 0, max_parallel_requests: 1, num_ctx: 16384}
    model_info: {max_input_tokens: 14336}
  - model_name: lumen/terminal          # api_base from lumen-qwen25coder7b
    litellm_params: {<<: *term, order: 2, timeout: 120}
    model_info: {max_input_tokens: 14336}
router_settings:
  num_retries: 0
  fallbacks:
    - deepseek-v4-flash: &flash [openrouter-deepseek-flash, groq-gpt-oss-120b, lumen/terminal]
    - deepseek-chat: *flash
    - gpt-3.5-turbo: *flash
    - messenger-chat: *flash
    - deepseek-v4-pro: &pro [openrouter-deepseek-pro, groq-gpt-oss-120b, lumen/terminal]
    - messenger-re: *pro
    - lumen/best: *pro
    - gemini-flash: [groq-gpt-oss-120b, lumen/terminal]
    - lumen/free: [or-free-nemotron-ultra, groq-qwen3.8-27b, or-free-router, lumen/terminal]
    - lumen/judge: [lumen-local-judge]
```

- **`lumen/terminal` has no list.** If both local deployments fail, the caller gets an error. That is the intended end state.
- **Callers use `lumen/free`, not raw `groq-*` names**, which get no fallback in this graph.
- **`num_ctx` is explicit** because the existing local entries omit it, and Ollama by default truncates long prompts silently.
- **`lumen/code` keeps no fallback.** Verify gates must fail closed, so log `x-litellm-attempted-fallbacks` and reject non-zero where quality matters.
- **The terminal rung can be flooded.** In wq#2065, four chains cascaded onto one two-slot box. Section 4's admission step protects it.

**Change the gate first.** The D2 recipe lets free fall only to free, so the merge tool would refuse this graph. Set `free` to `may_fall_to: [free, local]`, update the matching check, and close the two config gaps. Local stays local-only.

### 3.3 Test suite

```python
import asyncio, ipaddress, itertools, os, urllib.parse, yaml, pytest
import litellm
from litellm import Router

CFG = yaml.safe_load(open(os.environ["LITELLM_CONFIG"]))
RS, LS = CFG.get("router_settings") or {}, CFG.get("litellm_settings") or {}
litellm.drop_params = LS.get("drop_params", False)
KINDS = ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks")
ALLOWED = {"local": {"local"}, "free": {"free", "local"}, "paid": {"paid", "free", "local"}}
TAILNET = ipaddress.ip_network("100.64.0.0/10")

def cost_class(d):                        # derived from the entry; anything unproven is paid
    p, info = d["litellm_params"], d.get("model_info") or {}
    try:
        ip = ipaddress.ip_address(urllib.parse.urlparse(p.get("api_base") or "").hostname or "")
        if ip.is_private or ip in TAILNET: return "local"
    except ValueError: pass
    cost = [p.get(k, info.get(k)) for k in ("input_cost_per_token", "output_cost_per_token")]
    return "free" if all(c is not None and float(c) == 0 for c in cost) else "paid"

GROUPS = {}
for d in CFG["model_list"]: GROUPS.setdefault(d["model_name"], set()).add(cost_class(d))
ALIAS = {k: v if isinstance(v, str) else v["model"] for k, v in (RS.get("model_group_alias") or {}).items()}
LISTS = [(src, [t["model"] if isinstance(t, dict) else t for t in ts])
         for s, k in itertools.product((RS, LS), KINDS) for row in s.get(k) or [] for src, ts in row.items()]
def cls(name): return max(GROUPS.get(ALIAS.get(name, name), {"paid"}), key=["local", "free", "paid"].index)

def test_names_keep_their_promise():      # catches an alias repointed to a paid model
    assert cls("lumen/free") == "free" and cls("lumen/terminal") == "local"

def test_no_catch_all():                  # "*" applies to local groups too
    assert not (RS.get("default_fallbacks") or LS.get("default_fallbacks") or "*" in dict(LISTS))

def test_groups_are_single_class():       # a paid deployment under a local name gets load-balanced
    assert not {g: c for g, c in GROUPS.items() if len(c) > 1}

def test_every_edge_stays_in_policy():
    assert not [(s, t) for s, ts in LISTS for t in ts if cls(t) not in ALLOWED[cls(s)]]

def test_no_chain_reaches_anthropic():    # paid -> paid is legal, paid -> Anthropic API is not
    banned = {d["model_name"] for d in CFG["model_list"] if d["litellm_params"]["model"].startswith("anthropic/")}
    assert not banned & {ALIAS.get(t, t) for _, ts in LISTS for t in ts}

def test_lists_are_flat_and_end_local():  # a target with its own list multiplies attempts
    for src, ts in LISTS:
        assert cls(ts[-1]) == "local" and not set(dict(LISTS)) & set(ts), (src, ts)

@pytest.mark.parametrize("group", sorted(g for g in GROUPS if cls(g) != "paid"))
def test_runtime_never_dials_paid(group, monkeypatch):
    dialed = []
    async def down(*a, **k):
        dialed.append(k["metadata"]["model_group"]); raise RuntimeError("down")
    monkeypatch.setattr("litellm.acompletion", down)
    router = Router(model_list=CFG["model_list"], **{**RS, "num_retries": 0, "retry_after": 0})
    with pytest.raises(Exception):
        asyncio.run(router.acompletion(model=group, messages=[{"role": "user", "content": "x"}]))
    assert dialed and all(cls(m) != "paid" for m in dialed), dialed
```

**Results.** Merged into a credential-free copy of the live config, the proposed graph passes all 30 tests on 1.83.10 and 1.115.1. The live graph passes every spill test and fails two: chains do not end locally, and `lumen/terminal` does not exist yet. Ten deliberately bad edits were each caught.

**What it cannot prove:**

- **Request-body overrides.** Give every free- or local-only key `metadata: {disable_fallbacks: true}`. The proxy applies it over the request, and no fallback ran with it set. It also disables config fallbacks and `order` failover for that key.
- **Database overrides.** Admin endpoints can persist fallback edits outside the YAML. After each restart, run the suite on settings read back from the gateway.
- **Price truth.** "Free" is a declared zero. Alert on any billed spend in a free group.

## 4. Quota-aware routing

Fallback reacts after a request is spent. Quota must be decided before dispatch, in a small admission step ahead of LiteLLM.

| Pool | Binding limit | Role | When exhausted |
|---|---|---|---|
| Local Ollama | One request per deployment | Bulk and private work; terminal rung | Queue, then error |
| Groq free | Read as 10/min and 100/day per model on 2026-12-22 [11]; live config assumes 30/min, fleet record 1,000/day | Short, fast calls | Skip until reset |
| OpenRouter `:free` | 20/min, 1,000/day after a $10 credit purchase, shared across models [8] | Batch overflow | Skip until 00:00 UTC |
| DeepSeek | Account concurrency 2,500 flash, 500 pro [9]; prepaid balance | Paid primary, opt-in | OpenRouter, free, local |
| OpenRouter paid | Credit balance | DeepSeek backup only | Free, local |
| Qwen Cloud | Time-limited free tokens, then automatic billing unless "Free Quota Only" is on [10] | Not wired | Hard stop |
| Subscription CLIs | Five-hour and weekly plan windows [14] | Agent work via the foreman dispatcher | Wait; never an API |

**Check Groq first.** If the December cut applies to this account, the fleet's daily figure is ten times too high. The `x-ratelimit-limit-requests` header on one response settles it.

Amplification matters here: at worst, one failed DeepSeek call makes 16 OpenRouter `:free` requests, so 63 failures use up the day. In the flat graph it makes none.

**Admission algorithm**

1. **Classify.** The caller declares privacy, spend and deadline. Missing values mean local-only and free.
2. **Filter** out pools that violate either flag. Load never relaxes this.
3. **Reserve.** Keep per-pool counters in the existing Redis: requests and tokens by minute and UTC day, plus in-flight. Reserve the chain's worst-case attempts, then release what is unused.
4. **Score.** Prefer the pool with the most daily quota left relative to the time left in the day.
5. **Dispatch** to one group, with a deadline that covers the whole chain.
6. **Learn.** On 429, close the pool until `Retry-After` or the daily reset. On 402 or a quota 403, close it and alert.
7. **Reconcile** hourly against provider-reported usage.

Batch work stops at 80% of each free pool; the rest is for interactive callers. If Redis is down, admit local work only.

**Boundaries that are not routing decisions**

- **Qwen Cloud counts as paid**, whatever its listed price. Its spend stop is a console switch, off by default, that can lag [10], and no config test can see it. Re-add it only as an opt-in paid group with a budget cap.
- **Subscription CLIs are not a rung.** No chain enters or leaves them. Start workers without `ANTHROPIC_API_KEY`: with a key set, usage bills to the API instead of the plan [14].
- **Anthropic API groups** (`anthropic/*`, `lumen/claude-*`) stay reachable by name, but no chain may target them. Allow them only on the key that spends included plan credit.

## 5. Rollout and acceptance

| Step | Gate | Rollback |
|---|---|---|
| 1. Extend the gate; add the suite to CI | Staged config passes; bad edits fail | Revert the PR |
| 2. Confirm Groq limits; correct `rpm` | Header matches config | Restore the backup |
| 3. Apply the flat graph | Suite passes on read-back settings; a forced failure ends on `lumen/terminal` | Restore the backup, restart LiteLLM |
| 4. Stage the bridge on a spare port | Tests A–D with Desktop Commander as the child | Delete the staged units |
| 5. Cut Horus over, attended | Tests A–E | Stop the new units, start `dc-gateway` |
| 6. Add a tunnel replica | Test E with either node stopped | Remove the replica |
| 7. Admission: log only, then enforce | One week without a free-pool overrun | Bypass flag |

- **A. Framing:** 40 s call, first byte under 1 s, heartbeat every 15 s.
- **B. Restart under load:** zero failures, in-flight call completes.
- **C. Frozen child:** service resumes within `WatchdogSec` plus start time.
- **D. Shared child:** twenty calls, one PID.
- **E. Tunnel:** a 180 s silent call returns 200 through Cloudflare.

Steps 1–3 leave Commander alone and can go first.

**Not verified:** Desktop Commander under mcp-proxy 0.15.4 or FastMCP 4; heartbeat delivery through Cloudflare; this account's Groq limit; claude.ai's connector timeout.

## Sources

Read 2026-12-28; some were stored copies up to two months old.

1. https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
2. https://modelcontextprotocol.io/specification/2026-07-28/changelog
3. https://developers.cloudflare.com/fundamentals/reference/connection-limits/
4. https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-5xx-errors/error-524
5. https://developers.cloudflare.com/workers/about/limits/
6. https://code.claude.com/docs/en/mcp
7. https://tailscale.com/docs/features/tailscale-funnel
8. https://openrouter.ai/docs/api_reference/limits
9. https://api-docs.deepseek.com/quick_start/rate_limit
10. https://www.alibabacloud.com/help/en/model-studio/new-free-quota
11. https://truto.one/tools/api-rate-limits/groq/ (third-party reading of Groq's docs)
12. https://gofastmcp.com/python-sdk/fastmcp-server-event_store
13. https://github.com/sparfenyuk/mcp-proxy/releases/tag/v0.14.0
14. https://support.claude.com/en/articles/11145838

Fleet records: wq#1588, wq#2065, wq#3264, wq#5347; episode M-173794586400.
