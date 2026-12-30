# DSPy prompt optimization, composite metrics and trace-to-JSONL distillation

*Batch F5, 2026-12-28. Nothing here is deployed.*

**Evidence level.** "Measured" means run for this brief in a 2-vCPU, 7 GB Linux sandbox with a stub model: DSPy 3.5.1, GEPA 0.1.4, Phoenix 23.4.0, MLflow 3.19.0 and LiteLLM 1.83.10, the version live on Lumen. "Read in source" means the installed package code. Papers were read as extracts, some partial. No optimizer was run on a fleet model.

## Bottom line

1. **Optimize only prompts with measurable headroom.** On small models, published results run from +29 points to -40. Strong prompts rarely improve.
2. **Selection needs about 200 validation items.** Simulated: the best of 10 prompts on 50 items looks 9.1 points better than the seed and is really 2.2 better. In 17% of runs it is worse.
3. **DSPy has two fail-open traps.** A metric returning `dspy.Prediction(score=0)` gets its rejected outputs accepted as demos, and a dead judge scores as zero without stopping GEPA.
4. **Use MLflow for the trace store**, on loopback, with job execution off. It stores spans before acknowledging them and types LiteLLM 1.83.10 calls correctly. Phoenix has the better trace view but lost acknowledged spans in every shutdown test.
5. **Export per winning call, not per trace.** In the test, half the LLM calls inside passing traces were failed attempts.

## Corrections to the brief

| Brief | Actual state |
|---|---|
| Trace-to-JSONL "self-evolution" | The state store rejects unattended retraining and live MIPROv2 rewrites (`bc250.training_and_autoevolve_assessment`, 2026-07-21). It allows offline, human-approved optimization, which this brief designs |
| QLoRA on the fleet | No CUDA GPU is on record, so this pipeline ends at JSONL. `intel_unsloth_qlora_gguf_closed_loop_pipeline.md` covers training |
| Add a tracing stack | Langfuse was retired 2026-10-14: about 3 GB of RAM, 25 GB of disk and no readers. A replacement should have a named reader |

## 1. When compilation pays, and when it overfits

### Published results on small models

| Study | Setup | Result |
|---|---|---|
| GEPA paper [1] | Qwen3-8B, six tasks, 45 to 300 validation items | Mean 45.2 baseline, 47.8 MIPROv2, 54.9 GEPA. MIPROv2 fell below baseline on three of six |
| Guarded routing [2] | Seven models, 0.8B to 9B, single runs | Granite 4 Tiny 54.3 to 83.1. Qwen3.5-4B: nothing beat the plain prompt. Qwen3.5-2B lost 9 to 20 points. Qwen3.5-0.8B ranged from -40 to +7. GEPA was never best |
| Table fact checking [3] | Qwen3-8B to 32B, Gemma3 | MIPROv2 with chain of thought: +2 to +3 on Qwen3-8B. Direct prediction on 8B: flat or worse. SIMBA strongest on ReAct |
| Narrow tasks [4] | Qwen3 0.6B to 4B, 17 tasks | LoRA passes the best few-shot prompt at about 50 labelled examples. GEPA was not competitive overall |
| Low-data study [5] | gpt-4o-mini, 30 training items | GEPA cut GSM8K-Hard from 62.4 to 34.0. MIPROv2 went from 71.1 to 68.9, inside its error bars |

None of these optimized a 26B to 35B mixture-of-experts model. The nearest is dense Qwen3-32B [3], so that range is unproven.

**It tends to pay when** failures are about format or missed instructions, the program has several steps (HotpotQA rose from 42.3 to 62.3 under GEPA [1]), or the metric can say why an output failed.

**It tends to fail when** the seed prompt is already strong, the task is one-shot classification on an 8B model, or the training set is around 30 items. With 50 or more clean labels on one narrow task, fine-tuning is stronger [4].

### How small dev sets mislead

