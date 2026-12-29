# Calibrated small-model semantic routing and multi-rater evaluation for autonomous work queues

*Research brief, batch F1, 2026-12-28. Methodology only: no benchmark ticket text was read or quoted.*

**Evidence level.** Sources were read on 2026-12-28; those read in part or as abstracts are marked. Figures labelled "simulated" or "computed" come from Monte Carlo runs and exact binomial calculations written for this brief. The code in section 4 was executed on the target host's system Python against synthetic data, and host facts were checked live the same day.

## Bottom line

- An ECE of 0.14 measured on 180 single-rater tickets says little about the model. Simulated: a perfectly calibrated six-class router shows a binned ECE near 0.05 at n=180 from estimator bias alone, and near 0.10 once 10% of gold labels are wrong. Non-monotonic confidence buckets appear in 86% to 99% of such runs. Relabel first, then judge calibration.
- Calibration does not buy precision. A `min_confidence` gate works only as well as confidence ranks errors, and a monotone recalibration leaves the risk-coverage curve where it was [9]. The guarantee has to come from a threshold certified on held-out labels.
- At 95% confidence, certifying a selective error rate of at most 10% takes at least 29 accepted calibration tickets with zero errors; 5% takes 59; 1% takes 299. A pool of 180 tickets supports a 10% budget, not a 1% one.
- A model that may only veto rule firings cannot add a false positive. A model that adds routes where rules abstain keeps precision at or above the rules-only level only when its own certified precision is at least as high.
- For a fixed label set with a few dozen labelled examples per class, an encoder is the default: probabilities come from logits, CPU latency is tens to low hundreds of milliseconds, and accuracy matches or beats prompted generative models on most classification benchmarks [11][12][13][14]. Keep a 4B to 9B generative router for unseen labels and encoder abstentions.

## 1. Why confidence scores fail, and where encoders win

### Three sources of a bad calibration reading

**The estimator.** Binned ECE is a biased estimator on small samples, and the bias is upward and largest for well-calibrated models [5]. Simulated with six classes, mean confidence 0.83 and n=180: a perfectly calibrated model scores 0.050 on average with ten equal-width bins (95th percentile 0.078) and 0.061 with fifteen. Its per-bin accuracies are non-monotonic in 86% of runs with ten bins and 99% with fifteen. At this size, use five equal-mass bins, report a bootstrap interval, and prefer a debiased estimator [5][6].

**The labels.** Every gold-label error on a ticket the model routed correctly is scored as a confident mistake. Simulated: the same model reads 0.068 with 5% label noise, 0.099 with 10% and 0.133 with 15%. Curated public test sets average at least 3.3% label errors [26]; a single-rater set has no measured rate.

**The model.** An encoder in the 150M class (ModernBERT-base has 149M parameters [15]) fine-tuned on a few hundred examples can drive training loss toward zero and sharpen its logits beyond what held-out accuracy supports. This is testable: fit one temperature on held-out logits, and a value well above 1 confirms overconfidence. Pretrained encoders with adequate in-domain data are close to calibrated out of the box, and a single temperature reduces the remaining error further [7].

### Generative confidence is harder to trust

- *Verbalized confidence* is overconfident and clusters on a few round values; sampling-consistency scores do better [8], at the price of several generations per ticket. For 0.5B to 14B open models, Shen shows that a temperature cannot repair confidence that stays above one half while accuracy sits below it, a floor reached by 8 of 22 model-task pairs, and that Platt scaling brings ECE as low as 0.02 [9].
- *Token probabilities* depend on which string is scored, at which position and under which context [10]. Ollama's schema-constrained output works by turning the schema into a sampling grammar [20], so check on the installed version whether reported probabilities are taken before or after that mask. A multi-token label also spreads its mass over several steps. The mitigation is single-token label codes, `top_logprobs` read at that one position, and renormalization over the label set [19].

### Choosing the model family

| Condition | Prefer |
|---|---|
| Fixed labels, 8 or more examples per class | Encoder: SetFit at 8 to 64 per class, compare with full fine-tuning beyond |
| CPU latency under about 200 ms, high volume, or a probability vector needed | Encoder |
| New label with no examples; labels change weekly | Generative with enum-constrained output |
| Tickets longer than 512 tokens | ModernBERT (8,192-token context) or generative |
| Encoder abstains | Generative second stage, then a human |

