# wq#5240: OpenAI desktop superapp (ChatGPT + Codex + Atlas) fleet evaluation

Date: 2026-12-13 (Pacific). Every external fact below was fetched on that date; the URL sits next to it.
Facts with no URL are marked UNVERIFIED or unknown.

## Verdict

Do not put the ChatGPT desktop app in the dispatch cascade, and do not plan to burn the subscriber API
credits through it.

- OpenAI's own credit guide rules it out: "Codex usage through API keys is not supported by this
  benefit. These API credits also don't increase your ChatGPT or signed-in Codex usage limits."
  (https://developers.openai.com/api/docs/guides/chatgpt-api-credits)
- There is no `codex_subscription` harness to replace. The string appears nowhere in foreman,
  work-queue, bin, minerva or agent. The cascade's runtimes are `("claude", "aider", "sdk")`
  (`harness/fworker.py:4028`).
- The app is worth installing as an operator tool on Thor and Maksoor. It already runs on Linux.

The credits are spendable on the Responses API with built-in web search, which is a LiteLLM route and
has nothing to do with the desktop app. See "API credits" below.

## The ticket's premises against the evidence

| Ticket says | Evidence |
|---|---|
| XDA/WSJ confirmed the merger on 2026-11-21, "now entering rollout" | The merger shipped 2026-07-09: "Starting today, the Codex app is merging with the new ChatGPT desktop app" (https://openai.com/index/chatgpt-for-your-most-ambitious-work/). The WSJ, CNBC and XDA stories are dated 2026-03-19/20 (search-result dates, pages not read). |
| Source: x.com/xdadevelopers/status/2123536914263183782 | That post is about replacing Sonarr, Radarr and Lidarr with a Claude-built app. It does not mention OpenAI. |
| Atlas folds into the superapp | The standalone Atlas browser is being sunset; the desktop app gets a built-in browser and the Chrome extension gets a ChatGPT sidebar (same OpenAI page). XDA reports Atlas stopped working in August 2026 (https://www.xda-developers.com/openai-killing-atlas-pushed-me-to-local-ai-browser-setup/, secondary source). |
| Mac-first, Linux support to be tracked | Launch was Mac and Windows (OpenAI page above). A Linux preview has existed since 2026-08-11 (https://community.openai.com/t/codex-in-chatgpt-desktop-app-for-linux-is-now-in-preview/1390027). |
| The superapp may replace the `codex_subscription` harness | No such harness exists in the cascade (see Verdict). |
| It may be the best way to burn the API credits | Excluded by the credit terms (see Verdict). |

## TRACK items

### Release date

Shipped 2026-07-09 for Mac and Windows, with Chat, Work and Codex on every plan including Free. An
existing Codex app updates in place into the ChatGPT desktop app
(https://openai.com/index/chatgpt-for-your-most-ambitious-work/).

### Linux support

Preview, per https://learn.chatgpt.com/docs/linux/linux-app:

- Supported: Ubuntu 24.04 LTS and 26.04 LTS, Debian 13, Fedora 43 and 44, Arch. x64 and ARM64.
- Install: `.deb` via `sudo apt install ./chatgpt_amd64.deb`. The package adds a signed OpenAI apt
  repository, so later updates arrive through apt.
- "Computer Use is available on macOS and Windows but not yet in the Linux preview."
- Native Wayland is experimental; the app uses XWayland when available.
- "Other Linux distributions may work but aren't formally supported."
- Whether the built-in browser works in the Linux preview: unknown. The Linux page only points to the
  Chrome extension for browser integration (searched: "ChatGPT desktop app Linux preview limitations
  browser computer use headless codex exec").

Fleet nodes against that list (`lumen_state.py current`, 2026-12-13):

| Node | OS in state | Status |
|---|---|---|
| Thor | Xubuntu 26.04 | Ubuntu 26.04 base. The Xfce flavor is not named in the docs. |
| Maksoor | Ubuntu 26.04.1 LTS | Supported. |
| Set | Ubuntu 26.10 | Not on the list. `set.desktop_apps` has listed `chatgpt` since 2026-11-24; which package that is was not probed. |
| Lumen | headless | Not applicable. This is a GUI app. |

### API credit compatibility

Not compatible with Codex on any surface, signed in or by API key (quote in Verdict).

### Does Codex inside the app bill the subscription or the API?

It depends on the sign-in, and the app accepts both:

- "Sign in with ChatGPT for subscription access. Sign in with an API key for usage-based access. The
  ChatGPT desktop app, Codex CLI, and IDE extension support both sign-in methods for local work. Codex
  cloud requires signing in with ChatGPT." (https://learn.chatgpt.com/docs/auth)
- "API-key sessions use separate API pricing, not your ChatGPT allowance."
  (https://learn.chatgpt.com/docs/pricing)

So ChatGPT sign-in draws the Pro plan's allowance, and an API key bills API rates that the free grant
does not cover. Keep every fleet Codex surface on ChatGPT sign-in. An API-key login is real
pay-per-token spend, which standing rule 14 puts behind approval.

## API credits

From https://developers.openai.com/api/docs/guides/chatgpt-api-credits:

- Amount: Pro $100 tier gets $100 a month, $200 tier $200, $500 tier $500. The fleet is on Pro since
  2026-11-26 (`openai_subscription.plan`), but the stored value has its dollar figures mangled
  ("Pro 00/mo"), so the tier and the grant size are unknown.
- Claim: once, in ChatGPT Settings → Billing, by the subscription owner. The subscription must be paid
  and at least seven days old, and the ChatGPT and API accounts must share an email. The first grant is
  prorated. Whether Frank has claimed it: unknown.
- Expiry: end of each billing cycle, no rollover.
- Covers: Responses API, Agents API (including hosted sandbox charges), Decisions API, Realtime,
  Images, and built-in tools such as web search, file search and Code Interpreter.
- Exhaustion: with no purchased credits on the organization, requests fail with HTTP 429
  `credit_balance_exhausted`. "No API payment method required."

The 429 is a free spend cap. If the linked organization has no payment method and no Auto Recharge, the
grant cannot turn into a bill, which keeps the route inside standing rule 14 without a separate budget
guard.

For research tickets, the Responses API with built-in web search gives live web context with no copy
and paste, which is what relevance point 2 wanted from the superapp. It runs headless on Lumen behind
the LiteLLM gateway.

## The ticket's four relevance points

1. One install instead of three on Thor. Already true upstream: the Codex app became the ChatGPT app
   and Atlas is gone. What is installed on Thor today was not checked (UNVERIFIED). Linux gets no
   Computer Use yet.
2. Shared browser, chat and code state for research tickets. Research tickets dispatch headless and
   this is a GUI. The documented automation surface is the CLI's `codex exec`
   (https://learn.chatgpt.com/docs/codex/cli), a separate binary from the desktop app. Whether desktop
   memory or browser state is reachable from the CLI: unknown (not searched beyond the pages cited).
3. Competes with CCC. Yes: Chat, Work (an agent that runs for hours across apps and files), Codex and
   a built-in browser in one shell, free tier included. Useful as a reference for CCC. It changes
   nothing in the fleet today.
4. Best harness for the API credits. No. See Verdict.

## Recommended actions

1. Frank: claim the API credit benefit in ChatGPT Settings → Billing if not already done, and leave
   the linked API organization without a payment method. Filed as physical task wq#5522.
2. After the claim: add an OpenAI Responses route with web search to LiteLLM for the research lane,
   keyed to the linked organization, treating 429 `credit_balance_exhausted` as "rung exhausted, fall
   through". The grant expires monthly, so spend it first each cycle. Not filed: it needs the claim and
   the grant size first.
3. Install the Linux preview on Maksoor (supported) and on Thor when Frank wants it. Thor is his
   machine and an install there is his call.
4. Correct `openai_subscription.plan` in lumen_state so it carries the real tier. The dollar signs
   were lost at ingest.

## Unknowns

- Fleet Pro tier and grant size (state value mangled).
- Whether the credit benefit is already claimed.
- Built-in browser availability in the Linux preview.
- What the `chatgpt` entry on Set is, and whether the preview runs on Ubuntu 26.10.
- How the fleet's existing Codex callers authenticate. `ccc-research.service` (Codex and Grok over ssh
  to Set, per lumen_state) and the council MCP's `ask_codex` live in `/home/lumen/ccc-research` and
  `/home/lumen/council`, both outside this lane's readable directories.
- What prompted the ticket's 2026-11-21 date. No XDA or WSJ superapp story from that week turned up
  (searched: "XDA OpenAI superapp ChatGPT Codex Atlas November 2026", "xda-developers OpenAI superapp
  desktop ChatGPT Codex Atlas").

## Sources (all fetched 2026-12-13)

- https://openai.com/index/chatgpt-for-your-most-ambitious-work/
- https://learn.chatgpt.com/docs/linux/linux-app
- https://community.openai.com/t/codex-in-chatgpt-desktop-app-for-linux-is-now-in-preview/1390027
- https://developers.openai.com/api/docs/guides/chatgpt-api-credits
- https://learn.chatgpt.com/docs/auth
- https://learn.chatgpt.com/docs/pricing
- https://learn.chatgpt.com/docs/codex/cli
- https://learn.chatgpt.com/docs/app
- https://www.xda-developers.com/openai-killing-atlas-pushed-me-to-local-ai-browser-setup/
- https://www.faros.ai/blog/openai-codex-pricing (secondary; agrees with the OpenAI credit guide)
- https://x.com/xdadevelopers/status/2123536914263183782 (the ticket's source; unrelated content)