An optimizer keeps the candidate with the highest dev score, and part of that score is luck. Simulated with a 70% seed and ten candidates whose true accuracy varies by 3 points:

| Validation items | Gain shown | Real gain | Winner worse than seed |
|---|---|---|---|
| 20 | 12.7 | 1.5 | 24% |
| 50 | 9.1 | 2.2 | 17% |
| 100 | 7.1 | 2.9 | 10% |
| 200 | 6.0 | 3.5 | 5% |
| 500 | 5.2 | 4.0 | 2% |

More candidates widen the gap: at 50 items, 40 candidates overstate the winner by 9.0 points against 6.8 for ten. In practice, GEPA's training score beat its test score by 8.5 to 12.9 points with 5 examples and 1.2 to 2.4 points with 200 [4].

Confirming a gain takes an untouched test set. If the two prompts disagree on 15% to 25% of items, a paired test with 80% power needs 116 to 194 items for a 10-point gain and 469 to 783 for a 5-point gain.

### Choosing an optimizer (defaults read in source)

| Optimizer | Picks its winner on | Use it for |
|---|---|---|
| BootstrapFewShotWithRandomSearch | Your validation set, 19 candidates | First try with 30 to 100 examples. Best on four of seven models in [2] |
| MIPROv2 | Validation set. If you pass none, it takes 80% of the training set and leaves 20% for demos | One or two chain-of-thought steps with a stable metric |
| SIMBA | The full training set, minimum 32 items | Tool-using programs, with your own held-out check |
| GEPA | Validation set. If you pass none, it reuses the training set and warns that this overfits | Multi-step programs with explanatory feedback and a strong reflection model |
| ReAnchor (experimental) | Training set with a fold check | Fitting routing and triage thresholds, not wording |

**Cost.** GEPA's `light` preset budgets 780 rollouts for one predictor and 100 validation items. At qwen3:8b's recorded 25.6 tokens per second on nun1 and 300 output tokens each, that is about 2.5 hours of decoding. nun1 also serves `lumen/judge`, so search when idle.

### Protocol

1. Record the seed prompt, a chain-of-thought version and a three-demo version. If one meets the bar, stop.
2. Split by task into train, validation (200) and test (at least 200). Hash the test inputs and keep them out of every later step.
3. Run one optimizer with two seeds. Different winners mean the result is noise.
4. Score the winner and the seed once on the test set, paired and uncached.
5. Promote only if the interval on the difference excludes zero and no gate pass rate drops. Frank approves. The old prompt stays as the rollback.
6. Recompile when the model changes. A compiled prompt belongs to one model, quantization and adapter.

## 2. A composite metric that fails closed

The score is `product(gates) x sum(weight x grade)`. Each gate is 0 or 1, so one failure zeroes the result whatever the judge thinks. The judge runs only on outputs that passed.

