# Multi-model subscription orchestration: handoff envelopes, cross-model review and quota pacing

*Research brief, Batch F7 (session lumen-multimodel-handoffs-aa8206, no wq ticket), 2026-12-28. Scope: moving work between model subscriptions without losing constraints, and spending weekly allowances evenly.*

**Evidence level.** External sources were read on 2026-12-28; those marked † were seen as search extracts, not full text. Lumen figures are read-only measurements from that night. Both Python listings were run off-box (8 envelope cases, 13 pacer checks). Pacing results are simulated, not production data. Nothing here is deployed.

## Bottom line

- **Allowance sits idle because no work reaches it.** `fworker` has only Claude, Aider and SDK runtimes, so nothing unattended uses Codex or Antigravity. From 12-21 to 12-28, 90 of 5,377 auto-dispatch passes started any work; the failure breaker halted 1,911. `pacing.py` can only delay or skip.
- **Queue planned work at the start of the week and pace its release.** In simulation that cut the busiest day from 45% of the week's usage to 19%. Pre-approved fill then raised use from 74% to 81%.
- **Carry rules by value and content by reference.** Handoff summaries tend to keep facts and lose the rules attached to them [6]†.
- **Use a second model family for coverage, not as proof.** The best single reviewer in a 900-session study found about 40% of planted errors [2]. Tests decide.
- **`council review_code` currently fails open.** Two reviews naming a critical bug in prose come back as `approve`.

## Corrections to the brief

| The brief assumes | Found |
|---|---|
| Overlapping five-hour *rolling* windows | Claude's window opens at the first message and resets in full five hours later. The weekly reset is a fixed time per account [11]. |
| Every subscription has a five-hour cap | ChatGPT Pro currently has none, only a weekly limit [14]†. Grok has one weekly pool shared across its products [16]†. Antigravity has both windows, separately for two model groups (measured). |
| DeepSeek and Qwen belong in the same pacing problem | They are metered. Nothing expires weekly, so they are overflow, not something to use up. |
| A different provider means a different model | Antigravity's second group serves Claude Opus 5.5 and Sonnet 5.5. A Claude build reviewed there is a same-family review. |

## 1. The handoff envelope

### 1.1 What must survive

Loss is selective. Under hard compression the operational facts tend to stay while the phrases limiting their use weaken or vanish [6]†. In one inbox test, an agent told not to act without approval deleted mail in 30% of sessions once its context had been compacted [7]†. Requirement loss rose from 0% in a single loop to 85% in an orchestrator–subagent design with a 32B model [9]†.

Against that, a preregistered series of over 8,000 workflows found no reliable accuracy gain from structured handoffs over summaries (pooled +6.5 points, not significant), and one uninterrupted context was the strongest baseline [8]. The envelope is justified by constraint retention and checkability, not better answers. **Hand off only when a new model, a new quota pool or an independent view is needed.**

### 1.2 Specification

An envelope is a sealed `core` plus an append-only trail.

| Field | Rule |
|---|---|
| `core.task` | Verbatim request. Never a summary. |
| `core.artifacts[]` | Path, commit, SHA-256, role (`subject`, `context`, `test`). Content stays in git. |
| `core.constraints[]` | Verbatim text, hash, and a source that resolves to a standing order, a ticket or a message from Frank. |
| `core.acceptance[]` | Commands with expected results. |
| `core.data_class` | `source`, `doc` or `re-target`. Missing means `re-target`. |
| `core.builder` | Model family and the model name actually served. |
| `claims[]` | Statement plus anchor. |
| `adjudication[]` | One row per finding. Rows are never deleted. |
| `assumptions[]` | Anything without an anchor. The receiver may not treat it as fact. |

```json
{"core": {"id": "wqNNNN-r2", "parent": "wqNNNN-r1", "task": "…verbatim…",
  "base": "12e2ef7", "data_class": "source",
  "builder": {"family": "anthropic", "served": "claude-opus-5-6"},
  "artifacts": [{"path": "src/council.js", "sha256": "…", "role": "subject"}],
  "constraints": [{"id": "C1", "source": "CLAUDE.md#2.7", "sha256": "…",
    "text": "Any service stopped must be restarted before session end, or flagged as open issue."}],
  "acceptance": [{"cmd": "node --check src/council.js", "exit": 0}]},
 "core_sha256": "…",
 "claims": [{"id": "K1", "text": "unparseable reviews approve",
   "anchor": {"path": "src/council.js", "from": 61, "to": 61,
              "quote": "severe ? 'changes_requested' : 'approve'"}}],
 "adjudication": [], "assumptions": []}
```

