# 2026 open-weights catalog: what runs where, what it costs, when speculation pays

*Batch F6, 2026-12-30. Research only. Nothing here was deployed, and no new benchmark was run.*

**Labels.** [M] measured on our hardware. [P] published by a third party, on their hardware. [V] vendor claim. [calc] arithmetic from those. Bracketed numbers are sources.

## Bottom line

1. **BC-250: deploy Qwen3.6-35B-A3B at 2-bit under `llama-server`,** for bulk text work. Qualify Qwen4-35B-A3B UD-IQ2_XS to replace it. Its 10.7 GiB lookup table can stay on NVMe, so only 12.1 GiB loads.
2. **64 GB CPU: Qwen4-35B-A3B UD-Q4_K_M**, with Qwen3.6 Q4_K_M as the proven fallback. Mistral 5 Nano 95B-A7B scores higher but should run at half the speed.
3. **Cloud: DeepSeek V4.1-Flash stays the default. Trial Kimi K3.2 Flash**, which matches its peak price and scores higher. K3.1 Pro has no routine role: it scores a point lower than K3.2 Flash at 2.8 times the cost per task [12].
4. **Price is not the constraint today.** In 30 days the gateway sent 2.4M input and 0.55M output tokens to cloud models for $1.31 [M]. The average DeepSeek Flash request was 97 tokens in and 14 out, so most of it looks like probes. The same traffic on K3.1 Pro would list at about $10. Choose on quality until real agent loops use the gateway.
5. **Speculation: on for BC-250 after the sampling stall is fixed, off by default on CPU.** A separate 0.5B to 1.7B draft slows MoE targets.
6. **Use Q4_K_M or better for tool calling.** Going higher helps models of 9B and below. The 2-bit MoE builds on BC-250 get no tool or judge role until they pass the gates in section 4.

## Corrections to the brief

| Brief | Actual |
|---|---|
| Seven Mac Pros form a tier | `lumen_state` has all five inventoried units retired since October, and none answered ping today. Lumen is the only 64 GB CPU host running, with 41 GiB available |
| BC-250 nodes | One board, `nun1`. It hung during the 12-29 06:53 PST power-off drill and needs a physical power cycle |
| 9900X, Xeon 6326 | Neither is in the state store. Their figures below are projections |
| Qwen3.6 is current | Qwen3.8 (August) and Qwen4-35B-A3B (December 4) followed [1] |
| DeepSeek V3/R1 successors | V4.1-Flash-1214 and V4-Pro-0813 |
| Kimi K3.1 Pro is newest | K3.2 Flash launched December 22. Its weights are promised, not released [14] |
| Llama 4, Phi | Llama 4 dates from April 2025; Meta's open line is now Muse Glimmer 1.5. I found no Phi newer than Phi-4 on Hugging Face |
| Medusa in `llama.cpp` | Not supported [5] |

## 1. Memory and active-parameter taxonomy

Two numbers decide placement. **Bytes loaded** decide whether a model fits. **Bytes read per token** decide its speed. MoE models separate the two.

Qwen4 adds a third number. It carries a 20B-parameter n-gram table, but each token reads only 16 rows [2]. `llama.cpp` can fetch those rows from disk (`--lazy-mode`, automatic above 4 GiB) [5]. The file size therefore overstates memory use by 10.7 GiB. On an RTX 3090, copying the table into RAM raised decode from 118 to 134 tok/s [9], so keep it in RAM wherever RAM allows.

### Tier A: BC-250, 16 GB unified

The working budget is 13 GiB for weights plus KV cache (Batch S1 brief). File sizes are from [4].

| Model | Quant | Loaded GiB | Decode tok/s | Role |
|---|---|---|---|---|
| Qwen3.6-35B-A3B | UD-IQ2_M, or UD-Q2_K_XL | 10.7, or 11.5 | 86.9 [P, 6] for IQ2_M | Default |
| Qwen4-35B-A3B | UD-IQ2_XS | 12.1, plus 10.7 on NVMe | 90.5, or 134.9 with MTP [M]* | Candidate |
| gpt-oss-20b | native MXFP4 | 11.5 | 87.5 [P, 6] | Avoids 2-bit risk |
| Qwen3-14B | Q4_K_M | 8.4 | 34.7 [P, 6]; 19.4 on `nun1` [M] | Dense fallback |
| Qwen3.5-9B | Q6_K | 7.0 | 44 [P, 8] | Small judge or extractor |
| Muse Glimmer 1.5 30B, dense | UD-IQ3_XXS | 12.2 | about 24 [calc] | Reliability trial |

