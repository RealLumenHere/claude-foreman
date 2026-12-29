# Closed-loop QLoRA to GGUF pipeline for Lumen and the BC-250

*Engineering blueprint, Batch S6, 2026-12-29. Linux and systemd only. Nothing here is deployed. Every test ran in `/scratch/s6-qlora` on Lumen against a throwaway Ollama.*

**Evidence labels.** **[M]** measured on Lumen or `nun1`, for this brief or in the fleet record. **[S]** read in source code or official docs. **[C]** published by others. **[calc]** arithmetic. **[D]** design, not run.

## Bottom line

1. **Do not train yet. Lumen has no usable training set.** Claude wrote 2,974 of the 2,977 worker attempts marked SUCCESS [M], and Anthropic's Usage Policy bars training an AI model on Claude output without its authorization [1]. The other candidate tables fail for other reasons (section 1).
2. **The pipeline works end to end.** A small run on public data went through scrubbing, training, export, gate, promotion and rollback. Held-out accuracy rose from 44.0% to 65.6% [M].
3. **Ship Q8_0 at 4B.** Against the 16-bit model, Q8_0 lost 1 of 125 tasks. Q4_K_M lost 7 with an importance matrix and 27 without [M].
4. **Serve on the BC-250, never train on it.** Train on a rented 24 GB card and do everything else on Lumen.
5. **Promotion is a tag swap, not a restart.** Under constant traffic, one promotion and one rollback caused no errors in 112 requests. The longest wait was 5.4 s; the rollback took 0.3 s [M].

## Corrections to the brief

| Brief assumes | Actual |
|---|---|
| Successful agent traces are training data | Almost all are Claude output, so they are excluded by default |
| Unsloth can train on our AMD hardware | Unsloth says RX 5000 cards, the BC-250's nearest relatives, do not train on Linux [2]. Its installer steers gfx1010 to gfx1012 to CPU PyTorch but omits gfx1013, so a BC-250 with ROCm would get wheels that lack its kernels [3][7] |
| QLoRA suits every 4B to 9B base | Unsloth advises against 4-bit training for Qwen3.5 [4]. Use Qwen3, or 16-bit LoRA |
| `imatrix` helps both targets | llama.cpp ignores it for Q8_0 [6] |
| Ollama can load a LoRA adapter | Current Ollama rejects adapters [5]. Merge first |
| A closed loop retrains itself | The fleet rejected that on 2026-07-21. Section 5 answers each ground |

## 1. Data

### What Lumen holds [M]

| Source | Rows | Problem | Use |
|---|---|---|---|
| Worker attempts (`foreman/_runs`) | 5,073 | 4,797 by Claude. Open-weight models made 185 attempts with no SUCCESS | Exclude |
| `verification_log` | 4,936 | 3,612 clean rows judged by named open-weight models, but each keeps only 500 characters of evidence. No rows since 2026-10-05 | Fix capture, then use |
| `classified_intel` | 27,107 | A keyword matcher labelled 14,415. On the 12,637 model-labelled rows, guessing each source's usual category scores 90.3% | Not worth a model |
| Finished tickets | 5,116 | 4,715 have no recorded author | Exclude |
| Judge benchmark | 155 | Safety test set | Test only, never train |

**First specialist: a claim verifier.** It reads evidence and a claim and returns `{"verdict":"S"}`, `"R"` or `"N"` (supported, refuted, not enough information). The output is short, answers can be checked, and a mistake changes nothing on the fleet. It needs a live consumer first, because the current verify stage has been silent for twelve weeks.

### Capture contract [D]

Log one JSON row per call, at call time:

`id, ts, group, messages (exact, untruncated), target, model, weights_sha256, license, outcome, truncated`

`model` names whoever wrote the label: a human, a probe, a parser or an open-weight model. `outcome` becomes `verified` only when a probe or person confirms it. A worker's own success claim does not count: 344 attempts were classed FALSE_COMPLETE [M]. Check each provider's terms before allowing its labels.

### Curation order