Evidence. Fine-tuned BERT-family encoders matched or beat GPT-4o and Claude Sonnet 4.5 prompting on three of four datasets at one to two orders of magnitude lower cost; on short texts their p50 latency was about 100 to 200 ms on 2 vCPUs against 330 to 1,430 ms for the hosted APIs [11]. Across 32 datasets, few-shot fine-tuning with ten examples per label beat zero-shot GPT-4 by more than five points on two of three non-sentiment tasks, open 7B to 8B models trailed GPT-4, and the gap to trained classifiers widened with label count [12]. Two further studies agree [13][14]. SetFit beat standard fine-tuning by 19.3 points at 8 examples per class and 5.6 at 64 [16]. Under matched pretraining data DeBERTaV3 is more sample-efficient than ModernBERT, which is faster [17].

Frameworks. The vLLM Semantic Router combines sub-millisecond keyword signals with 10 to 120 ms encoder signals in a priority-ordered decision engine; thresholds are set by hand per signal, and the sections read describe no calibration step [1]. RouteLLM calibrates its threshold to a target share of traffic sent to the strong model, which is a quota, not a risk bound [2].

Local cost. The fleet record for the installed 4B model is 11 to 20 generated tokens per second (2026-07, not re-measured): up to a second per constrained label, plus prompt evaluation and any cold load. For int8 encoder exports on AVX2 without VNNI, ONNX Runtime advises U8U8 before U8S8, and `reduce_range` if accuracy drops [21].

## 2. Abstention thresholds that carry a guarantee

**Definitions.** The router emits a label and a score `s`; a gate accepts when `s >= tau`. Coverage is the accepted share. Selective risk `R(tau)` is the error rate among accepted tickets, and plotting it against coverage over all `tau` gives the risk-coverage curve [18]. For routing, selective risk is the false-positive rate of automated actions and `1 - R(tau)` is gate precision.

**Ranking sets the curve.** Any strictly increasing map of `s` accepts the same tickets at the same coverage, so temperature or Platt scaling cannot move the curve [9]. Calibrate so thresholds mean the same thing across models and retrains.

**Certified `min_confidence`.** Fix a risk budget `alpha`, a failure probability `delta` and a descending grid of thresholds before looking at labels. On held-out labelled tickets, walk the grid from strictest to loosest. At each `tau`, count accepted tickets `n` and errors `k` and compute the one-sided Clopper-Pearson bound `U = BetaInv(1 - delta; k + 1, n - k)`. Stop at the first `tau` where `U > alpha` and deploy the last one that passed; if none passed, the gate stays closed. Testing in a fixed order controls family-wise error without a multiplicity penalty, so with probability at least `1 - delta` over the calibration draw the deployed gate has `R(tau) <= alpha` [3][4].

Three conditions make the certificate real:

1. *Exchangeability.* Calibration tickets must be drawn like production tickets after the same rules have run. For an additive gate that means rule-abstained tickets only, which are usually harder than average.
2. *Fresh labels.* Tickets used to train, fit a temperature or choose the grid cannot certify.
3. *A usable start.* The first grid value must accept enough tickets to pass. Pick it from unlabelled confidences so that about twice the minimum count below is expected.

Minimum accepted calibration tickets for a 95% certificate (computed):

| Risk budget | 0 errors | 1 error | 2 errors |
|---|---|---|---|
| 10% | 29 | 46 | 61 |
| 5% | 59 | 93 | 124 |
| 2% | 149 | 236 | 313 |
| 1% | 299 | 473 | 628 |

The zero-error column is `ceil(ln(delta) / ln(1 - alpha))`. Simulated with a well-calibrated six-class router of mean confidence 0.91: a 10% budget certifies in 35% of runs at 90 calibration tickets, 80% at 180 and 97% at 400; a 5% budget certifies in 4% of runs at 180, 50% at 400 and 94% at 1,000. Realized violations never exceeded 4% against the 5% allowance. Shen reports the same shape for verbalized confidence: with 200 calibration questions, 3 of 22 pairs certified at a 20% budget and none at 10% [9].

**Conformal sets give a different guarantee.** Split conformal prediction scores each calibration ticket by `1 - p(true label)`, takes the `ceil((n + 1)(1 - alpha)) / n` quantile `q`, and returns every label with `p >= 1 - q`. The set contains the true label with probability at least `1 - alpha` [3]. That is coverage, not the precision of single-label sets; selective accuracy needs the procedure above [3]. Coverage also moves with the calibration draw: for n=90 and `alpha = 0.1` it follows Beta(82, 9), a 5% to 95% range of 0.85 to 0.95 (computed). Use set size as an ambiguity signal: act on singletons that also clear the certified threshold, send two-label sets to triage with both candidates attached, and treat empty sets as unfamiliar input.