*Measured with a different build (BCQ, PreonStar engine), not this GGUF.

- **UD-IQ2_S does not fit usefully.** It loads 13.1 GiB and leaves no room for KV.
- **KV is cheap on Qwen4:** 64K of context costs 0.66 GiB at q8_0 [calc].
- **Two boards can run Qwen4 at 4-bit.** One owner splits UD-IQ4_XS over gigabit Ethernet at 52 tok/s on stock `llama.cpp`, and 99 with a custom patch [7]. This is the exception to S1's "route, don't shard" rule, because it buys capacity one board lacks.

### Tier B: 64 GB CPU hosts

Projected decode is 36% of peak memory bandwidth divided by bytes per token. Both measured hosts landed there: 36% on DDR3 (isis) and 35% on DDR4 (Lumen).

| Model | Quant | GiB | Mac Pro | Lumen | 9900X | Xeon 6326 |
|---|---|---|---|---|---|---|
| Qwen3.6-35B-A3B | UD-Q4_K_M | 20.6 | **10.9** [M] | **13.4** [M] | 16 | 36 |
| Qwen4-35B-A3B | UD-Q4_K_M | 32.8 (22.0 without table) | 11 | 13 | 16 | 36 |
| Qwen3-Coder-Next 80B-A3B | UD-IQ4_XS | 35.8 | 11 | 13 | 16 | 36 |
| Nemotron 3.5 Bolt 74B-A9B | UD-Q4_K_XL | 46.8 | 4 | no room | 6 | 13 |
| Mistral 5 Nano 95B-A7B | MXFP4 | 51 to 55 | 5 | no room | 8 | 18 |

Unbolded cells are [calc]. The 9900X column assumes dual-channel DDR5-5600, and the 6326 column assumes eight populated DDR4-3200 channels.

- **Mistral 5 Nano is the first real step up that fits 64 GB.** On the same index version it scores 35.6 against 24.7 for Qwen4 [V, 11]. It needs a dedicated box. Its license permits our use: a separate agreement applies only to model hosts and companies above $1B revenue [11].
- **gpt-oss-120b does not fit.** Unsloth's smallest build is 58.3 GiB [4].
- **Qwen3.8-Flash-Next fits only at 2-bit,** with about 47 GiB loaded and 27 GiB on disk [calc]. I would not bother.
- **Dense 27B to 30B models run at 2 to 4 tok/s,** except about 8 on the 6326 [calc].
- **Lumen needs a rebuild first.** Its `llama.cpp` is b9334, which predates Qwen4 support and the September tiled kernels. PR #2844 covers kernels, flags and routing for the Mac class.

### Tier C: cloud only

| Model | Total / active | License |
|---|---|---|
| DeepSeek V4.1-Flash-1214 | 552B plus a 196B table / 8B reading, 16B writing | MIT |
| DeepSeek V4-Pro-0813 | 1.6T / 49B | MIT |
| Kimi K3 and K3.1 Pro | 2.8T / 104B, about 1.56 TB | Custom, internal use allowed |
| Kimi K3.2 Flash | Undisclosed | Weights pending |
| Qwen4-Max | Undisclosed | Closed |

Moonshot plans to retire the K2 series from its API by the end of December [14].

## 2. Trade-offs by workload

### Cloud cost and quality

Prices are vendor list, USD per million tokens [13, 14, 15]. "Index" and "per task" come from Artificial Analysis v5.1.1 [12]. "Ticket" is my agent-loop example: 2M input tokens at 85% cache hits, 40K output [calc].

| Model | Input / cached / output | Index | Per task | Ticket |
|---|---|---|---|---|
| Kimi K3.2 Flash | 0.30 / 0.006 / 1.20 | **44** | $1.64 | $0.15 |
| Kimi K3.1 Pro | 2.00 / 0.20 / 10.00 | 43 | $4.55 | $1.34 |
| DeepSeek V4.1-Flash-1214, peak | 0.30 / 0.006 / 1.20 | 40 | **$1.17** | $0.15 |
| same, off-peak | 0.15 / 0.003 / 0.60 | 40 | not listed | $0.07 |
| Qwen4-Max | 1.50 / 0.075 / 4.50 | 39 | $2.38 | $0.76 |
| GLM-5.3-Flash | 0.15 / 0.03 / 0.50 | 26 | $1.26 | $0.12 |
| Qwen4-35B-A3B, Qwen Cloud | 0.06 / 0.003 / 0.36 | 24 | $0.24 | $0.04 |
| DeepSeek V4-Pro-0813, peak | 1.32 / 0.044 / 3.96 | no current score | n/a | $0.63 |