1. **Provenance.** Drop rows with no label author, or an author not on the allow-list.
2. **Outcome and truncation.** Keep only verified rows with complete input.
3. **Secrets.** Run `mask-secrets`, then *drop* any row it touched. Training on masked rows teaches the model the mask. Scan the output with `gitleaks` and fail on any hit.
4. **Personal data.** Replace emails, IP and MAC addresses and phone numbers with tags.
5. **Near-duplicates.** Use MinHash on three-word shingles, threshold 0.85, newest wins, and only when labels match. Near-identical text with *different* labels is the most useful data here. A label-blind version discarded 273 of 1,600 rows; this one discarded 59 [M].
6. **Split.** 70% train, 10% validation, 10% calibration, 10% holdout. Split by group, so one incident never lands in two sets, and give the newest groups to the holdout.
7. **Manifest.** Record counts, drop reasons and a SHA-256 per file.

I planted 17 faulty rows: Claude-authored, unattributed, unverified, truncated, duplicated, one fake token and one with contact details. The script dropped the 16 it should and redacted the contact details [M].

**Holdout rules.** It never leaves Lumen, never feeds the imatrix, and is scored once per candidate. Log each use and replace it after about 20, because repeated selection overfits it.

## 2. Train and export

### Where to train

| Route | Evidence | Use |
|---|---|---|
| BC-250 with ROCm | Needs a patched kernel and a source-built PyTorch, and 16-bit autocast ran 7.7× slower than 32-bit [7]. Unsloth marks this GPU family as lacking bf16 and needing a kernel workaround [3] | No |
| Lumen CPU | Unsloth's CPU backend works: 152 tokens/s on a 0.6B at 16 threads [M]. A 4B would manage about 22, so 3.6M tokens takes about 44 h [calc] | Smoke tests |
| Rented 24 GB card | RTX 4090: $0.89/h on RunPod, about $0.45/h on Vast.ai [8] | **Default** |

Renting is Frank's spending decision; I suggest a $5 cap per run. The rented machine receives the scrubbed train and validation files, a public base model and one script. It gets no fleet credential and no tailnet access. Use a data-center tier, not a stranger's host.

### Which base model

All four are Apache-2.0. Speeds are [calc] for `nun1` at Q8_0, from its measured fit: ms per token = 0.161 × vocabulary (thousands) + 3.39 × weights (GiB). "Fixed" removes the vocabulary term, which is the Ollama stall described in the BC-250 4U brief [9].

| Base | Train as | Q8_0 size | tok/s today | tok/s fixed |
|---|---|---|---|---|
| **Qwen3-4B** | 4-bit QLoRA | 4.0 GiB | 26 | 74 |
| Qwen3-8B | 4-bit QLoRA | 8.1 GiB | 19 | 36 |
| Qwen3.5-4B | 16-bit LoRA, 10 GB | 4.6 GiB | 18 | 64 |
| Qwen3.5-9B | 16-bit LoRA, 22 GB | 9.6 GiB | 14 | 31 |

**Start with Qwen3-4B.** Qwen3.5's 248K vocabulary costs 40 ms per token under the stall, against 24 ms for Qwen3's 152K. The stall also makes Q8_0 cheap: only 6 ms per token slower than Q4_K_M at 4B.

A newer option is training directly on a GGUF. In Unsloth's tests a 4-bit GGUF tracked 16-bit loss more closely than standard 4-bit loading, 0.006 against 0.016 on a 27B [10]. Try it second.

### Training script

```python
# train.py DATA OUT     env: BASE REV BITS RANK STEPS REPLAY
import json, os, sys
from unsloth import FastLanguageModel                 # import before trl
from datasets import Dataset
from trl import SFTConfig, SFTTrainer
E, (data, out) = os.environ.get, sys.argv[1:3]
model, tok = FastLanguageModel.from_pretrained(E("BASE", "Qwen/Qwen3-4B"), revision=E("REV"),
    max_seq_length=2048, load_in_4bit=E("BITS", "4") == "4")
model = FastLanguageModel.get_peft_model(model, r=int(E("RANK", 16)), lora_alpha=int(E("RANK", 16)), lora_dropout=0,
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    use_gradient_checkpointing="unsloth", random_state=3407)
def render(r):                                        # the server must build this exact prompt
    return {"prompt": tok.apply_chat_template(r["messages"], tokenize=False, add_generation_prompt=True, enable_thinking=False),
            "completion": r["target_text"] + tok.eos_token}          # loss on the completion only
load = lambda p: [render(json.loads(l)) for l in open(p)]
rows = load(f"{data}/train.jsonl") + (load(E("REPLAY")) if E("REPLAY") else [])
cfg = SFTConfig(output_dir=f"{out}/ckpt", per_device_train_batch_size=8, num_train_epochs=2, max_steps=int(E("STEPS", -1)),
    learning_rate=1e-4, lr_scheduler_type="cosine", warmup_steps=5, weight_decay=.01, optim="adamw_8bit",
    eval_strategy="steps", eval_steps=50, save_strategy="no", seed=3407, report_to="none", max_length=2048)
SFTTrainer(model=model, processing_class=tok, args=cfg, train_dataset=Dataset.from_list(rows).shuffle(3407),
           eval_dataset=Dataset.from_list(load(f"{data}/val.jsonl"))).train()
model.save_pretrained(f"{out}/adapter"); tok.save_pretrained(f"{out}/adapter")
model.save_pretrained_merged(f"{out}/merged", tok, save_method="merged_16bit")
```