```python
# f5_metric.py
import math, re
import dspy

GATES = {   # each returns None to pass, or the reason it failed
    "schema": lambda g, p: None if isinstance(p.get("brief"), str) and p.brief.strip() else "brief is missing or unparsable",
    "length": lambda g, p: None if 8 <= len(p.brief.split()) <= 700 else f"{len(p.brief.split())} words, need 8 to 700",
    "citations": lambda g, p: None if len(cited(p.brief)) >= 3 else f"{len(cited(p.brief))} distinct citations, need 3",
    "resolves": lambda g, p: None if cited(p.brief) <= set(range(1, len(g.sources) + 1)) else "cites a source that was not supplied",
}
RUBRIC = {   # criterion: (weight, levels from worst to best)
    "accuracy": (0.7, ["contradicts a source", "claims no source supports", "minor imprecision", "every claim supported"]),
    "usefulness": (0.3, ["does not answer", "partial answer", "answers with gaps", "answers fully"]),
}

def cited(text):
    return {int(n) for n in re.findall(r"\[(\d+)\]", text or "")}

class Grade(dspy.Signature):
    """Grade the brief on one criterion against the sources. Ignore its length and formatting."""
    criterion: str = dspy.InputField()
    levels: str = dspy.InputField()
    sources: str = dspy.InputField()
    brief: str = dspy.InputField()
    level: int = dspy.OutputField(desc="the number of the matching level")

class CompositeMetric:
    def __init__(self, judge_lm):
        self.judge_lm, self.outages = judge_lm, 0

    def grade(self, gold, pred, criterion, levels):
        plain = re.sub(r"[*_#`>|]", "", pred.brief)             # style bias: judge plain text
        idx, votes = list(range(len(levels))), []
        for order in (idx, idx[::-1], idx[2:] + idx[:2]):       # option-order bias: three orderings
            menu = "\n".join(f"{i}: {levels[i]}" for i in order)
            with dspy.context(lm=self.judge_lm, trace=[]):
                v = dspy.Predict(Grade)(criterion=criterion, levels=menu, sources="\n".join(gold.sources), brief=plain).level
            if v not in idx:
                raise ValueError(f"judge returned level {v}")
            votes.append(v / idx[-1])
        return sum(votes) / len(votes)

    def evaluate(self, gold, pred):
        """Return (score, parts, reasons). Any failed or crashed gate makes the score exactly 0."""
        failed = []
        for name, gate in GATES.items():
            try:
                why = gate(gold, pred)
            except Exception as e:
                why = f"gate crashed ({type(e).__name__})"
            if why:
                failed.append(f"{name}: {why}")
        if failed:
            return 0.0, {}, failed                              # no judge call is spent
        try:
            parts = {c: self.grade(gold, pred, c, lv) for c, (_, lv) in RUBRIC.items()}
        except Exception:
            self.outages += 1                                   # run is void, see below
            raise
        score = math.fsum(w * parts[c] for c, (w, _) in RUBRIC.items())
        worst = min(parts, key=parts.get)
        return round(score, 4), parts, [f"{worst} is the weakest criterion at {parts[worst]:.2f}"]

    def as_float(self, gold, pred, trace=None):                 # MIPROv2, BootstrapFewShot*, SIMBA
        return self.evaluate(gold, pred)[0]

    def as_feedback(self, gold, pred, trace=None, pred_name=None, pred_trace=None):   # GEPA
        score, parts, why = self.evaluate(gold, pred)
        return dspy.Prediction(score=score, feedback="; ".join(why), objective_scores={"gates": float(bool(parts)), **parts})
