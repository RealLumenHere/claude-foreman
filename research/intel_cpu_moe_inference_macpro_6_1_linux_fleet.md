# CPU-only MoE inference on the Mac Pro 6,1 Linux tier: roofline, flags, replicas vs RPC, bench plan

*Research brief, Batch F4, 2026-12-29. Target: `qwen3.6:35b-a3b` on Xeon E5-2697 v2 (12C/24T, AVX + F16C, 4x16 GB DDR3-1866 ECC), Linux only. Nothing here was run on a Mac Pro and nothing is deployed.*

**Evidence level.** "Source" means read on 2026-12-29 from llama.cpp master `2bbde6cd`, Ollama `213dce95` (tag v0.41.0-rc1) and ik_llama.cpp `0e7939a9`. "Fleet record" means lumen_state, a ticket or an earlier research file (measurements from August to October 2026). Bracketed numbers are web sources. "Estimate" is arithmetic in this file that section 4 exists to falsify.

## Bottom line

1. **Decode is bandwidth-bound and already at half the roof.** Fleet record: 10.9 to 12.4 tok/s at Q4_K_M. The roof is about 22 tok/s. No flag doubles it; the levers are huge pages, a newer build and quant size.
2. **Prefill is compute-bound, and that is where 2026 moved.** llama.cpp #27851 (2026-09-26) added a tiled K-quant GEMM with an AVX1 microkernel that also covers MoE expert matmuls (source). Every fleet measurement (63 tok/s best) predates it. Rebuild, then re-measure before any other decision.
3. **Stay on stock llama.cpp.** ik_llama.cpp compiles its fast kernels only with AVX2 (source). KTransformers lowered its floor to AVX2, not AVX [9]. Ollama main now launches upstream `llama-server`, so it reaches the same kernels but hides the flags that matter.
4. **Seven replicas behind LiteLLM, never RPC.** The model fits one node three times over. RPC runs nodes in series, so seven nodes deliver about one node of throughput.
5. **Routing must be session-sticky.** Qwen3.6 has recurrent memory, so prefix reuse lives in per-slot checkpoints on one node. Plain least-busy discards it and turns a 35 s warm turn into a 99 s cold one.
6. **KV quantization and speculative decoding are not wins on this box.** KV is 0.63 GiB per 32k slot at f16. MTP on this model bought 27 to 29% decode for a 25% prefill loss on a GPU [13].
7. **This does not reopen the retirement.** Decode stays far under the 40 tok/s bar the fleet set on 2026-09-21, on every setting. The one open question is prefill on the new kernels, which a one-node test answers.

## Corrections to the brief