Pin the base by commit (`REV`) and Python packages by lock file. Load safetensors only.

### Protecting what the model already knows

Use these in order, and measure after each:

1. **Low rank, short training.** Rank 16, at most two epochs. Drop to rank 4 or 8 if retention falls.
2. **Replay.** Mix in about 10% general prompts answered by the *base model itself*. An ICML 2026 abstract reports forgetting of 0.352 with no replay, 0.142 with 100 real examples and 0.070 with 100 self-generated ones [11]. Self-generated replay also avoids licence questions.
3. **KL penalty.** A term that holds the tuned model's probabilities near the base's. A 2026 method applies it only to non-target words [12]. It needs a custom loss, so keep it for last.

The evidence conflicts. A tutorial on Qwen3-0.6B found that 20% replay *hurt* retention while rank 4 helped [13]. In my run, rank 16 without replay went from 45 to 44 correct out of 60 general questions [M].

**GRPO** (reinforcement learning against a scoring function) comes after supervised training stalls, and only where code can score the answer. Do not use it to teach JSON shape: grammar-constrained output gives that free, and the untuned 0.6B already produced exact JSON on 123 of 125 tasks [M].

### Export script

```bash
# export.sh MERGED TRAIN OUT      BIN and REPO point at one pinned llama.cpp build
python $REPO/convert_hf_to_gguf.py $1 --outtype bf16 --outfile $3/bf16.gguf
# calib.txt = 400 rendered TRAIN rows, prompt plus answer. Never validation, calibration or holdout.
$BIN/llama-imatrix -m $3/bf16.gguf -f $3/calib.txt -o $3/imatrix.gguf --parse-special -c 512 --chunks 120
$BIN/llama-quantize --imatrix $3/imatrix.gguf $3/bf16.gguf $3/Q4_K_M.gguf Q4_K_M
$BIN/llama-quantize $3/bf16.gguf $3/Q8_0.gguf Q8_0
(cd $3 && sha256sum *.gguf > SHA256SUMS)
```

`--parse-special` matters: without it, chat markers are read as plain text. The matrix took 3.2 minutes on Lumen for the 0.6B [M], so about 22 for a 4B [calc]. The llama.cpp bundled with Unsloth on `nun1` has no `llama-imatrix`, so run this step on Lumen.

### Smoke result [M]

Qwen3-0.6B, 16-bit LoRA on CPU, 60 steps in 8 minutes, public human-labelled claims (VitaminC), 125 held-out tasks:

| Build | Size | Accuracy | Lost / won vs 16-bit | Calibration error |
|---|---|---|---|---|
| Untuned Q8_0 | n/a | 44.0% | n/a | 0.315 |
| Tuned 16-bit | 1,198 MB | 65.6% | n/a | 0.085 |
| **Tuned Q8_0** | 639 MB | 65.6% | 1 / 1 | 0.082 |
| Tuned Q4_K_M, imatrix | 397 MB | 61.6% | 7 / 2 | 0.099 |
| Tuned Q4_K_M, plain | 397 MB | 52.8% | 27 / 11 | 0.147 |

Trust the ordering, not the size of the gaps: small models usually suffer more from 4-bit.

### Fit on the BC-250

Plan on 13 GiB for weights plus cache [9]. Two Qwen3-4B builds at Q8_0, each with an 8K q8_0 cache, need 9.2 GiB [calc], so old and new can overlap during a swap. A busy co-tenant slows its neighbour about 4× [9], so keep the overlap short.