**What each hybrid gate can guarantee.** Let rules alone fire `N_r` times with precision `P_r`.

- *Veto gate.* The model may cancel a rule firing when it prefers another label with `s >= tau_v`; cancelled tickets fall to the default path. Hybrid false positives are a subset of rule false positives, so the count cannot rise, for any model and any threshold. Precision rises whenever the share of correct firings among vetoes is below `P_r`. The cost is recall, so certify "rule was right, given a veto" at a budget such as 20% with the same procedure.
- *Additive gate.* The model routes tickets the rules left alone when `s >= tau_a`. Combined precision is `(TP_r + TP_m) / (N_r + N_m)`, a weighted average of `P_r` and the model's selective precision `P_m`, so it is at least `P_r` exactly when `P_m >= P_r`. Set `alpha <= 1 - P_r`. New false positives are possible and bounded in rate by `alpha`.

Worked arithmetic: rules fire 100 times with 90 correct. A veto cancels 8 firings, 6 of them wrong: precision 88/92 = 0.957, false positives down from 10 to 4. An additive gate certified at 10% then adds 40 routes with 3 wrong: precision 125/132 = 0.947, 7 false positives, and 35 more correct routes than rules alone. Accept a hybrid only if, on held-out tickets, the paired-bootstrap lower bound on the precision gain is above zero and the upper bound on the change in false positives is at or below zero.

## 3. Re-labelling and significance protocol for about 180 tickets

**Labelling.**

1. Write a codebook: one paragraph per route, a tie-break order, an explicit "ambiguous" option, invented examples only.
2. Collect at least three independent label sets per ticket, blind to model output, to each other and to the existing labels. Keep the existing labels as a separate column for noise estimation only.
3. At least one rater is human. An LLM rater must come from a model family not under test and should first pass an alternative-annotator test against human labels on a modest subset; a single-expert variant exists [25].
4. Pilot on 30 tickets, compute agreement, repair the codebook, freeze it, then label all 180.
5. Re-label 40 tickets after two weeks for intra-rater agreement.

**Agreement.** Report Krippendorff's alpha (nominal) with an interval, pairwise Cohen's kappa, and a per-class confusion table to find the routes raters cannot separate. By convention 0.80 and above is reliable and 0.667 to 0.80 supports tentative conclusions only [23]. Simulated at 180 tickets, three raters and six uneven classes, the bootstrap 95% half-width is 0.05 to 0.06, so a point estimate near 0.73 is needed to clear 0.667 and near 0.86 to clear 0.80. Bootstrap intervals for alpha behave poorly on small samples; a jackknife interval is the documented alternative [24]. Below 0.667, merge or redefine routes before evaluating any model.

**Gold standard.** Majority vote, with no-majority tickets adjudicated by discussion. Tickets still contested keep their vote distribution and an "ambiguous" flag. Report every metric twice: on all adjudicated tickets and on the unanimous subset (about two thirds of tickets when alpha is near 0.7, simulated).

**Significance.**

- Pre-register one primary comparison (for example hybrid against rules-only precision at no loss of recall), its metric and the split seed.
- Accuracy of two routers on the same tickets: McNemar's test on discordant pairs in its mid-p form [27][28]. With 20 discordant tickets, a 15 to 5 split is the smallest that reaches p < 0.05 (computed).
- Precision, recall, macro-F1, false-positive counts and ECE: paired bootstrap of the difference, 10,000 resamples stratified by gold class, percentile 95% interval. To carry label uncertainty, draw each resampled ticket's gold label from its rater votes.
- Several comparisons: Holm correction.
- Always print n and the interval [30]. At n=180, 153 correct is 85% with a Wilson interval of 79% to 90%; a precision of 36/40 spans 77% to 96% (computed).
- Power. Simulated at n=180, a true five-point accuracy gain is detected 39% of the time when the routers disagree on 15% of tickets, and a ten-point gain 96% of the time. Underpowered comparisons exaggerate the effects they do find [29]. Treat gaps under ten points as inconclusive at this size, or grow the benchmark toward 600 tickets (89% power for five points).

## 4. Offline evaluation recipe for a CPU-only Ollama host

Host as checked: 22-core Broadwell-EP Xeon (AVX2, no AVX-512 or VNNI), 60 GB RAM, Ollama 0.34.4 on CPU with one resident model and a 30-second keep-alive. Installed: `bge-m3` and `nomic-embed-text` embedders and 4B to 8B chat models (`gemma-4-E4B` Q4_K_M, `llama3.1:8b`, `qwen2.5-coder:7b`). System Python 3.14.4 has NumPy, SciPy, pandas and onnxruntime. scikit-learn, PyTorch, transformers and SetFit are absent, so arms A2 and A3 need a virtual environment on the scratch volume; confirm wheels exist for the interpreter first.