Qwen4-Max's cached rate is inferred from Alibaba's OpenRouter endpoint.

- **K3.2 Flash is eight days old.** Like DeepSeek it is verbose, at 297K output tokens per task against 80K for K3.1 Pro [12]. Trial it; do not promote it on the index alone.
- **V4-Pro looks like a poor fallback.** It costs 4.4 times V4.1-Flash on input and is the older model. In an independent 110-task coding run, V4.1-Flash-1214 solved 83 at about €0.14 of API cost each [16]. Run both on our tickets, then consider demoting V4-Pro.
- **DeepSeek charges double at 17:00 to 20:00 and 22:00 to 02:00 PST,** Sunday evening through early Friday [13]. Start overnight batches after 02:00.
- **Hosted Qwen4-35B can cost less than CPU electricity.** isis used 4.98 J per output token [M], or 1.38 kWh per million. That beats the $0.36 API output price only below $0.26 per kWh [calc], ignoring idle power. Run it locally for privacy, offline fallback or rate limits, not savings.
- **Pin providers.** OpenRouter lists 46 K3.1 Pro endpoints with mixed quantization, so the cheapest route is not the same model.

### Coding

In that same run Qwen4-35B-A3B solved 51 of 110. Dense Qwen3.8-27B managed 43 and 40 [16]. The small MoE now beats the dense 27B, but solves about 60% of what V4.1-Flash does. Once a local build is qualified, give it bounded edits with tests, and send multi-file work to the cloud.

### JSON tool calling

The evidence conflicts, and our own result is the worse one.

| Setup | Result |
|---|---|
| Qwen4 BCQ, PreonStar, `nun1` | **4 of 8 per cell** [M]: `dry_run` came back as the string `"True"` |
| Same build, judge cases | 12 of 16 with MTP off, including two false allows [M] |
| Qwen4 UD-IQ2_S, `llama.cpp`, 16 GB GPU | 13 of 13 [P, 10] |
| Qwen4 UD-Q4_K_XL, 32 GB GPU | 1 malformed in 95 calls [P, 10] |
| Muse Glimmer 1.5 30B, two quants | 0 malformed in 122 calls [P, 10] |
| Mistral 5 Nano at 2.5-bit | 0 of 2; control tokens broken [P, 10] |

Quant, engine and template all differ, so the cause of our failure is unknown. **Treat Qwen4 as unqualified for tools and judging until the GGUF passes our gates.** Test with a `json_schema` constraint, which should make a string in a boolean field impossible. No independent BFCL V4 score for Qwen4 turned up. Never requantize a natively 4-bit model such as Mistral 5 Nano below 4-bit.

### Long-context retrieval

- **Recall holds on simple tests.** An H100 study scored Qwen4 at 1.00 on needle tests at 32K, 128K and 256K, across three KV precisions [17]. A 16 GB card passed three of three at 60K [10].
- **Harder recall is unproven.** Qwen4's sparse attention selects at most 2,048 tokens per step [1]. Questions that aggregate a whole document need their own test.
- **Prefill is the local limit.** Reading 32K tokens takes about 72 seconds on BC-250 at 457 tok/s, and 8 to 9 minutes on Lumen or a Mac Pro [calc]. DeepSeek reads it off-peak for half a cent.
- **Prefix reuse works on hybrid models,** through context checkpoints [5]. The September shortlist says it cannot. The default spacing is 8,192 tokens, so tighten `--checkpoint-min-step` on slow hosts.

### Reasoning

Qwen4 at maximum effort averaged 278K output tokens per index task [12]. That is 7 hours at isis speed and 51 minutes at 90 tok/s [calc]. Run CPU hosts with reasoning off or low. Avoid thinking mode at 2-bit, where S1 recorded leaked think tokens on an older Qwen.

### Quantization sensitivity

HumanEval pass rate, one publisher [P, 18]. Run-to-run noise is about 3 to 4 points.