## 3. Regression gate

The gate runs on the target node through the same Ollama API that production uses, so it tests the real template, backend and quant. Temperature is 0, the seed is fixed, and requests run one at a time. On CPU, a repeat run matched on all 125 answers and confidences [M].

Thresholds are starting values [D].

| Check | Pass rule | What it catches |
|---|---|---|
| Prompt parity | Server and training token counts match on every row | Template drift |
| Exact schema | Unconstrained output equals the canonical JSON, every row | Damage that a grammar would hide |
| Critical tasks | None lost | Known failures returning |
| Accuracy | Not lower, and the 90% interval's lower end is above −2 points | Broad regression |
| Trivial baseline | At least 5 points above always guessing the top label | Pointless models |
| Calibration (ECE) | At most 0.10, and within 0.02 of the incumbent | Confident errors |
| Latency | p95 within 1.10× of the incumbent | Slow builds |
| Retention | At most 2 points lost on general questions | Forgetting |

ECE, expected calibration error, is the gap between stated confidence and actual accuracy, here over five equal-sized bins.

**"Zero regression" needs a definition.** Even Q8_0 of the *same* weights changed two of 125 answers, so a literal zero-change rule would reject harmless builds. Zero loss therefore applies to the critical set, and an interval covers the rest. The gate failed the imatrix Q4_K_M build against Q8_0: it lost three critical tasks [M].

**Size the sets first.** Holdout rows needed ≈ (1.645 ÷ margin)² × share of answers that change. At a 2-point margin and 10% changed, that is 677 [calc]. Losing none of *k* critical tasks still allows a true loss rate near 3 ÷ *k*: 60 tasks bound it at 5%. Critical tasks must be ones the incumbent gets right. My untuned model got 0 of 23, so that check passed for free.

**Confidence.** Take the probability of the label token and rescale it across the allowed labels. Ollama 0.34.4 returns these values alongside a JSON schema, but from *before* the schema filter: forbidden tokens appear among the alternatives [M]. Fit one temperature on the calibration split, since fine-tuning can itself worsen calibration [14].

**Shadow stage [D].** After the offline gate, replay at least 200 of the previous day's logged requests overnight and have a probe or person settle each disagreement. LiteLLM 1.83.10 can mirror live traffic with `silent_model` [S], but on a single blade that doubles load and can evict the live model. Newer LiteLLM also ships a shadow evaluator whose judge defaults to `anthropic/claude-sonnet-5` [15]. Leave it off, or name a local judge.

## 4. Rollout and rollback

Each role has three tags: `:cand`, `:live` and `:prev`. LiteLLM always points at `:live`, so no promotion restarts the gateway. `ollama cp` writes a temporary file and renames it over the old manifest, and Ollama tracks running models by weights file [5], so requests in progress finish on the old build.

```text
# Modelfile (stage replaces @GGUF@)
FROM @GGUF@
TEMPLATE """{{ range .Messages }}<|im_start|>{{ .Role }}
{{ .Content }}<|im_end|>
{{ end }}<|im_start|>assistant
<think>

</think>

"""
PARAMETER stop "<|im_end|>"
PARAMETER temperature 0
PARAMETER num_ctx 2048
```

```bash
# model-promote ROLE promote|rollback    (core; the full script adds stage, check, status, locking and a log)
promote)  c=$(blob "$role:cand")                                          # SHA-256 of the weights
          jq -e --arg c "$c" '.verdict=="PASS" and .blob==$c' "$S/gate.json" || exit 3
          golden cand || exit 4                                           # exact answers; also loads the model
          l=$(blob "$role:live"); [ -z "$l" ] || ollama cp "$role:live" "$role:prev"
          ollama cp "$role:cand" "$role:live"
          [ "$(blob "$role:live")" = "$c" ] && golden live || { ollama cp "$role:prev" "$role:live"; exit 5; } ;;
rollback) ollama cp "$role:prev" "$role:live" ;;
```

```ini
# model-promote@.service; model-rollback@.service is the same with "rollback"
[Service]
Type=oneshot
StateDirectory=model-promote
ExecStart=/usr/local/bin/model-promote %i promote

# model-canary@.service; its timer runs every 5 min for 24 h after a promotion
[Unit]
OnFailure=model-rollback@%i.service
[Service]
Type=oneshot
ExecStart=/usr/local/bin/model-promote %i check
```