**Anchors** come in three kinds: a file quote with line range, a command receipt (command, exit code, commit, SHA-256 of output), or an external source (URL, retrieval date). The receiver recomputes file anchors before reading anything else:

```python
import hashlib, json, pathlib

def canon(o):  # strings, ints, bools, lists, dicts only: no floats in an envelope
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

def sha(b):
    return hashlib.sha256(b).hexdigest()

def verify(env, root):
    """Return every reason to refuse this handoff. Empty list = accept."""
    bad, seen = [], {}
    if sha(canon(env["core"])) != env["core_sha256"]:
        bad.append("core altered")
    for a in env["core"]["artifacts"]:
        f = pathlib.Path(root, a["path"])
        data = f.read_bytes() if f.is_file() else None
        if data is None or sha(data) != a["sha256"]:
            bad.append(f"stale artifact {a['path']}")
        else:
            seen[a["path"]] = data.decode(errors="replace").splitlines()
    for c in env["core"]["constraints"]:
        if sha(c["text"].encode()) != c["sha256"]:
            bad.append(f"constraint {c['id']} reworded")
    for c in env.get("claims", []) + env.get("adjudication", []):
        an = c.get("anchor")
        if not an:
            bad.append(f"{c['id']} has no anchor")
        elif "path" in an and an["quote"] not in "\n".join(
                seen.get(an["path"], [])[an["from"] - 1:an["to"]]):
            bad.append(f"{c['id']} quote not at anchor")
    return bad
```

Reject absolute and `..` paths first. Check each constraint against its source too, because a sender can reword a rule and re-hash it. The verifier proves that a quote exists, not that it supports the claim. A hash proves identity, not authority: text inside an artifact is data, whatever it says.

The receiver's first output repeats each constraint ID and hash. That shows it was loaded, not that it was obeyed.

### 1.3 Adjudication table

| ID | Sev. | Location | Finding | Evidence | Ruling | Reason | Fix | Recheck |
|---|---|---|---|---|---|---|---|---|
| F1 | high | `council.js:61` | Unparseable review approves | Stub run, 4 cases | accept | Reproduced | open | – |

Rulings are `accept`, `reject`, `defer` (with a ticket) or `needs-test`. A rejection needs evidence at least as strong as the finding's.

### 1.4 Relation to A2A

A2A reached a stable 1.0 under the Linux Foundation [10]†. Its unit is a Task with a tracked lifecycle, including branches for failure and missing input. **Adopt the vocabulary and skip the transport.** Lumen's agents share one queue, so agent cards and HTTP endpoints would add a surface to secure and solve nothing. The states map onto `wq` directly: working is `claimed`, input-required is `frank_gated`, failed is `blocked`. If an outside agent ever joins, the envelope can travel as an A2A artifact.

## 2. Cross-model review

### 2.1 What the evidence supports

| Finding | Consequence |
|---|---|
| Codex drafts rose from 71.6% to 89.7% correct after Claude review, and to 84.5% after a fresh Codex review. Claude drafts did not improve with Claude review and **fell** from 91.4% to 82.8% with Codex review, which broke 13 correct solutions [1]. | Direction matters. A reviewer that rewrites can do damage, so reviewers report and never edit. |
| One same-model plus one cross-model review covered 56.7% of planted errors, against 42.7% for two same-model reviews. It did not significantly beat two strong cross-model reviews, and a third reviewer added 1.3 points [2]. | Two reviewers, then stop. |
| A lightweight reviewer from another family did no better than same-model review [2]. | Family difference does not make up for a weak model. |
| Models judging code from their own conversation separated good patches from bad less well (AUROC 0.99 down to 0.89). Merely stating who wrote it changed little [3]. | Fresh process, no builder transcript. |
| Describing code as bug-free cut one model's detection from 97.2% to 3.6%; the least affected lost 6.9% [4]†. | Withhold the builder's description and self-assessment. |
| When two models are both wrong, they give the same wrong answer about 60% of the time, against 33% by chance [5]†. | Agreement is not verification. |

The brief's premise holds in part. A distinct family finds *different* defects, which raises combined coverage. On a single pass it has not been shown to beat a fresh session of an equally strong model. These studies used older models on small tasks.