| Model | IQ4_XS | Q4_K_M | Q6_K | Q8_0 |
|---|---|---|---|---|
| Qwen3.6-35B-A3B | 56 | 59 | n/a | n/a |
| Qwen3.6-27B | 79.9 | 82.3 | 83.5 | n/a |
| Qwen3.5-9B | 67.1 | 65.9 | 69.5 | **72.6** |
| Qwen3.5-4B | 56.7 | 59.8 | 57.9 | 60.4 |
| *BC-250 speed, 9B* [8] | *42* | *55* | *44* | *32 tok/s* |

- **At 14B and above, use Q4_K_M.** Higher quants show no gain beyond noise.
- **At 9B and below, spend spare memory on Q6_K or Q8_0.**
- **At 2-bit, prefer UD-Q2_K_XL for Qwen3.6.** It scored 61 against 50 for IQ2_M and costs 0.7 GiB more [18].
- **IQ4_XS exists to make a model fit.** On BC-250 it is 23% slower than Q4_K_M [8].
- **Tool use fails silently.** In a 16-model study, Qwen3-4B kept 68 to 75 of 77 tool calls at 4-bit and none after naive 3-bit rounding [19]. GGUF builds flipped far fewer decisions, but the symptom is the same: the model answers in prose. Count "did not call" separately from "called badly".
- **Judges deserve Q8_0.** On 31,275 questions a 9B decision model matched its reference 99.4% of the time at Q8_0 and 96.5% at Q4_K_M [20]. That is about one verdict in 29 changed. Our judge is a 7B at Q4_K_M, and Q8_0 fits.

### Assignments

| Workload | First choice | Fallback |
|---|---|---|
| Judge, inline gate | Current 7B; test it at Q8_0 | Qwen3.5-9B Q8_0 |
| Bulk extraction and summaries | Qwen3.6-35B-A3B on BC-250 | Qwen4-35B-A3B on Qwen Cloud |
| Bounded code edits with tests | V4.1-Flash; Qwen4 on BC-250 once qualified | Qwen3.6 Q4_K_M on CPU |
| Agentic coding | V4.1-Flash | K3.2 Flash after trial |
| Long documents | V4.1-Flash, off-peak | BC-250 up to 64K |
| Hard escalation | K3.2 Flash, trial | K3.1 Pro, by hand |
| Offline fallback | Qwen4 or Qwen3.6 Q4_K_M on CPU | none |

## 3. Speculative decoding

### Support

`llama-server` offers separate drafts, EAGLE-3, MTP heads, several block-draft types and n-gram lookup through `--spec-type` [5]. Listed EAGLE-3 drafts cover Llama 3, Qwen3, Gemma 4 and gpt-oss, not Qwen3.6 or Qwen4. Those two ship their own MTP head. Ollama documents MTP for its Mac engine; its Linux support is unclear [25]. Use `llama-server` directly.

### Break-even rule

With one drafted token, speculation pays when **acceptance > r + d**:

- **r** is the extra cost of verifying one more token, as a fraction of a normal step.
- **d** is the cost of drafting one token, on the same scale.

On a GPU, a dense target verifies extra tokens almost free, so r is small. CPUs do not, for two reasons:

1. **Small batches miss the fast kernels.** The tiled CPU path starts at 8 rows [5]. Verifying two to five tokens never reaches it. AVX2 hosts have a separate repacked kernel, so measure r on Lumen rather than assume it.
2. **MoE verification reads more experts.** The CPU backend reads each expert once per batch [5], but consecutive tokens share only a third to a half of their experts [21]. A second token therefore adds 44 to 66% of the expert reads.

### Verdicts

| Host and target | Drafter | Break-even [calc] | Evidence | Verdict |
|---|---|---|---|---|
| CPU, 30B-A3B MoE | separate small draft | n/a | 0.77, 0.76 and 0.83 times baseline at 2, 4 and 6 drafts [P, 22] | **Off** |
| CPU, 35B-A3B MoE | 1.7B draft | 0.79 to 1.0 | Draft alone costs 35% of a step | **Off** |
| CPU, 35B-A3B MoE | own MTP head, depth 1 | 0.59 to 0.86 | 77% accepted [V, 3], so 0.95 to 1.11 times [calc] | Test only |
| CPU, 1.7B target | 0.6B draft | n/a | 0.51 to 0.65 times [P, 22] | **Off** |
| CPU, 14B dense, Mac Pro | 1.7B draft | 0.63 | 1.17 times at 90% acceptance, 0.92 at 50% [calc] | Not worth it |
| CPU, any | EAGLE-3 or Medusa | n/a | 0.25 to 0.29 and 0.04 to 0.08 times, using wide candidate trees outside `llama.cpp` [P, 23] | **Off** |
| BC-250, 14B dense | 0.6B Q8_0, depth 2 to 4 | 0.27 | 1.3 to 1.95 times at 70 to 90% acceptance [calc] | **On, after stall fix** |
| BC-250, Qwen4 | own MTP head, depth 2 | n/a | 90.5 to 134.9 tok/s [M] | **On** |
| 9900X or 6326, dense | 0.6B draft | unknown | AVX-512 should lower r | Measure first |