1. **Freeze a manifest**: label set, codebook hash, split seed, `alpha`, `delta`, threshold grid, primary comparison.
2. **Store** one JSONL row per ticket: id, text, rater labels, rule output. Reports carry ids and aggregates only.
3. **Cross-fit.** Five-fold stratified split, repeated three times, so each ticket is predicted by a model that never saw it. Inside each training fold, hold out a quarter to fit the temperature or Platt map. Pool out-of-fold predictions for all metrics.
4. **Arms.**
   - A0: rules only.
   - A1: frozen embeddings from Ollama `/api/embed` plus multinomial logistic regression. Runs with the installed stack.
   - A2: SetFit on a small sentence encoder [16].
   - A3: fine-tuned DeBERTa-v3-small or ModernBERT-base, exported to ONNX [15][17].
   - A4: generative. `/api/chat` with a JSON-schema `format` whose one field is an enum of single-letter label codes, temperature 0, `logprobs` with `top_logprobs` (available since Ollama 0.12.11) [19][20]. Confidence is the label token's probability renormalized over the codes. Log a verbalized 0 to 100 confidence as a second score.
   - A5: hybrids of A0 with the best model arm: veto, additive, both.
5. **Run arms one after another** so the single-model residency rule is never contended. Log wall-clock per ticket including cold loads; report p50 and p95.
6. **Calibrate.** Temperature for logit arms. Platt for scalar confidences [9]. Isotonic only beyond roughly 2,000 calibration points, below which it overfits [22].
7. **Score.** Accuracy, macro-F1, per-route precision and recall, five-bin equal-mass ECE with a bootstrap interval, area under the risk-coverage curve.
8. **Compare** as in section 3.
9. **Certify in shadow mode.** Log the chosen arm's predictions on new tickets without acting, adjudicate their labels, then run `certified_threshold`. Open the gate only if a threshold is returned. Repeat after any model, prompt or rule change.

```python
import numpy as np
from scipy import optimize, stats

def fit_temperature(logits, y):
    """One-parameter temperature scaling fitted by NLL on held-out logits [n,K]."""
    def nll(t):
        z = logits / t
        z = z - z.max(1, keepdims=True)
        return -(z[np.arange(len(y)), y] - np.log(np.exp(z).sum(1))).mean()
    return optimize.minimize_scalar(nll, bounds=(0.05, 20.0), method="bounded").x

def ece_equal_mass(conf, correct, bins=5):
    parts = np.array_split(np.argsort(conf), bins)
    return sum(len(p) / len(conf) * abs(conf[p].mean() - correct[p].mean()) for p in parts)

def certified_threshold(conf, correct, grid, alpha=0.10, delta=0.05):
    """Fixed-sequence test over a pre-registered descending grid.
    Returns the lowest tau whose selective error is <= alpha with prob >= 1-delta."""
    tau_hat = None
    for tau in sorted(grid, reverse=True):
        acc = conf >= tau
        n, k = int(acc.sum()), int((~correct[acc].astype(bool)).sum())
        upper = 1.0 if n == 0 else (1.0 if k == n else stats.beta.ppf(1 - delta, k + 1, n - k))
        if upper > alpha:
            break
        tau_hat = tau
    return tau_hat

def mcnemar_midp(a_ok, b_ok):
    b = int((a_ok & ~b_ok).sum()); c = int((~a_ok & b_ok).sum()); n = b + c
    if n == 0:
        return b, c, 1.0
    lo = min(b, c)
    return b, c, min(1.0, 2 * stats.binom.cdf(lo, n, 0.5) - stats.binom.pmf(lo, n, 0.5))

def paired_bootstrap(metric, y, pred_a, pred_b, reps=10000, seed=0):
    rng = np.random.default_rng(seed); n = len(y); d = np.empty(reps)
    for r in range(reps):
        i = rng.integers(0, n, n)
        d[r] = metric(y[i], pred_a[i]) - metric(y[i], pred_b[i])
    return np.nanpercentile(d, [2.5, 97.5])

def krippendorff_alpha_nominal(R):
    """R: [items, raters] integer labels, -1 for missing."""
    K = int(R.max()) + 1; O = np.zeros((K, K))
    for row in R:
        v = row[row >= 0]
        if len(v) < 2:
            continue
        c = np.bincount(v, minlength=K).astype(float)
        O += (np.outer(c, c) - np.diag(c)) / (len(v) - 1)
    n_c = O.sum(1); n = n_c.sum()
    return 1 - (n - np.trace(O)) * (n - 1) / (n * n - (n_c ** 2).sum())
```