```

Measured: this ran under MIPROv2, SIMBA and GEPA. Missing, null, wrong-typed, under-cited and mis-cited outputs all scored exactly 0.

### Traps found while testing

| Trap | Measured | Fix |
|---|---|---|
| `Prediction(score=0)` is truthy | BootstrapFewShot, which MIPROv2 uses, accepted 4 of 4 demos from gate-failed outputs. A bare 0.05 was accepted too | Return a float, and always set `metric_threshold` (0.8 here) |
| A judge outage looks like a bad prompt | Three outages in six items scored 50.0. GEPA with a dead judge finished normally | Discard any run where `metric.outages > 0`. Pass `max_errors=1` to MIPROv2 |
| The cache hides latency and tokens | A repeat call took 1.3 ms and reported empty usage | Gate p95 latency at promotion only, uncached, on the target node |
| `openai/` models call `/v1/responses` | The stub returned 404 | Set `model_type="chat"` |
| With no adapter set, a failed parse is retried in a second format | Two LLM calls per step | Set the adapter explicitly |

If few outputs pass the gates at the start, MIPROv2 and SIMBA see mostly zeros. Fix the format first, or use GEPA, whose feedback names the failed gate. Partial credit for failed gates reopens the first trap.

### Making the judge trustworthy

- **Style.** The largest bias in [6] was a preference for markdown over the same content in plain prose. Its abstract and results disagree on the size. The code strips markdown first.
- **Option order.** Judges favour certain positions in a rubric. Reordering it flipped the top candidate on 15% to 41% of prompts. Three balanced orderings, as coded, recovered 70% of the gain [7].
- **Verbosity.** The direction depends on the judge: +0.44 for Llama 3.3-70B, -0.12 for Claude Sonnet 4 [6]. Keep length in a gate. Then pad 30 good outputs with filler and reject the judge if scores rise.
- **Noise.** Repeated judgments flipped 13.6% of the time on average, falling to 2.8% and 7.9% at temperature 0 [8].

Before the judge's grade counts, compare it with 100 or more human-labelled outputs, using the agreement protocol in `intel_calibrated_small_model_semantic_routing.md`. The live judge model, qwen2.5-coder:7b, gave 8 false allows in 98 as an approval judge, so it should not grade training data.

### Running it without Anthropic spend

- **Task model:** `nun1-qwen3-8b` or another local rung.
- **Reflection model:** `deepseek-v4-pro`.
- **Judge:** one pinned open-weight model from a different family than both. gpt-oss-120b showed almost no option bias in [7], but the gateway's Groq rung is capped at 8,000 tokens a minute, too slow for a search. Use an OpenRouter route.
- **Key:** a scoped LiteLLM key that lists only those models and sets `disable_fallbacks` in its metadata (read in source, untested). Without it, a rate limit can swap the judge mid-run. The scope also shuts out the gateway's `anthropic/*` route.

## 3. Phoenix and MLflow on one Linux host

Both received identical six-span agent traces over OTLP/HTTP into SQLite.

| | Phoenix 23.4.0 | MLflow 3.19.0 |
|---|---|---|
| License | Elastic 2.0, no hosting for third parties | Apache 2.0 |
| Owner | Dynatrace since 2026-10-01, which says Phoenix stays open source [9] | Linux Foundation project |
| OTLP ingest | HTTP and gRPC | HTTP |
| Memory at idle | 493 MB, one process | 406 MB with job execution off, 1.9 GB and 11 processes by default |
| Storage rate | About 165 spans/s | About 1,050 spans/s |
| Server CPU per 1,000 spans | 5.8 s | 0.85 s |
| Killed right after acknowledging 1,800 spans | 0 survived (two runs) | 1,800 survived (one run) |
| Normal stop after the same burst | 300 to 440 lost (three runs) | Not tested |
| Added time per two-call DSPy program | 2.5 ms | 3.7 ms |
| Export of 12,000 spans | 17.1 s | 9.1 s |

Speed is not the issue: Langfuse's busiest week on record averaged one trace every 11 seconds. Durability is. Phoenix acknowledges a batch, queues it in memory and drains for at most 5 seconds on shutdown.

### Reading a trace

Phoenix is easier to follow. It nests each LLM call under the adapter that made it, so a failed parse and its wasted call form one red branch. MLflow lists format, call and parse as siblings, leaving the reader to pair them.

### LiteLLM 1.83.10 compatibility

| Callback and backend | What arrived |
|---|---|
| `otel` to Phoenix | Spans of unknown kind. Project token total: 0 |
| `arize_phoenix` to Phoenix | LLM spans with messages. Two nested spans each carry the full token count, so summing spans doubles usage. Phoenix's own project total was right |
| `otel` to MLflow | One LLM span with input, output and correct tokens |

- All three continued the caller's `traceparent`. Join scores by trace ID, because LiteLLM strips client tags unless the key allows them.
- Median added latency was 0.5 to 2.2 ms per request.
- The live container has the OTLP exporter but not the `mlflow` package, so `otel` needs no image change and the native `mlflow` callback would.
- Prompts and responses are captured by default. LiteLLM's OpenTelemetry v2 captures none [10], but 1.83.10 lacks it.

### Recommendation

Run MLflow for optimization and evaluation runs only, not for all gateway traffic:

```bash
MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false mlflow server --host 127.0.0.1 --port 5000 --workers 1 \
  --backend-store-uri sqlite:////data/lumen/mlflow/mlflow.db --artifacts-destination /data/lumen/mlflow/artifacts
```

The gateway container cannot reach loopback. For gateway spans, bind the Docker bridge address instead. Start Phoenix by hand to study a deep trace. Remove MLflow after 30 days without an export or review.

## 4. From traces to training JSONL

Traces are selected whole, but the training row is the LLM call that worked. After each run, call `mlflow.log_feedback` with the `composite` score and `mlflow.set_trace_tag` with `f5.gate` and `f5.metric`. The root span must carry the ticket and sources. Turn tracing off while the judge runs, or its calls become traces too. The exporter filters on all three values, then reruns the gates.

```python
# f5_export.py
import collections, hashlib, json, subprocess
from pathlib import Path
import mlflow
from dspy import Example, Prediction
from f5_metric import GATES

def has_secret(s):
    """True if the fleet filter would change the text. Raises if the filter is missing."""
    return subprocess.run(["mask-secrets"], input=s, capture_output=True, text=True, check=True).stdout != s

def digest(x):
    return hashlib.sha256(" ".join(str(x).lower().split()).encode()).hexdigest()[:16]

def text(message):
    return "".join(p.get("text", "") for p in message["parts"])

def winning_calls(spans):
    """Per predictor, the LM call whose output parsed. Earlier calls are failed attempts."""
    for pred in (s for s in spans if s.span_type == "LLM"):
        kids = sorted((s for s in spans if s.parent_id == pred.span_id), key=lambda s: s.start_time_ns)
        calls = [s for s in kids if s.span_type == "CHAT_MODEL"]
        if calls and kids[-1].span_type == "PARSER" and "OK" in str(kids[-1].status.status_code):
            yield calls[-1]

def to_messages(call):
    prompt = call.inputs["prompt"]
    head = [{"role": "system", "content": prompt["system"]}] if prompt.get("system") else []
    turns = [{"role": m["role"], "content": text(m)} for m in prompt["messages"]]
    return head + turns + [{"role": "assistant", "content": text(call.outputs["message"])}]

def export(experiment, out, heldout, teachers, bar=0.8, per_task=2, metric="v1"):
    exp = mlflow.get_experiment_by_name(experiment).experiment_id
    where = f"feedback.composite >= {bar} AND tag.`f5.gate` = 'pass' AND tag.`f5.metric` = '{metric}'"
    client, token, drop = mlflow.MlflowClient(), None, collections.Counter()
    seen, used, rows = set(), collections.Counter(), {"train": [], "valid": []}
    while True:
        page = client.search_traces(locations=[exp], filter_string=where, max_results=100, page_token=token)
        for tr in page:
            root = next(s for s in tr.data.spans if s.parent_id is None)
            task = digest(root.inputs["ticket"])
            gold, pred = Example(**root.inputs), Prediction(**root.outputs)
            calls = list(winning_calls(tr.data.spans))
            msgs = [to_messages(c) for c in calls]
            reason = (
                "gate failed on re-run" if any(g(gold, pred) for g in GATES.values()) else
                "in dev or test set" if task in heldout else
                "secret found" if has_secret(json.dumps(msgs)) else
                "teacher not allowed" if any(c.model_name not in teachers for c in calls) else
                "no parsed call" if not calls else
                "task quota" if used[task] >= per_task else
                "duplicate" if digest(msgs) in seen else None)
            if reason:
                drop[reason] += 1
                continue
            seen.add(digest(msgs))
            used[task] += 1
            split = "valid" if int(task, 16) % 10 == 0 else "train"     # split by task, never by row
            rows[split] += [({"messages": m}, {"trace": tr.info.trace_id, "span": c.span_id, "model": c.model_name, "task": task})
                            for m, c in zip(msgs, calls)]
        token = page.token
        if not token:
            break
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    for split, pairs in rows.items():
        (out / f"{split}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r, _ in pairs))
        (out / f"{split}.provenance.jsonl").write_text("".join(json.dumps(p) + "\n" for _, p in pairs))
    return {k: len(v) for k, v in rows.items()}, dict(drop)
```

Measured on 60 traced two-step runs, with `mask-secrets` stubbed: 44 passed scoring and 36 survived export, giving 72 rows. Drops: two held-out tasks, five duplicates, one planted API key. All training rows loaded with `datasets` and rendered through the Qwen3-4B chat template. Exporting every LLM call would have added 72 unparsable ones.

### Why the filters look like this

- **Do not raise `bar` to chase quality.** For LoRA on a 7B coder, doubling the data from 500 to 1,000 trajectories cut loss by about 12.7%. Picking the best-scored ones gained under 1% at those sizes and 3.6% at 2,000. Keeping only resolved trajectories did not beat random [11]. The gates are here for correctness and safety.
- **Do not lose the hard tasks.** In one benchmark, 67% of failed GPT-4o trajectories had made over half of the required tool calls correctly [12]. Where a task type's pass rate is low, have the teacher repair the failures and gate them again.
- **Keep the student out of `teachers`.** Training a model on its own outputs is the collapse risk behind the 2026-07-21 rejection. Keep Claude out too: that companion brief found its output barred from training, and most worker traces are Claude's. Check other providers' terms.
- **Drop secrets, never redact them.** The code drops any trace that `mask-secrets` would change. Scan the finished file with `gitleaks` too.
- **Native tool calls need one more step.** Qwen3's template accepted `arguments` as a string or an object, but others may not. Render and read ten rows.

### Handing over to Unsloth

- The `messages` format loads directly. Train on assistant responses only.
- Unsloth advises against 4-bit QLoRA on any Qwen3.5 model, dense or MoE [13]. For Qwen4-35B-A3B it lists a 41 to 42 GB peak for NF4, and 8 GB of VRAM plus 32 GB of RAM for GGUF LoRA with offloading. It also warns against 8-bit AdamW on MoE models [14].
- Freeze the prompt before exporting and serve the adapter with that same prompt. Adding a GEPA prompt on top of a LoRA cost 7.5 to 21.3 points [4].
- Gate the adapter on the untouched test set with the section 2 metric. Check tool-call format separately: in [11] none of 16 fine-tuned configurations got it right.

## Suggested first step

Pick one prompt that often fails and has a deterministic check, such as research synthesis. Label 100 outputs, calibrate the judge, then test random search and GEPA against the seed. Stand up MLflow only if that shows a real gain.

## What this brief does not establish

- Whether any fleet prompt improves.
- Backend behaviour on Lumen, on Postgres or under concurrent load.
- That an Unsloth run succeeds on the exported file.

## Sources

1. Agrawal et al., "GEPA", ICLR 2026, arXiv:2507.19457.
2. Guarded query routing with small models, arXiv:2607.24801.
3. Instruction optimization for tabular fact verification, arXiv:2602.17937.
4. "When Does Fine-Tuning Overtake Prompting?", arXiv:2612.05231.
5. "MAGE", arXiv:2607.11944.
6. Soumik, "Judging the Judges", arXiv:2604.23178.
7. Rubric position bias and balanced permutation, arXiv:2602.02219.
8. "The Coin Flip Judge?", arXiv:2606.13685.
9. Dynatrace, dynatrace.com/news/blog/dynatrace-completes-acquisition-of-arize.
10. LiteLLM, "OpenTelemetry v2", docs.litellm.ai/docs/observability/opentelemetry_v2.
11. Trajectory data curation for LoRA fine-tuning, arXiv:2607.17205.
12. "PROOF-Gen", arXiv:2608.23911 (excerpt).
13. Unsloth, Qwen3.5 fine-tuning guide, unsloth.ai/docs (excerpt).
14. Unsloth, Qwen4 fine-tuning guide, unsloth.ai/docs/models/qwen4/train.