| Brief | Actual state |
|---|---|
| `GGML_CPU_HBM` is a runtime environment variable | A CMake option (`-DGGML_CPU_HBM=ON`) that links memkind and allocates with `hbw_posix_memalign` (source). It targets high-bandwidth-memory NUMA nodes. This CPU has none: leave it OFF |
| `mlock` flag | `--mlock` and `--no-mmap` are gone on master. One flag replaces them: `-lm, --load-mode auto\|none\|mmap\|mlock\|mmap+mlock\|dio` (source). Ollama has no mlock option left, only `use_mmap` |
| Seven Mac Pros are serving | Fleet record: mac-pool is 7 units, but all five inventoried ones (isis, hathor, nephthys, khepri, wadjet) carry `lifecycle=retired` from 2026-10-22 to 10-26 and are offline since 11-19; two were never inventoried. No ticket plans a bring-back. This file is a design study for seven nodes, not a recommendation to recommission |
| 45 to 50 GB/s practical bandwidth | Plausible as a tuned upper bound, unmeasured on the fleet. Published STREAM Triad on 2x E5-2697 v2 with DDR3-1600 is 85.7 GB/s, 42.8 per socket [2]; scaled to 1866 that is 50. The September shortlist used 39 |
| GbE or 2.5GbE | Fleet record (wq#2490): 1GbE only, RTT 0.17 to 0.22 ms, 0.30 to 0.70 Gbit/s measured |
| `OLLAMA_NUM_PARALLEL` raises throughput | Unset resolves to 1 slot (source). N slots multiply context (`-c num_ctx*N -np N`) and share the same 12 cores. On CPU it is a queue-depth knob |

## 1. Roofline for E5-2697 v2

### Platform constants

| Quantity | Value | Basis |
|---|---|---|
| Peak memory bandwidth | 59.7 GB/s | 4 channels x 1866 MT/s x 8 B [1] |
| Practical bandwidth B | 40 to 50 GB/s, 45 used below | [2] scaled; measure in S1 |
| FP compute | 8 multiply-accumulates per cycle per core | one 256-bit FMUL and one 256-bit FADD unit, no FMA [3] |
| FP roof, 12 cores | 259 to 288 G MAC/s | at 2.7 to 3.0 GHz |
| Integer path | 128-bit only | AVX1 has no 256-bit integer ops; quant kernels run SSE-width |
| Package power | RAPL PL1 75 W recorded on isis, TDP 130 W | fleet record; sustained clock under 12-core load is unverified |
| TLB | second level: 512 4K entries, no 2M entries; first level: 32 2M entries | [4] |

Model constants: 35B parameters, about 3.3B active per token (8 of 256 experts routed plus shared), 40 layers of which 30 are Gated DeltaNet and 10 attention, hidden size 2048, KV 20 KiB per token at f16 (fleet record, from the model card).

### Token generation: the bandwidth roof

Each generated token reads every active weight once, so `tok/s <= B / (active params x bytes per param)`.

| Quant | File GB | GB per token | Roof at 45 GB/s | Expected tok/s | Quality proxy: PPL delta, KLD |
|---|---|---|---|---|---|
| IQ4_XS | 18.4 [5] | 1.73 | 26 | 12.8 to 14.7 (estimate) | +1.56%, 0.024 |
| Q4_K_M | 21.7 (fleet blob) | 2.05 | 22 | **10.9 to 12.4 (measured)** | +0.41%, 0.010 |
| Q5_K_M | 24.1 [5] | 2.27 | 20 | 9.8 to 11.2 (estimate) | +0.01%, 0.006 |
| Q8_0 | 37.1 [5] | 3.50 | 13 | 6.4 to 7.3 (estimate) | +0.03%, 0.005 |

The quality column is Qwen3.5-35B-A3B, the predecessor on the same architecture, with one publisher's tensor mixes [6]: ordering only. Estimates scale the measured Q4_K_M point by bytes per token.

The measured point sits at 49 to 57% of the roof. Two causes fit, and a thread sweep separates them:

- **Scattered expert reads.** One expert matrix is 2048 x 512 weights, about 0.65 MB, or 159 4K pages. The second-level TLB reaches 2 MB. Every expert switch walks page tables and restarts the prefetcher. If this dominates, decode stops scaling near 6 to 8 threads and huge pages help.
- **128-bit integer dequantization.** If decode still scales from 8 to 12 threads, it is compute-bound. Then a smaller quant buys nothing, and IQ4_XS, whose codebook decode costs more, may lose.

Q5_K_M costs about 10% decode for a KLD 40% lower than Q4_K_M. Q8_0 costs about 40% for a marginal KLD gain over Q5_K_M. IQ4_XS is the only candidate that could raise decode, at 2.4 times the KLD.

### Prompt evaluation: the compute roof

Prefill does one multiply-accumulate per active weight per token: 3.3 G MAC per token.

- FP roof: 259 to 288 G MAC/s divided by 3.3 G gives **78 to 87 tok/s**.
- Integer roof: SSE-width `pmaddubsw` handles 16 byte pairs per instruction, nominally twice the FP roof (157 to 175 tok/s) before unpack and scale overhead (estimate).
- Bandwidth does not bind. A 512-token micro-batch selects 4,096 expert slots per layer across 256 experts, so the whole file streams once per micro-batch: 21.7 GB in 0.48 s, a roof near 1,060 tok/s.

Fleet record: 63 tok/s dedicated (2,328-token prompt, 2026-08-14) and 35 tok/s co-tenant (2026-09-24). Both ran builds where Q4_K had no tiled kernel. The #27851 notes report 3 to 6 times on large matmuls and about 80% of baseline on single-row products [7]. They name no instruction set, and no AVX1 figure is published. If the AVX1 microkernel reaches half the integer roof, prefill lands near 80 to 90 tok/s (estimate), which takes a cold 4,500-token request from 71 s to about 53 s.

One MoE-specific consequence, from source: the tiled path engages per expert only at 8 rows or more. Mean rows per expert is `ubatch x 8 / 256`, so `-ub 256` averages 8 and leaves many experts under the floor, while `-ub 1024` averages 32. MoE should prefer a larger micro-batch than a dense model.

## 2. Build flags and runtime settings

### Engine

| Engine | Verdict | Basis |
|---|---|---|
| llama.cpp master | Use | `ivybridge` variant is SSE4.2 + AVX + F16C. Since September: tiled GEMM for K-quants and IQ4_XS, MUL_MAT_ID included (#27851 and follow-ups), decode prefetch (#34580, 12-14), tiled flash attention with quantized KV (#33664, 12-16), inactive-row skip for MUL_MAT_ID (#35105, 12-28). Source |
| ik_llama.cpp | No | `IQK_IMPLEMENT` is defined only for AVX2 or ARM dotprod (source). AVX1 PR #2138 head is unchanged since 2026-07-15. The one published AVX1 run: 5.2 decode, 16 prefill on an E5-2690 v2 box [8] |
| KTransformers | No | 0.5.3 added AVX2-only kernels; nothing for AVX [9] |
| Ollama | Only as a front end | Spawns upstream `llama-server` (pinned b13665) built with all CPU variants (source). Confirm each node's version and the runner's `system_info` line; the fleet last recorded 0.32.6 on these boxes |

This supersedes two findings in `MAC_CPU_MODEL_SHORTLIST.md` (2026-09-20): "K-quants get no tiled kernel" and "prefer IQ4_NL". Both were true six days before #27851 landed.

### Build once on Lumen, copy to the nodes

Lumen has AVX2, so a native build would crash on the Macs. Build an explicit Ivy Bridge target:

```
ssh lumen@100.117.66.102 'mkdir -p /scratch/agent-work/f4-moe && cd /scratch/agent-work/f4-moe && git clone --depth 1 https://github.com/ggml-org/llama.cpp && cd llama.cpp && cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_SSE42=ON -DGGML_AVX=ON -DGGML_F16C=ON -DGGML_AVX2=OFF -DGGML_FMA=OFF -DGGML_BMI2=OFF -DGGML_CPU_HBM=OFF -DGGML_OPENMP=ON -DGGML_RPC=OFF && cmake --build build -j 16 --target llama-server llama-bench'
```

With `GGML_NATIVE=OFF` the AVX2, FMA and BMI2 options default ON (source), so the three OFF switches are required. The startup `system_info` line prints only the features present: it must list AVX, F16C and LLAMAFILE, and must not list AVX2 or FMA.

### Runtime: `llama-server` unit

```
[Service]
LimitMEMLOCK=infinity
ExecStart=/opt/llama.cpp/bin/llama-server \
  -m /var/lib/llama/Qwen3.6-35B-A3B-UD-Q4_K_M.gguf --alias qwen36-35b-a3b \
  --host 192.168.8.171 --port 8095 --jinja --metrics \
  -t 12 -tb 12 --cpu-range 0-11 --cpu-strict 1 \
  -c 65536 -np 2 -b 2048 -ub 1024 -fa on -ctk f16 -ctv f16 \
  -lm mlock -ctxcp 64 -cms 1024 -cram 16384 \
  --reasoning off --no-reasoning-preserve
```

The host address is isis from the state store; substitute each node's own. Binary and model paths are illustrative.

| Setting | Why | Status |
|---|---|---|
| `-t 12` | Decode is bandwidth-bound; a second thread per core splits the same bandwidth [20] | Sweep 4 to 12 |
| `-tb 12` vs 24 | Prefill is compute-bound, the one case where SMT can help | Bench both |
| `--cpu-range 0-11 --cpu-strict 1` | One thread per physical core. Confirm sibling numbering with `lscpu -e=CPU,CORE` first. No environment variable exists for these flags | Bench |
| `-ub 1024` | Rows per expert, section 1 | Sweep 256 to 2048 |
| `-lm mlock` | Non-mmap load into locked anonymous memory | See huge pages |
| `-cms 1024 -ctxcp 64 -cram 16384` | Qwen3.6 cannot shift its memory, so `--cache-reuse` is disabled at startup (source). Reuse depends on checkpoints, about 63 MiB each for this model [10], matching the 63 MB DeltaNet state in the fleet record. With the default 8,192-token spacing a turn can fall back to a checkpoint up to 8k tokens behind, about 130 s of replay. A 1,024 spacing bounds that near 16 s for 4 GiB per slot | Verify in S3 |
| `-ctk f16` | KV is 0.63 GiB per slot. q4_0 KV cost 92% of prefill speed at 64k on another box [12]; the quantized tiled path is two weeks old and untested on AVX1 | Bench q8_0 once |
| `GGML_CPU_TILED_MM=0` | Kill switch for the tiled path (source). Default is on | A/B only |
| Speculative flags | Off. `--spec-type draft-mtp` needs the MTP GGUF. Published on this model: +27 to 29% decode, -25% prefill [13]; an earlier 19-configuration GPU matrix, external draft models included, found no mode faster than baseline [14]; the fleet n-gram pilot was a skip (wq#2447). A drafted batch of n tokens routes to n sets of experts, so verification reads up to n times the expert bytes (estimate) | Optional row |

### Host settings

```
echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor
echo always | sudo tee /sys/kernel/mm/transparent_hugepage/enabled
echo defer+madvise | sudo tee /sys/kernel/mm/transparent_hugepage/defrag
```

- **Governor.** Already in the fleet blueprint (`cpu-performance.service`); isis ran at 1,522 of 3,500 MHz under `schedutil`.
- **Huge pages.** THP covers anonymous memory and tmpfs, not a file-backed mmap [11], and llama.cpp never requests `MADV_HUGEPAGE` on x86 (source). So 2M pages need both a non-mmap load mode and `enabled=always`. Verify with `grep AnonHugePages /proc/$(pidof llama-server)/smaps_rollup`. Benefit is unmeasured.
- **Power cap.** Run `turbostat` during prefill. If package watts pin at 75 and busy MHz sits under 2,700, the compute roof is power-limited. Raising PL1 is a separate change-safety ticket with thermal monitoring.
- **NUMA.** Single socket; `--numa` does nothing.

### Ollama, if it stays on a node

```
[Service]
Environment="OLLAMA_NUM_PARALLEL=2"
Environment="OLLAMA_CONTEXT_LENGTH=32768"
Environment="OLLAMA_KEEP_ALIVE=-1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
Environment="OLLAMA_FLASH_ATTENTION=1"
Environment="OLLAMA_KV_CACHE_TYPE=f16"
```

Source, v0.41.0-rc1: context defaults by VRAM tier (4k, 32k or 256k), so set it explicitly on a CPU node. A negative keep-alive holds the model loaded [19]. Ollama passes `-b` and `-ub` both from `num_batch` (default 512), and `-t` only when `num_thread` is set. It exposes no `-tb`, pinning, checkpoint or cache flag. The runner inherits the service environment, and `llama-server` reads `LLAMA_ARG_*`, so `LLAMA_ARG_LOAD_MODE`, `LLAMA_ARG_CTX_CHECKPOINTS`, `LLAMA_ARG_CHECKPOINT_MIN_SPACING_NT` and `LLAMA_ARG_CACHE_RAM` should pass through. That path is unsupported and untested, and a flag Ollama sets itself overrides the variable. The worker tier should run `llama-server` units directly, as isis did.

## 3. Seven replicas vs RPC sharding

Anchors per node, fleet record: prefill 63 tok/s, decode 11 tok/s. Request shape: 4,500-token cold prompt, 300-token reply, then turns adding 500 tokens.

| Metric | One node | 7 replicas, LiteLLM | 7-node RPC split |
|---|---|---|---|
| Single-stream decode | 10.9 to 12.4 tok/s | same | at best the same; published: unchanged with more devices [17], 16 to 20% slower on two nodes [15] |
| Cold time to first token | 71 s | 71 s | 71 s plus 0.3 to 0.7 s per micro-batch of network |
| Cold request | 99 s | 99 s | 99 s or worse |
| Warm turn, sticky | 35 s | 35 s | not applicable |
| Aggregate decode, 7 streams | 11 tok/s shared | 77 tok/s | about 11 |
| Aggregate prefill | 63 tok/s | 441 tok/s | about 63 |
| Cold requests per hour | 36 | 255 | 36 or fewer |
| Failure domain | the node | one seventh of capacity | every stream |

Why RPC loses, in numbers. A split puts consecutive layers on different hosts, and one host computes at a time. Network cost is small: a 512-token micro-batch crossing a boundary is 4.2 MB of F32 activations, 48 to 113 ms per hop at the fleet's measured 37 to 87 MB/s, against 8.1 s of compute. The loss is structural: six nodes idle while one works. 2.5GbE would shrink the hop, not the idling. A measured cross-machine run shows the same shape, with generation falling from 11.1 to 5.9 tok/s on a 72B model over 10GbE [16]. The RPC README still calls the backend proof-of-concept, fragile and insecure (source).

RPC has one legitimate use, a model that does not fit in 64 GB. A 10B-active MoE would read about 6.2 GB per token, a 7 tok/s roof and roughly 3.6 tok/s in practice (estimate). That is not an agentic tier either.

Replicas give seven times the throughput and exactly one node's latency. Latency only improves per node (section 2) or by cache hits, which makes routing the design problem:

```
router_settings:
  routing_strategy: least-busy
  optional_pre_call_checks: ["session_affinity"]
model_list:
  - model_name: qwen36-macpool
    litellm_params:
      model: openai/qwen36-35b-a3b
      api_base: http://192.168.8.171:8095/v1
      api_key: none
      max_parallel_requests: 2
```

One entry per node. Callers send a stable `litellm_session_id` (or `x-litellm-session-id`) per ticket; LiteLLM then hashes the session to one deployment [18]. It does not inspect the node's cache or guarantee a hit. The gateway was last recorded at v1.83.10; confirm that release has the check. The fallback is the per-host model names the dispatcher already pins.

Parallel slots inside a node trade latency for queue depth. Each sequence routes its own experts, so slots share little weight traffic and aggregate decode at `-np 2` should be well under twice (estimate).

## 4. Benchmark matrix script plan

A driver on Lumen runs each stage over SSH, detached with `lumen-run`, one progress line per test. Never run it from a worker session: that cgroup is CPU-capped and under-reports about five times (ISSUE-LOG row 315). Output goes to `/scratch/agent-work/f4-macpool-bench/<date>/<node>/<stage>.jsonl`.

| Stage | What runs | Decides |
|---|---|---|
| S0 preflight | `lscpu -e`, CPU flags (avx and f16c present, avx2 absent), governor, THP state, `dmidecode -t 17`, load average, build commit, GGUF sha256. Abort on co-tenant load | Node is comparable |
| S1 platform | STREAM (gcc `-O3 -fopenmp -march=ivybridge`, 12 bound threads); `turbostat` during a prefill run | B per node; power cap |
| S2 kernel sweeps | `llama-bench -o jsonl -r 3 -p 2048 -n 128`, one axis at a time (table below) | Flags |
| S3 server | Cold 4.5k-token request; 5-turn replay adding 500 tokens; `-cms` 8192 vs 1024; `-np` 1, 2, 4. Read `prompt_n`, `cache_n`, `prompt_per_second`, `predicted_per_second` from `timings` | Cache and slot settings |
| S4 fleet | 7, 14, 28 concurrent synthetic tickets through LiteLLM, least-busy with and without session affinity | Requests per hour, hit ratio, balance |
| S5 controls | Two-node RPC on an isolated segment; one MTP row | Confirms section 3 |

S2 axes. `llama-bench` takes comma lists, so each axis is one invocation:

| Axis | Values | Prediction to falsify |
|---|---|---|
| A threads | `-t 4,6,8,10,12,24` | Decode saturates by 8; prefill peaks at 12 or 24 |
| B micro-batch | `-ub 256,512,1024,2048` | Prefill rises to 1024 |
| C tiled path | `GGML_CPU_TILED_MM=1` vs `0` | Tiled wins prefill, decode unchanged |
| D pages | `-lm mmap` vs `-lm mlock` with THP `always` | Decode gains under D if TLB-bound |
| E quant | IQ4_XS, Q4_K_M, Q5_K_M, Q8_0 | Section 1 table |
| F KV type | `-ctk f16,q8_0` at `-d 8192,32768` | f16 not slower |
| G pinning | `--cpu-strict 0,1`, `--poll 0,50` | Small |
| H threading build | `GGML_OPENMP` ON vs OFF | Unknown |

Skeleton, per node:

```
B=/opt/llama.cpp/bin/llama-bench; M=/var/lib/llama; O=/var/tmp/f4/$(hostname)
mkdir -p $O; base="-o jsonl -r 3 -p 2048 -n 128 -fa on -b 2048"
run(){ echo "[$(date +%T)] $1"; shift; "$@" >> $O/s2.jsonl; }
run A $B -m $M/q4km.gguf $base -ub 512  -t 4,6,8,10,12,24
run B $B -m $M/q4km.gguf $base -t 12    -ub 256,512,1024,2048
run C env GGML_CPU_TILED_MM=0 $B -m $M/q4km.gguf $base -t 12 -ub 1024
run D $B -m $M/q4km.gguf $base -t 12 -ub 1024 -lm mmap,mlock
for q in iq4xs q5km q8; do run E-$q $B -m $M/$q.gguf $base -t 12 -ub 1024; done
run F $B -m $M/q4km.gguf $base -t 12 -ub 1024 -ctk f16,q8_0 -ctv f16,q8_0 -d 8192,32768
```

Each JSONL row carries `build_commit`, `n_threads`, `n_ubatch`, `type_k`, `load_mode`, `avg_ts` and `stddev_ts`.

Gates:

1. **Reproduce first.** A dedicated node on the new build must reach 63 prefill and 10.9 decode at Q4_K_M. If not, stop; the matrix is unanchored.
2. **Promote a setting** only on a 5% gain over baseline across three repetitions with a coefficient of variation under 3%.
3. **Fleet uniformity.** Seven identical machines must land within 5% of each other. An outlier is a hardware or thermal defect, not a tuning problem.
4. **Record.** Ingest each node's result as `<node>.qwen36_bench`.

Run order: S0, S1, then axes C, A, B on one node. Those three settle whether the 2026 kernels changed the answer.

## Sources

Web:

1. Intel, Xeon E5-2697 v2 specifications. https://www.intel.com/content/www/us/en/products/sku/75283/intel-xeon-processor-e52697-v2-30m-cache-2-70-ghz/specifications.html
2. STREAM submission, Sun Server X4-2L, 2x E5-2697 v2. https://www.cs.virginia.edu/stream/stream_mail/2013/0012.html
3. Microprocessor Report, "Sandy Bridge Spans Generations". https://people.eecs.berkeley.edu/~kubitron/cs252/handouts/papers/Microprocessor-Report-Sandy-Bridge-Spans-Generations-243901.pdf
4. Wikipedia, Ivy Bridge (microarchitecture), TLB table. https://en.wikipedia.org/wiki/Ivy_Bridge_(microarchitecture)
5. modelfit, Qwen3.6 35B-A3B quant file sizes. https://modelfit.io/quant-compare/qwen3.6-35b-a3b/
6. AesSedai, Qwen3.5-35B-A3B-GGUF, PPL and KLD table. https://huggingface.co/AesSedai/Qwen3.5-35B-A3B-GGUF
7. llama.cpp release b11195 notes, mirror. https://prismix.dev/news/13c262783775
8. Neomind Labs, Gemma 4 26B on an AVX1 Xeon. https://neomindlabs.com/2026/06/08/running-gemma-4-26b-at-5-tokens-sec-on-a-13-year-old-xeon-with-no-gpu
9. Phoronix, KTransformers 0.5.3. https://www.phoronix.com/news/KTransformers-0.5.3
10. First Given, prompt reprocessing on hybrid models. https://firstgiven.com/blog/prompt-reprocessing-swa-hybrid-models-kv-cache
11. Linux kernel, Transparent Hugepage Support. https://docs.kernel.org/6.8/admin-guide/mm/transhuge.html
12. NVIDIA forum, KV cache quantization benchmarks. https://forums.developer.nvidia.com/t/kv-cache-quantization-benchmarks-on-dgx-spark-q4-0-vs-q8-0-vs-f16-llama-cpp-nemotron-30b-128k-context/365138
13. R. Glukhov, Qwen 3.6 MTP vs standard on 16 GB. https://dev.to/rosgluk/qwen-36-27b-and-35b-mtp-vs-standard-on-16gb-gpu-42jd
14. thc1006, speculative-decode matrix on Qwen3.6-35B-A3B. https://hackmd.io/@thc1006/SJly6IE6Wx.md
15. SiliconBench, arXiv 2609.19169, section 6.4. https://arxiv.org/pdf/2609.19169
16. Popular AI, 10GbE llama.cpp RPC benchmark. https://www.popularai.org/p/10gbe-local-ai-llm
17. Buschmann, TUM MIR 2025 talk. https://www.ce.cit.tum.de/fileadmin/w00cgn/cm/mir-2025/talks/2025-buschmann-talk.pdf
18. LiteLLM, cache-aware routing. https://docs.litellm.ai/docs/proxy/cache_aware_routing
19. Ollama FAQ. https://docs.ollama.com/faq
20. InventiveHQ, CPU thread scaling. https://inventivehq.com/blog/cpu-thread-scaling-llm-inference

Source trees, read 2026-12-29: llama.cpp `2bbde6cd` (`ggml/CMakeLists.txt`, `ggml/src/ggml-cpu/tiled/`, `llamafile/sgemm.cpp`, `common/arg.cpp`, `src/llama-arch.cpp`, `tools/server/server-context.cpp`, `tools/rpc/README.md`); Ollama `213dce95` (`envconfig/config.go`, `server/sched.go`, `llm/llama_server.go`); ik_llama.cpp `0e7939a9` (`iqk_config.h`).

Fleet record: `lumen_state` keys `isis.qwen36_bench`, `mac-pool.*`, `<node>.lifecycle`; wq#2490, wq#2447, wq#2137; `research/MAC_CPU_MODEL_SHORTLIST.md`, `research/QWEN36_LOCAL_WORKER_SERVING.md`, `bootstrap/MAC_INFERENCE_NODE_BLUEPRINT.md`.