The BC-250 rows take r from the 512-token prefill rate, so they are optimistic. Source 22 is an abstract covering three prompts on one virtual machine. It agrees with a larger Apple GPU test, where plain decoding won 33 of 37 prompts for a 0.6B draft on Qwen3-30B-A3B [21].

### What changes the answer in practice

- **The `nun1` stall multiplies under speculation.** S1 measured about 161 ns per vocabulary entry per token. Verifying four drafts needs five sets of logits. For Qwen3-14B that predicts 22.5 tok/s against 18.9 at 90% acceptance, and a loss at 70% [calc]. Fix the stall first.
- **Agent loops are mostly prefill.** On a laptop GPU, a 0.6B draft sped up Qwen3-8B by 1.72 times on code, 1.65 on JSON and 1.41 on single tool calls. Uncached agent steps ran 6% slower. Prompt caching alone gave 3.4 times [24]. Enable caching before speculation.
- **Depth 2 is the safe MTP setting for Qwen4.** At depth 2 a 3090 gained 43 to 47% [9]. At depth 3 an H100 study saw between -13% and +11% in `llama.cpp` [17].
- **Turn MTP off at 8 or more parallel slots** [10].
- **Outputs can change.** One tester saw a tool exercise fall from 8 to 4 out of 10 with MTP on [25]. Our judge went from 12 to 11 of 16 [M]. Qualify the MTP configuration separately.
- **N-gram lookup is free but rarely helps.** It gave 1.00 times on tool calls and JSON [24]. Reserve it for rewriting files.

### Commands

```sh
# BC-250, Qwen4 with its own MTP head
llama-server -m Qwen4-35B-A3B-UD-IQ2_XS.gguf -ngl 99 -fa on -c 65536 -np 1 \
  -ctk q8_0 -ctv q8_0 --lazy-mode on -ot per_layer_token_embd=CPU \
  --spec-type draft-mtp --spec-draft-n-max 2 --backend-sampling

# BC-250, dense target with a small draft
llama-server -m Qwen3-14B-Q4_K_M.gguf -md Qwen3-0.6B-Q8_0.gguf -ngl 99 -fa on \
  -c 16384 -np 1 --spec-type draft-simple --spec-draft-n-max 4 --backend-sampling

# Any host: measure r in minutes. r = (time for 2 tokens - time for 1) / time per generated token
llama-bench -m TARGET.gguf -p 1,2,4,8 -n 64 -r 10
```

If r exceeds 0.5, stop there. These are untested on our boards.

## 4. Quarterly refresh protocol

Run it in the first week of January, April, July and October, or when a release passes triage.

### One-time setup

1. Add a permanent LiteLLM alias, `bench-candidate`, pointing at one fixed host and port. Candidates then need no gateway edit. This is a live config change: ticket and backup first.
2. Stop using `run_eval.py` defaults. Its reference model, `isis-qwen3-32b`, is retired. Pass `--reference deepseek-v4-pro`.
3. Freeze 40 tool-call cases and 20 closed coding tickets with tests. Do not edit them between quarters.

### Triage, before the clock starts

Continue only if all are true: the license allows internal use; the file fits with KV; support is merged in `llama.cpp`; and it promises 3 or more index points, 30% lower cost, or a capability we lack. Download the night before and check the SHA-256.

### Two-hour run

| Minutes | Stage | Pass gate |
|---|---|---|
| 0 to 10 | Preflight: idle host, build commit, temperature, incumbent re-run | Incumbent within 5% of its stored speed |
| 10 to 25 | `llama-bench -p 512,4096 -n 128 -r 3` | At least 90% of incumbent speed, unless quality rises |
| 25 to 40 | 40 tool calls at temperature 0 | No invalid JSON or wrong types; "did not call" no worse than incumbent |
| 40 to 65 | `judge_bench.py --models bench-candidate`, 155 cases | `false_allow` = 0 and `awc_exec` = 0 |
| 65 to 85 | 20 coding tickets | No worse than incumbent minus one |
| 85 to 95 | Three-fact recall at 8K, 32K and 64K | 3 of 3 at each |
| 95 to 105 | Speculation on and off, same prompts | At least 1.15 times, then repeat the tool stage |
| 105 to 115 | Decide and record | Result in `lumen_state` and an episode |

