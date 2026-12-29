# Self-hosted chat frontends: LibreChat vs Open WebUI vs LobeHub vs LiteLLM Chat

Date: 2026-12-29. Status: research plus sandbox tests. Nothing is deployed on Lumen.
Companion files: [`chat_frontends/`](chat_frontends/) (Quadlet units, installer, exporter, cost script).

## Verdict

1. **Deploy LibreChat v0.8.9**, tailnet-only, behind LiteLLM with a scoped key. It has the widest MCP support, has artifacts, is MIT licensed, and imports Claude, ChatGPT and Grok history.
2. **Keep Claude Max.** A frontend cannot use the subscription, and your chat volume at Claude API rates would cost far more than $100.
3. **Realistic saving: about $105–147/month** (drop ChatGPT Pro, Gemini AI Pro, Grok/X Premium). Not $250.
4. **Runner-up: Open WebUI**, if native Postgres storage and lower memory matter more than MCP breadth.

Two things block deployment:

| Blocker | Detail |
|---|---|
| MongoDB vs kernel 7.0 | Lumen runs Ubuntu 26.04 (kernel 7.0). MongoDB 8.0+ has a [documented crash on 6.19+](https://jira.mongodb.org/browse/SERVER-121912), and LibreChat's compose file pins 8.0.20. The units here pin **mongo:7.0**. |
| nun1 truncates silently | nun1 served `qwen3:8b` with a 4,096-token context. A 37,000-character prompt was cut to 2,050 tokens and the model never saw the start. Set `num_ctx` in LiteLLM before using nun1 for chat. |

### Premises that changed

- The Mac Pros (isis, hathor, nephthys) are retired. Local inference means nun1 (BC-250, 16 GB) or CPU-only Lumen.
- Podman is not installed on Lumen (apt candidate 5.7.0). Linger and subuid/subgid are already set.
- There is no Postgres or git chat archive today. The pipeline below creates the archive.

## 1. Feature and architecture matrix

Versions examined: LibreChat v0.8.9, Open WebUI v0.14.3, LobeHub (LobeChat) v2.3.12, LiteLLM v1.115.1. LibreChat and Open WebUI were run and measured. LobeHub was assessed from source only. LiteLLM Chat was assessed from docs and its database migration.

| | LibreChat | Open WebUI | LobeHub | LiteLLM Chat |
|---|---|---|---|---|
| License | MIT | Own license, branding clause | Community license (Apache 2.0 plus commercial limits) | MIT |
| Chat store | MongoDB | Postgres or SQLite | Postgres (ParadeDB) | Gateway's Postgres |
| MCP Streamable HTTP | Yes | Yes | Yes | Yes (gateway MCP) |
| MCP stdio | Yes | No (needs `mcpo` proxy) | Desktop app only | Via gateway |
| MCP SSE / WebSocket | Both | Neither found | Not checked | SSE (gateway) |
| MCP OAuth | Yes | OAuth 2.1 | Not checked | Yes |
| Prompt presets | Presets, prompt library, agents | Workspace prompts and models | Agents | None documented |
| Artifacts / canvas | Yes | Yes | Yes | None documented |
| Images and PDF | Uploads; document search needs `rag_api` | Built-in extraction and vision | Uploads and knowledge base | None documented |
| RAG / vector | `rag_api` + pgvector (extra containers) | Built in; Chroma by default, pgvector optional | ParadeDB | None documented |
| Multi-model routing | Delegate to LiteLLM | Delegate to LiteLLM | Delegate to LiteLLM | Native |
| Auth | Local, OIDC, SAML, social | Local, OIDC, LDAP, trusted header | Better Auth, has a Cloudflare Zero Trust provider | Dashboard login |
| Idle RAM (measured) | 380–500 MiB app + 150–290 MiB Mongo | 277 MiB (remote embeddings) or about 600 MiB (local) + 80 MiB Postgres | Not measured; 6+ services | No new containers |
| RAG sidecar RAM | rag_api 158 MiB + pgvector about 80 MiB | Included above | Not measured | n/a |
| Image size | 4.5 GB (+2.4 GB RAG) | 6.2 GB | Not pulled | n/a |
| Export | Per chat: md, text, JSON, CSV, image. No bulk route found | Per chat: JSON, txt, PDF. Bulk API | Share as text or image | None documented |
| Import | ChatGPT, Claude, Grok, LibreChat | ChatGPT, own JSON | Not checked | None documented |

Lumen had 41 GB RAM available, so memory does not decide this. MCP reach and data handling do.

### LibreChat: what to watch

- **Claude import is lossy.** In testing, `text` and `thinking` blocks survived; `tool_use` and `tool_result` blocks were dropped. Much of your history is tool traffic, so keep the original export JSON as the canonical record.
- Imported Claude chats are tagged with the `anthropic` endpoint, which this blueprint does not configure. Pick a Lumen model to continue one.
- Native assistant replies are stored in `content[]` with `text` empty. An exporter that reads `text` archives blanks.
- Past MCP flaws were serious: [stdio command execution](https://nvd.nist.gov/vuln/detail/CVE-2026-22252) (fixed in 0.8.2-rc2) and [server secret exfiltration](https://cveawg.mitre.org/api/cve/CVE-2026-32625) (fixed in 0.8.4-rc1). The pinned version is past both.

### Open WebUI: what to watch

- **Message history is no longer in `chat.chat`.** It is in the `chat_message` table. Scripts that walk the JSON blob export nothing.
- **Environment variables only seed the database.** A second container with different settings ignored them in testing. Set `ENABLE_PERSISTENT_CONFIG=False`.
- It has had a [run of access-control CVEs](https://labs.cloudsecurityalliance.org/wp-content/uploads/2026/07/CSA_research_note_open_webui_access_control_cves_20260710-csa-styled.pdf) and a [critical path traversal](https://www.rescana.com/post/open-webui-cve-2026-154786-terminal-preview-proxy-path-traversal-rce-upgrade-now) fixed in 0.13.5. Patch often.

### LobeHub

Skip. The deploy compose brings ParadeDB, Redis, object storage, a search service and a gateway. Stdio MCP is limited to the desktop app. That is too much to maintain for one user.

### LiteLLM Chat

The LiteLLM Proxy UI is now more than a playground: [LiteLLM Chat](https://docs.litellm.ai/docs/proxy/deploy/chat) (1.114.0+) stores conversations in Postgres, and its [announcement](https://docs.litellm.ai/blog/self-hosting-chatgpt-2026) lists MCP tools under per-key permissions. The older page at `/ui/chat` keeps history in the browser only. File uploads, artifacts and export are not documented. It ships with the gateway at no extra cost, so use it as a fallback. The exporter already reads its tables.

## 2. Cost model

### Your actual volume

Source: a claude.ai data export. Claude Code usage is **not** included.

Method: tokens are characters divided by 4. Each assistant turn and each tool result counts as one API request that resends history, capped at 600,000 characters. I added an **assumed** 15,000 tokens per request for system prompt and tool schemas.

| | Heavy (Aug–Oct mean) | Light (November pace) |
|---|---|---|
| Requests per month | 26,100 | 12,500 |
| Input tokens | 2.45 B | 1.40 B |
| Output tokens | 2.3 M | 1.3 M |
| Mean input per request | 94 k | 112 k |

This is agentic use with tool loops. Input is about 1,000 times output, so **input price and cache hit rate decide the bill**.

### Monthly API cost by model and cache hit rate

Formula: `tokens_in × (hit × cached_price + (1 − hit) × miss_price) + tokens_out × output_price`.

Heavy month:

| Model | 95% hit | 70% hit | No cache |
|---|---|---|---|
| DeepSeek direct, V4.1 Flash | $34 | $147 | $465 |
| OpenRouter, DeepSeek V4.1 Flash | $51 | $72 | $130 |
| OpenRouter, GLM 5.3 Flash | $47 | $86 | $195 |
| OpenRouter, Qwen4 35B | $52 | $52 | $52 |
| DeepSeek direct, V4 Pro | $172 | $665 | $2,046 |
| OpenRouter, Qwen4 Max | $417 | $1,524 | $3,701 |
| Reference: Claude Sonnet 5.6 API | $563 | $2,036 | $4,933 |

Light month: Flash direct $19 / $84 / $266. OpenRouter Flash $29 / $41 / $74.

Prices:

- [DeepSeek direct](https://api-docs.deepseek.com/quick_start/pricing), off-peak per million (miss / cached / output): Flash $0.15 / $0.003 / $0.60; Pro $0.66 / $0.022 / $1.98. Peak is double.
- Peak is 01:00–04:00 and 06:00–10:00 UTC, Monday–Friday: Sunday–Thursday evenings, 17:00–20:00 and 22:00–02:00 PST. **26% of your heavy-month input landed in peak.** The figures include that.
- OpenRouter prices come from its [models API](https://openrouter.ai/api/v1/models) on 2026-12-28, plus the [5.5% credit fee](https://openrouter.ai/docs/faq). They are the listed price; the provider that serves a request can differ. No cache discount was listed for Qwen4 35B.
- The Claude reference uses $2 input, $2.50 cache write, $0.10 cache read, $10 output, as listed by OpenRouter.

### Subscription bundle and scenarios

Reference bundle, list prices per month: Claude Max $100, ChatGPT Pro $100, Google AI Pro $19.99, X Premium $30 ([comparison](https://costgoat.com/compare/ai-subscriptions), [Claude tiers](https://aionx.co/ai-comparisons/chatgpt-vs-claude-vs-gemini-vs-grok-2026/)). Total **$249.99**.

| Scenario | Subscriptions | API | Total | Saving |
|---|---|---|---|---|
| Full bundle | $250 | $0 | $250 | — |
| **Recommended:** Max + LibreChat | $100 | $3–44 | $103–144 | $106–147 |
| Max + ChatGPT Plus + LibreChat | $120 | $3–44 | $123–164 | $86–127 |
| Cancel everything, all chat on Flash | $0 | $34–147 | $34–147 | Not viable |

The $3–44 range assumes 10–30% of your heavy claude.ai volume moves to Flash at 95–70% cache hit. **I have no usage data for ChatGPT, Gemini or Grok**, so that share is an estimate. Set a $30 budget on the key (the installer does) and watch a month.

"Cancel everything" fails because Claude Max also powers Claude Code across the fleet. Before cancelling: Google AI Pro includes 5 TB of storage, and ChatGPT Pro includes Codex. Check you do not rely on either.

Subscriptions cannot be routed into LibreChat. Anthropic [forbids third-party use of subscription logins](https://www.theregister.com/2026/02/20/anthropic_clarifies_ban_third_party_claude_access).

### Keeping the cache hit rate high

- Keep the system prompt stable. No timestamps or random IDs near the top.
- Do not toggle MCP servers in the middle of a chat; the tool list is part of the prefix.
- Stick to one provider per chat. Fallback to another provider starts cold.
- Retrieval that inserts text near the start of the prompt breaks the prefix.
- Start a new chat when the topic changes. A 94k-token history is paid on every tool call.

### Local Ollama: privacy, not savings

nun1 draws about 31 W idle and 160 W under load (APU package power). At $0.37–0.52/kWh and 25.6 tokens/s, the extra electricity is about **$0.51–0.73 per million output tokens**, before power-supply losses. DeepSeek Flash is $0.60 off-peak and $1.20 peak. There is little to save.

Capacity is the harder limit. nun1 processed prompts at about 468 tokens/s in a short test, so a cold 94k-token prompt takes over three minutes. Use local models for private, short or offline work: titles, summaries, classification, embeddings (`lumen-embed`). I did not test tool-calling quality on the 8–14B models; do that before trusting them with MCP.

### Qwen

Use Qwen through OpenRouter first. There is no Qwen Cloud entry in your LiteLLM config. If you add a direct key, set `api_base: https://dashscope-intl.aliyuncs.com/compatible-mode/v1`, because LiteLLM's default DashScope base is the China endpoint.

## 3. Deployment blueprint (rootless Podman + Quadlet)

```
browser (tailnet) → tailscale serve :8443 → 127.0.0.1:3080 librechat
                                              ├─ chat-mongo  (private network, no published port)
                                              └─ tailnet IP :4000  LiteLLM (scoped key)
                                                    ├─ DeepSeek / OpenRouter
                                                    └─ nun1 Ollama
```

No Anthropic key exists in any container. The LiteLLM key has an explicit model allowlist with no `anthropic/*` and no `lumen/claude-*`. The current fallback chains do not route into Anthropic (reviewed 2026-12-28).

Units and config are in [`chat_frontends/`](chat_frontends/): `quadlet/` (network, volumes, two containers, images pinned by digest), `librechat.yaml`, `key_request.json`, `install.sh`, `systemd/` (archive timer).

### Step 0: confirm the gateway version

`/health/readiness` must report 1.114.1 or later, for the [December 2026 security fixes](https://corgea.com/research/litellm-proxy-content-type-bypass-admin-takeover-december-2026) and the persistent Chat. The installer refuses to mint a key below that. A gateway upgrade needs a database dump and is not part of this blueprint.

### Step 1: check backups, install Podman

```bash
ssh lumen@lumen-1 '/home/lumen/bin/backup-status'
ssh -t lumen@lumen-1 'sudo apt-get update && sudo apt-get install -y podman passt && podman --version && docker ps --format "{{.Names}}"'
```

Confirm `litellm` and `lumen-pgvector` are still listed.

### Step 2: install config, key and units

```bash
ssh lumen@lumen-1 'bash /home/lumen/foreman/research/chat_frontends/install.sh'
```

The installer looks up the tailnet IP and name itself. It writes secrets to `~/.config/librechat/librechat.env` (mode 600) without putting them on a command line, mints the scoped key, creates the `chat_archive` database and git repo, and starts nothing.

### Step 3: prove a container can reach LiteLLM

```bash
ssh lumen@lumen-1 'podman network create --ignore chat && podman run --rm --network chat docker.io/library/alpine wget -qO- -T 5 http://$(tailscale ip -4 | head -1):4000/health/liveliness'
```

Expect `"I'm alive!"`. This is the one path I could not test (Podman 5.7 rootless on Lumen). If it fails, try `http://172.17.0.1:4000`, then set `LITELLM_BASE_URL` in `librechat.env`.

### Step 4: start and publish on the tailnet

```bash
ssh lumen@lumen-1 'systemctl --user start librechat.service && sleep 60 && curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:3080/health'
ssh -t lumen@lumen-1 'sudo tailscale serve --bg --https=8443 http://127.0.0.1:3080 && tailscale serve status'
```

Open the `https` address that `tailscale serve status` printed, register your account, then close registration:

```bash
ssh lumen@lumen-1 'sed -i "s/^ALLOW_REGISTRATION=true/ALLOW_REGISTRATION=false/" /home/lumen/.config/librechat/librechat.env && systemctl --user restart librechat.service'
```

### Step 5: prove Anthropic is unreachable

```bash
ssh lumen@lumen-1 'bash -s' <<'EOF'
K=$(sed -n "s/^LITELLM_CHAT_KEY=//p" /home/lumen/.config/librechat/librechat.env)
for m in lumen/claude-haiku anthropic/claude-sonnet-5-6; do
  printf "Authorization: Bearer %s" "$K" | curl -s -o /dev/null -w "$m %{http_code}\n" -H @- -H "Content-Type: application/json" \
    -d "{\"model\":\"$m\",\"max_tokens\":1,\"messages\":[{\"role\":\"user\",\"content\":\"x\"}]}" http://127.0.0.1:4000/v1/chat/completions
done
EOF
```

Both must return 401 or 403. A 200 or a provider error means the allowlist is wrong: stop LibreChat.

### nun1 context fix (LiteLLM config)

Add to each `nun1-*` entry under `litellm_params`, then restart the gateway in a maintenance window:

```yaml
      num_ctx: 8192
```

The config already uses 8192 on one entry. I have not tested what each model fits in 16 GB at larger values.

### Auth and Zero Trust

Stay tailnet-only. If you want a public hostname later, create the Cloudflare Access app and confirm it is enforced **before** adding the tunnel route. LibreChat would use Cloudflare Access as an OIDC provider. Open WebUI can trust the `Cf-Access-Authenticated-User-Email` header, which is safe only if nothing can reach its port without passing Access.

### MCP

The blueprint configures no MCP servers. A shell-capable server would let a third-party model run commands, and its tool output, including any secret it prints, would go to the model provider. That is your call. To add one, put an `mcpServers` entry of type `streamable-http` in `librechat.yaml`; **you supply the URL**.

### Optional RAG

Copy `quadlet-rag/*` to `~/.config/containers/systemd/`, create `~/.config/librechat/rag.env`, and add `RAG_API_URL=http://chat-rag:8000` to `librechat.env`. These units pass the Quadlet dry run but were not exercised end to end.

### Open WebUI alternative

`quadlet-openwebui/` uses the same port and network, so run one frontend at a time or change the port. You must create `owui.env` and `owui-db.env` (keys listed in the unit comments) and a scoped LiteLLM key. `install.sh` does not do this.

### Rollback

```bash
ssh -t lumen@lumen-1 'systemctl --user disable --now chat-archive.timer; systemctl --user stop librechat chat-mongo; sudo tailscale serve --https=8443 off; rm /home/lumen/.config/containers/systemd/librechat.container /home/lumen/.config/containers/systemd/chat*; systemctl --user daemon-reload'
ssh lumen@lumen-1 'bash -s' <<'EOF'
M=$(sed -n "s/^LITELLM_MASTER_KEY=//p" /home/lumen/agent/.env | tr -d "\"'")
printf "Authorization: Bearer %s" "$M" | curl -s -o /dev/null -w "%{http_code}\n" -H @- -H "Content-Type: application/json" -d '{"key_aliases":["librechat-chat"]}' http://127.0.0.1:4000/key/delete
EOF
```

Data volumes are kept.

## 4. Chat export into Postgres and git

```
chat-mongo ─┐
Open WebUI ─┼─→ chat-archive (mask) ─→ lumen-pgvector / chat_archive
LiteLLM ────┘                       └→ ~/chat-archive (Markdown, git)
```

[`chat_frontends/chat_archive.py`](chat_frontends/chat_archive.py):

- Reads through `podman exec` / `docker exec`, so no database password appears anywhere.
- Masks titles, content and tool blocks with the patterns in `foreman/bin/chat-export`. If that file cannot load, it writes nothing.
- Upserts into `chat_conversation` and `chat_message` (source, IDs, role, model, text, blocks as JSONB, token counts).
- Writes `<source>/<YYYY-MM>/<date>-<id>.md`, commits only on change.
- Never propagates deletions. LibreChat temporary chats are skipped.

First run, then every 30 minutes:

```bash
ssh lumen@lumen-1 '/home/lumen/bin/chat-archive librechat && systemctl --user enable --now chat-archive.timer'
```

Raw database backup, which is what you restore from (the archive is for search and reading):

```bash
ssh lumen@lumen-1 'mkdir -p /data/lumen/backups && podman exec chat-mongo mongodump --db LibreChat --archive --gzip > /data/lumen/backups/librechat-$(date +%F).archive.gz'
```

Add that path and `~/chat-archive` to your restic set.

**GitHub push is off by default.** Masking matches patterns, so it can miss a secret. To push, create a private repo, add it as `origin` in `~/chat-archive` (**you supply the URL**), and set `CHAT_PUSH=1` in the service.

### Existing history

Do not rely on LibreChat import as the archive of your claude.ai history, because it drops tool blocks. Keep the export JSON, back it up, and import into LibreChat only the chats you want to continue.

## 5. What was tested

Sandbox: x86, Docker, kernel 6.18, mock OpenAI-compatible gateway.

| Tested | Result |
|---|---|
| LibreChat 0.8.9 chat on MongoDB 7.0 and 8.0.20; Claude import | Works; tool blocks dropped |
| LibreChat with this `librechat.yaml` | Boots, chats |
| Open WebUI 0.14.3 chat on Postgres | Works |
| Exporter: LibreChat, Open WebUI, rerun | Correct and idempotent; planted fake key redacted |
| Exporter: LiteLLM tables (real migration, sample rows) | Reads correctly |
| `install.sh` against mock gateway | Works, reruns safely, refuses an older version |
| Quadlet units (Podman 4.9.3 generator) | All generate cleanly |
| On Lumen: mongo 8.0.20 and 7.0 throwaway containers | Both ran about 5 minutes under load; removed afterwards |

**Not tested:** rootless networking on Lumen's Podman 5.7, `tailscale serve`, key minting against the real gateway, RAG upload, LiteLLM Chat UI itself, LobeHub.

The short MongoDB 8.0.20 run did not crash. That is not enough to override the upstream report, so the pin stays at 7.0.