One-command rollback, once installed (it needs passwordless `sudo` on `nun1`, which I could not confirm while the node was off):

```bash
ssh lumen@192.168.8.160 'ssh nun1 sudo systemctl start model-rollback@claimcheck'
```

### Drill results [M]

| Attempt | Result |
|---|---|
| Promote with no gate file, another build's gate, or a failed gate | Refused, three of three |
| Promote a bad build with a forged PASS | Refused by the golden set; `:prev` untouched |
| Promote, then roll back, under constant traffic | 112 of 112 correct |
| Overwrite `:live` directly, bypassing the script | Canary failed and systemd rolled back |

An early version saved `:prev` before the golden check, so a refused build could erase the rollback target. The order above is the fix.

### Rules

- **Golden tasks** must be ones both builds answer correctly, or a rollback fails its own canary.
- **Ollama on `nun1` listens on every interface with no password** [M], so any host that can reach it can move a tag. Consumers should check the served weights hash and fail closed, as `JUDGE_MODEL_IDENTITY.json` does for the judge.
- **No fallbacks on this route.** LiteLLM has a wildcard `anthropic/*` entry. A specialist that is down should fail loudly, not turn into a paid call.
- **No Anthropic call in any stage.** Labels, training, gate, canary and serving all run without one.
- **Retention.** Keep the last five builds with their manifests and hashes.

## 5. Answers to the July rejection

| Ground for rejection | Answer here |
|---|---|
| Training on the blade is not viable | None happens there |
| A model learning from its own successes degrades | Its own output is never a label |
| Unattended retraining | Every run starts from a ticket; no timer trains |
| Restarts of production | No restart; a tag moves |
| Live swaps without tests | Gate tied to a weights hash, golden set, canary, automatic rollback |
| `curl \| sh` installs | Pinned packages, pinned base commit, safetensors only |

The loop closes through verified outcomes, not through the model grading itself.

## 6. Order of work

1. **Capture.** Ship the logging contract and give the verifier a live consumer. Done at 1,500 verified, untruncated rows.
2. **Test sets.** Freeze about 700 holdout rows and 60 critical tasks *before* any training.
3. **Baselines.** Score the top-label guess, the untuned base with a good prompt, and today's incumbent.
4. **One rented run** of Qwen3-4B, after Frank approves the spend. Done when the gate passes on `nun1`.
5. **First promotion** with someone watching, then hand over to the units.

**Stop rule:** if a well-prompted base comes within 5 points of the tuned model, ship the prompt instead.

## What this does not establish

- No 4B to 9B model was trained and no GPU was rented. Run time and cost are unmeasured.
- The smoke run used 16-bit LoRA. The 4-bit loading path was not exercised.
- Nothing ran on the BC-250. `nun1` was powered off for a separate drill, so repeatability and latency under Vulkan are open.
- 125 holdout tasks is too few for a real promotion.
- The policy reading is mine, not legal advice. A March 2026 Anthropic help page allows some narrow classifiers [16]; the December policy lists no such exception. Ask Anthropic for written permission before using any Claude-written row.

Full tested scripts, scores and logs: `/scratch/s6-qlora` on Lumen (not backed up).

## Sources

Read 2026-12-28 and 29. [1] anthropic.com/legal/aup, effective 2026-12-08. [2] unsloth.ai/docs/get-started/install/amd. [3] Unsloth source b0ea4651: `install.sh`, `device_type.py`. [4] Unsloth's Qwen3.5 guide, through two third-party summaries. [5] Ollama source 7da54c3: `create.go`, `manifest.go`, `sched.go`. [6] llama.cpp source e7cf044: `ggml-quants.c`. [7] github.com/akandr/bc250-rocm. [8] promptquorum.com and aliteq.com price pages, December 2026. [9] `intel_amd_bc250_4u_inference_cooling_architecture.md`. [10] unsloth.ai GGUF training guide. [11] icml.cc/virtual/2026/68350 (abstract). [12] arXiv:2605.29498 (abstract). [13] machinelearningmastery.com, forgetting tutorial. [14] arXiv:2505.20903 (excerpt). [15] LiteLLM source ae20caf: `auto_router_endpoints.py`. [16] support.claude.com article 12326764.