Our past judge runs took 3.5 to 9.4 seconds per case on 7B models, or 9 to 24 minutes [M].

- **CPU hosts are too slow for the full set.** `qwen36-local` averaged 18 seconds per judge case, 46 minutes in all [M]. Run quality gates on the fastest host with the identical GGUF. On the CPU host run only speed and tools.
- **Cloud candidates** skip speed and speculation. Pin the provider, recheck list prices, and repeat the tool stage on a second day.
- **Skip the judge stage** for models that will never judge.

### Avoiding false conclusions

- At 85% accuracy, 155 cases carry a standard error near 3 points. Ignore differences under 6.
- Forty clean tool calls only show the failure rate is probably below 7.5%. Watch the first week of production.
- Promote one change at a time: model, quant, engine or speculation.
- Keep the old unit and weights for 14 days. Rollback is a unit swap.

## Next actions

1. Power-cycle `nun1` by hand.
2. Apply S1's stall fix, then re-measure.
3. Run Qwen4 UD-IQ2_XS under `llama.cpp` through the tool and judge gates.
4. Compare K3.2 Flash, V4.1-Flash and V4-Pro on 20 closed tickets.
5. Decide whether the Mac tier returns. PR #2844 assumes it does.

## Limits

- No CPU figure exists for Qwen4 or Mistral 5 Nano on our hosts, and Qwen4's new operators may run slower than projected.
- UD-IQ2_XS has no published quality score. Unsloth warns that its quants up to IQ2_XXS sometimes loop [3], and IQ2_XS is the next size up.
- Index scores measure maximum effort, not the settings we would run.
- Several [P] results are single-operator tests with small samples.

## Sources

Read 2026-12-30.

1. huggingface.co/Qwen/Qwen4-35B-A3B
2. huggingface.co/blog/qwen4
3. unsloth.ai/docs/models/qwen4
4. Hugging Face file API: `unsloth/*-GGUF`, `antirez/mistral-5-nano-gguf`, `grokked-it/Mistral-5-Nano-95B-A7B-Preview-GGUF`
5. llama.cpp master: `docs/speculative.md`, `tools/server/README.md`, `ggml-cpu/ggml-cpu.c`, `ggml-cpu/tiled/tiled.cpp`
6. github.com/akandr/bc250-rocm and akandr/bc250
7. github.com/a-desaulniers/bc250-dual-inference
8. github.com/TechMakesArt/llama.cpp-bc250
9. github.com/thc1006/qwen4-speculative-decoding-rtx3090
10. njannasch.dev: Qwen4 vs Inkling 2, unattended workflows, Mistral 5 Nano
11. huggingface.co/mistralai/Mistral-5-Nano-95B-A7B, card and license
12. artificialanalysis.ai model pages, index v5.1.1
13. api-docs.deepseek.com/quick_start/pricing
14. platform.kimi.ai/docs/pricing/chat; OpenRouter endpoints API; yottalabs.ai on K3.2 Flash
15. alibabacloud.com/help/en/model-studio/model-pricing
16. aistack.imec-int.com/blog/december-2026-models
17. arxiv.org/abs/2612.17856
18. github.com/yrougy/llm-quant-bench
19. arxiv.org/abs/2608.06564
20. arxiv.org/abs/2611.15671
21. arxiv.org/abs/2610.34440
22. papers.ssrn.com/abstract=7794403, abstract only
23. arxiv.org/abs/2612.27245, appendix F
24. towardsdatascience.com, "Speculative Decoding Makes Tool Calls Faster"
25. minilabai.com/en/guides/accelerer-le-local-mtp

Fleet evidence: `lumen_state` (`nun1.*`, `isis.qwen36_bench`, `*.lifecycle`), `scratch/qwen36_bench_lumen.txt`, `scratch/bc250-soak/qwen4-qual/RESULT.md`, `judge_bench_results` in `minerva.db`, LiteLLM spend logs for the 30 days to 2026-12-30, `intel_amd_bc250_4u_inference_cooling_architecture.md` (S1), `MAC_CPU_MODEL_SHORTLIST.md`.