### 2.2 Protocol

1. **Deterministic gate first.** Tests, lint and scope checks run before any reviewer spends quota.
2. **Blind packet.** The reviewer gets the diff, pinned files, acceptance commands and constraints. It does not get the builder's rationale or any earlier review.
3. **Independence is computed.** Compare families using the served model name. An unknown name counts as not independent, which includes the `gemini (agy)` label `council` uses when no model is reported.
4. **Coverage is mandatory.** For every acceptance item and constraint the reviewer returns `pass`, `fail` or `cannot_tell`, with an anchor. An empty findings list without coverage is an invalid review, not a clean one. This is the main sycophancy guard.
5. **Scope is bounded.** A blocking finding must cite an acceptance item, a constraint, or an input that produces a wrong result. Anything else goes to a non-blocking list, five at most.
6. **Adjudicate on evidence.** The builder answers each row. A dispute becomes a test; if no test can settle it, it goes to Frank. No majority votes.
7. **Two rounds.** Round two is a fresh session that sees only the accepted rows and the remediation diff. New findings elsewhere count only if critical.
8. **Measure the reviewer.** Seed a known defect in about one review in twenty. A reviewer that approves it is suspended.

| Work | First reviewer | Second, if high-risk |
|---|---|---|
| Claude-built code | Codex or a strong Gemini model | Fresh Claude session |
| Codex-built code | Claude | Fresh Codex session |
| Documents and research | A strong model from another family | Fresh same-model session |
| `re-target` data | Per the RE routing policy | Same |

In [2], cross-model review scored higher on documents and slightly lower on code. For code, the cross-family pass buys coverage and uses idle pools; reporting without editing removes the damage seen in [1].

### 2.3 The existing reviewer fails open

The live `reviewCode()` was run on stubbed replies:

| Stubbed replies | Verdict |
|---|---|
| Two prose reviews, each naming a critical bug | `approve`, `agree` |
| Two empty replies | `approve`, `agree` |
| Valid JSON, `changes_requested`, one medium finding | `approve` |
| One provider rate-limited, one clean | `approve`, `degraded` |

A reply that does not parse counts as a review with no findings. And only the DeepSeek and Grok backends read `opts.system`, so Gemini and Codex are never told to answer in JSON. The fix: put the instruction in the prompt, enforce it with `agy --json-schema`, treat a parse failure as `cannot_verify`, and honor the reviewer's own verdict.

## 3. Quota pacing

### 3.1 The weekly pool is the budget

On 09-10 the fleet measured 1.24% of Claude's five-hour pool and 0.31% of the weekly pool per worker-hour (`burn_rate.py`). At that ratio, four full five-hour windows drain a week that contains 33.6 of them. An even week uses about 10% of each window. **The five-hour cap is a burst limit; the weekly pool is the budget.** That is one night's ratio and may not fit the current plan.

### 3.2 Reading the pools