Checks: the fit recovered a planted temperature of 3.0 as 2.9, alpha matched the `krippendorff` package to six decimals, and mid-p matched the statsmodels exact test less the point probability.

## What this brief does not establish

- No router was trained, calibrated or timed; latency ranges come from cited papers and one fleet record.
- Simulated figures assume six classes and Beta-shaped confidence; rerun them with the benchmark's own class mix.
- Whether Ollama 0.34.4 returns log probabilities alongside a schema-constrained `format` was not exercised. If it does not, drop the schema and stop after one token.
- The architecture and training data of the existing 150M classifier were not examined, so section 1 lists candidate causes, not a diagnosis.

## Sources

1. vLLM Semantic Router Team, "Signal Driven Decision Routing for Mixture-of-Modality Models", arXiv:2603.04444v3 (read in part).
2. Ong et al., "RouteLLM: Learning to Route LLMs with Preference Data", ICLR 2025, arXiv:2406.18665, and repository README.
3. Angelopoulos and Bates, "A Gentle Introduction to Conformal Prediction", arXiv:2107.07511.
4. Angelopoulos et al., "Learn then Test", arXiv:2110.01052.
5. Roelofs et al., "Mitigating Bias in Calibration Error Estimation", AISTATS 2022, arXiv:2012.08668.
6. Kumar, Liang and Ma, "Verified Uncertainty Calibration", NeurIPS 2019, arXiv:1909.10155.
7. Desai and Durrett, "Calibration of Pre-trained Transformers", EMNLP 2020, arXiv:2003.07892.
8. Xiong et al., "Can LLMs Express Their Uncertainty?", ICLR 2024, arXiv:2306.13063.
9. Shen, "Provable Limits and Certified Deferral for Verbalized Uncertainty in Small Language Models", arXiv:2608.05064 (abstract, excerpts).
10. Kim and Kang, "Asking Is Not Enough", arXiv:2605.27752 (abstract).
11. Valdes Gonzalez, "Cost-Aware Model Selection for Text Classification", arXiv:2602.06370.
12. Vajjala and Shimangaud, "Text Classification in the LLM Era", arXiv:2502.11830.
13. Bucher and Martini, "Fine-Tuned 'Small' LLMs (Still) Significantly Outperform Zero-Shot Generative AI Models", arXiv:2406.08660.
14. Edwards and Camacho-Collados, "Is In-Context Learning Enough?", arXiv:2403.17661.
15. Warner et al., "Smarter, Better, Faster, Longer" (ModernBERT), arXiv:2412.13663.
16. Tunstall et al., "Efficient Few-Shot Learning Without Prompts" (SetFit), arXiv:2209.11055.
17. Antoun, Sagot and Seddah, "ModernBERT or DeBERTaV3?", IJCNLP-AACL 2025, arXiv:2504.08716.
18. Geifman and El-Yaniv, "Selective Classification for Deep Neural Networks", NeurIPS 2017, arXiv:1705.08500.
19. Ollama API reference, docs.ollama.com/api/generate; v0.12.11 release notes (logprobs).
20. Ollama structured outputs, github.com/ollama/ollama/pull/7900.
21. ONNX Runtime, "Quantize ONNX Models", onnxruntime.ai/docs/performance/model-optimizations/quantization.html.
22. Niculescu-Mizil and Caruana, "Obtaining Calibrated Probabilities from Boosting", arXiv:1207.1403.
23. Krippendorff, "Content Analysis", 2nd ed., 2004 (thresholds as restated in secondary sources).
24. Hughes, "Toward Improved Inference for Krippendorff's Alpha Agreement Coefficient", arXiv:2210.13265.
25. Calderon, Reichart and Dror, "The Alternative Annotator Test for LLM-as-a-Judge", ACL 2025, arXiv:2501.10970.
26. Northcutt, Athalye and Mueller, "Pervasive Label Errors in Test Sets", NeurIPS 2021, arXiv:2103.14749.
27. Dietterich, "Approximate Statistical Tests for Comparing Supervised Classification Learning Algorithms", 1998.
28. Fagerland, Lydersen and Laake, "The McNemar Test for Binary Matched-Pairs Data", 2013, doi:10.1186/1471-2288-13-91.
29. Card et al., "With Little Power Comes Great Responsibility", EMNLP 2020, arXiv:2010.06595.
30. Miller, "Adding Error Bars to Evals", arXiv:2411.00640.