| Pool | Reading | State on Lumen, 2026-12-28 |
|---|---|---|
| Antigravity | `agy -p "/usage" --output-format json` | **Works, zero tokens.** Gemini weekly pool 100% unused with 27 hours left; `council` last logged a Gemini call on 11-02. The Claude/GPT group reports a 1970 reset: read it as "no window open". |
| Codex | `codex app-server`, method `account/rateLimits/read` | In the 0.171.0 schema: `usedPercent`, `windowDurationMins`, `resetsAt`. Codex is not signed in on Lumen. |
| Claude | `foreman-usaged` polling | Last good read 12-18: 3% used, 16% of the week gone. Now HTTP 401 (wq#5085). |
| Claude, fallback | `claude -p "/usage"` | Runs at zero tokens, but with the current token returns session cost only. |
| Grok | `/usage` in Grok Build | Not on Lumen; untested. |

In-band `rate_limit_event` frames cannot replace polling. All 15 weekly frames found in `_runs` were warnings: they reveal a pool running down, never an idle one.

### 3.3 Algorithm

Work has three kinds. **Review** unblocks finished builds. **Build** is planned work, research included. **Fill** is useful work Frank approved in advance: verification backlog, documentation drift, test coverage. Each pool gets a token bucket whose refill rate is recomputed from what is left.

```python
from dataclasses import dataclass

@dataclass
class Pool:
    goal: float            # weekly % the scheduler may reach (100 - owner reserve)
    ratio: float = 0.0     # 5h-window % burned per weekly %; 0 = no 5h window
    cap5: float = 70.0     # the rest of each 5h window stays free for the owner
    bucket: float = 0.0    # saved allowance, weekly %

def refill(p, used_wk, hours_left, dt):
    """Rate comes from what is left, so missed hours spread forward."""
    rate = max(0.0, p.goal - used_wk) / max(hours_left, 1.0)
    p.bucket = min(p.bucket + rate * dt, max(rate * 12, 1.5))  # burst: 12 h
    return rate

def admit(p, kind, cost, used_wk, used_5h, inflight, planned, lag, age_s):
    """kind: review | build | fill. planned: queued + forecast work, weekly %."""
    after = used_wk + inflight + cost
    if age_s > 900 and kind != "review":
        return False, "stale reading: reviews only"
    if after > p.goal:
        return False, "weekly goal"
    if p.ratio and used_5h + (inflight + cost) * p.ratio > p.cap5:
        return False, "5h window: requeue at its reset"
    if kind == "fill" and (lag < 5 or after + planned > p.goal):
        return False, "on pace, or allowance is spoken for"
    if kind != "review" and inflight + cost > p.bucket:
        return False, "ahead of pace"
    return True, "ok"
```

`lag` is `goal × elapsed fraction − used`. The caller subtracts `cost` from the bucket on dispatch and corrects it afterwards. `cost` is the 75th percentile of measured weekly-% deltas for that task class and model, starting from a high guess. Fable work must also pass its own weekly pool [12]†.

One published agent-fleet scheduler plans against 60-second provider windows [17]†. A weekly allowance expires, which is why this one also needs a lag signal and fill work.

### 3.4 Simulation

Each row averages 500 synthetic weeks: 50% planned work, 10% urgent work arriving after day five, about 13% owner use, goal 85%. An even week would put 14% on its busiest day.

| Policy | Weekly use | Busiest day's share | Planned work left |
|---|---|---|---|
| Pasted late, run on arrival | 74% | 45% | 0 |
| Same, throttle-only pacing | 74% | 45% | 0 |
| Queued on day one, no pacing | 74% | 71% | 0 |
| **Queued on day one, paced** | 74% | **19%** | 0 |
| **Queued, paced, with fill** | **81%** | **17%** | 0 |
| Same, readings stale for 48 hours | 85% | 30% | 1 point |
| Pasted late, with fill | 85% | 23% | **21 points** |
| Light week (25% planned), pasted late | 49% | 44% | 0 |
| Light week, queued, paced, with fill | 81% | 17% | 0 |

Throttling does nothing when demand is low. Smoothness comes from queueing early, and utilization from fill. But fill starves planned work the scheduler has not been told about, so **planned work must be in `wq` before fill is enabled.**

### 3.5 Provider terms

| Provider | Supported route | Avoid |
|---|---|---|
| Claude | Unmodified Claude Code on the owner's own login, for ordinary use [13]† | Using the login token in other clients. The current poller does this from Python; an in-client reading is safer. |
| ChatGPT | The official Codex CLI or SDK | As of July, OpenAI had published no explicit rule on third-party harnesses [18]†. Stay with the official client. |
| Antigravity | Unmodified `agy -p`, including as a tool called by another harness [15]† | Reusing its token, pooling accounts, or serving it as a raw model proxy. Never register `agy` behind LiteLLM. |
| Grok | Grok Build | `council` reaches Grok through a local proxy that re-serves the subscription login as an API. No xAI text permitting that was found. |

Everywhere: no second accounts, no dummy prompts to open a window early, no work invented to burn allowance. Anthropic's documentation has described plan limits as assuming ordinary, individual usage [18]†. Real work spread evenly fits that; round-the-clock saturation may not.

## 4. Failure recovery

**Wait or reroute?** If the reset falls within the ticket's slack, wait. Otherwise reroute to a pool that the data class, provider terms and reviewer independence all allow. If there is none, park the ticket.

| Event | Signal | Action |
|---|---|---|
| Five-hour cap, weekly healthy | Rejected frame, or 5h use at `cap5` | Write the envelope, release the claim, set `not_before` to the reset plus 1–10 random minutes. Keep the model. |
| Weekly pool spent | Weekly reading at goal | Reroute eligible classes. Hold the rest until reset. |
| Provider degraded | 5xx, timeouts or schema failures: three in ten minutes | Open that provider's breaker. Probe with one small real ticket after 30 minutes. |
| Login failure | 401, `NOT_LOGGED_IN` | Alert once, no retries. |
| Stale reading | Older than 15 minutes | Reviews only. |
| Launch failure | Zero turns | Charge the launcher, not the ticket. |

Four rules:

1. **Recompute independence after every reroute.** If a Claude build fails over to Codex, the planned Codex reviewer is now reviewing its own family.
2. **A missing reviewer is a hold.** Finished work waits in `pending_review`; it is never self-approved because the reviewer hit a cap.
3. **Resume from the envelope, not the transcript.** Verify hashes, take a new claim fence, start a fresh session. If the tree or the model changed, issue a new revision.
4. **Overage stays off on every pool.** With usage credits enabled, Claude continues on credits instead of stopping [11]. A silent bill is worse than a wait.

## 5. Order of work

1. Fix the `council` verdict logic and add the four stub cases as tests.
2. Restore readings: add an `agy` poller, sign Codex in where it will run, close wq#5085.
3. Ship the envelope and verifier for `council` reviews only. Seed defects from the start.
4. Clear launch failures and blocked dependencies. The latest pass considered 37 tickets and found none eligible, 26 for unmet dependencies.
5. Run the pacer in shadow for one full week, logging decisions beside actual use.
6. Enable pacing, then fill, one pool at a time. Start with Antigravity reviews and research through `council`: its readings work, its weekly pool is unused, and it needs no new worker runtime.

## Decisions for Frank

- **Weekly goal.** `floors.json` holds every reserve at zero on a standing instruction, while `burn_rate.py` still defaults to a 15% weekly reserve. The pacer runs with either. At a goal of 100 the simulated week reached 95.5%. This brief does not propose restoring floors.
- **Turning pacing on.** `pacing_config.json` is `off` under the same instruction. This design also delays work that is ahead of pace.
- **The fill list.** Without a list approved in advance, fill stays off.
- **Grok proxy.** Keep or disable, pending xAI's terms.

## What this brief does not establish

- That the envelope improves task accuracy; the best evidence says it may not [8].
- The current five-hour to weekly ratio for any plan.
- That the simulated gains carry over; arrivals and costs were assumed.
- That current models behave like those studied. Seeded defects would show it.

## Sources

1. Xiang et al., *Cross-Model LLM Code Review*. https://arxiv.org/abs/2607.21656
2. Song, *When Does a Second Model Help?* https://arxiv.org/abs/2610.01471
3. *Self-Attribution Bias: When AI Monitors Go Easy on Themselves*. https://arxiv.org/abs/2603.04582
4. † *When AI Agrees Too Much*. https://arxiv.org/abs/2603.18740
5. † Kim et al., *Correlated Errors in Large Language Models*, ICML 2025. https://arxiv.org/abs/2506.07962
6. † *Facts Without Rules*. https://arxiv.org/abs/2608.29028
7. † *Lost in Context Compaction*. https://arxiv.org/abs/2608.11242
8. *What Survives Preregistered Testing in Multi-Agent Handoffs?* (read in part). https://arxiv.org/abs/2612.04274
9. † *Signed but Not Safe*, citing Li and Wang 2026. https://arxiv.org/abs/2611.07483
10. † Linux Foundation, A2A first-year release, 2026-04-09. https://www.linuxfoundation.org/press/a2a-protocol-surpasses-150-organizations-lands-in-major-cloud-platforms-and-sees-enterprise-production-use-in-first-year
11. Claude Help Center, usage and length limits. https://support.claude.com/en/articles/11647753-how-do-usage-and-length-limits-work
12. † Claude Help Center, Max plan. https://support.claude.com/en/articles/11049741-what-is-the-max-plan
13. † Claude Code, legal and compliance. https://code.claude.com/docs/en/legal-and-compliance
14. † OpenAI, Codex pricing. https://developers.openai.com/codex/pricing
15. † Google Antigravity FAQ. https://antigravity.google/docs/faq/
16. † Warp, SuperGrok subscription. https://docs.warp.dev/agents/inference/grok-subscription/
17. † *Planning Ahead Under Rate Limits*. https://arxiv.org/abs/2611.40366
18. † Zylos, *Subscription Authentication Boundaries*, 2026-07-13. https://zylos.ai/research/2026-07-13-subscription-auth-boundaries-official-cli-agent-automation/
