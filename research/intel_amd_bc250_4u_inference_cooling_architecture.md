# BC-250 in 4U: inference, cooling and power architecture for 4 to 6 blades

*Architecture brief, Batch S1, 2026-12-28. Scope: AMD BC-250 (gfx1013, 16 GB GDDR6), Linux and systemd only. No change proposed here has been deployed.*

**Evidence labels.** **[M]** measured on our own board `nun1`, 2026-11-18 to 2026-12-28. **[C]** published by the community on other boards, usually one. **[calc]** arithmetic from those. **[D]** design, not run on a blade. Watts are SMU package power (PPT) unless stated: uncalibrated, and excluding much of the board.

## Bottom line

1. **Our stack loses 47 to 80% of every token to a stall.** `nun1` decodes deepseek-r1:14b at 19 tok/s. The same model and quant on another BC-250, clocked lower, is published at 35 [1]. The loss sits inside Ollama's runner; heat, clocks and memory are fine. Fix this first.
2. **Serve with Vulkan.** ROCm now works on gfx1013 and is competitive, but it needs a patched kernel module, and a rare fault can wedge the GPU until reboot [1]. `HSA_OVERRIDE_GFX_VERSION=10.3.0` remains wrong for this chip.
3. **Sparse MoE wins on tokens per watt.** A 35B-A3B decodes 2.5× faster than a dense 14B on the same board [1] at similar package power.
4. **Cooling is solved for one blade, not for six.** `nun1` holds 68 °C at 1850 MHz with a fan curve that reaches 100% at 62 °C. Shared airflow is untested.
5. **Sleep means power-off plus Wake-on-LAN.** Cold boot takes 30 s [M]. Three existing Lumen health timers would keep any blade awake permanently, so they must change first.

## Corrections to the brief

| Brief assumes | Actual |
|---|---|
| RDNA2 GPU | GFX10.1-class ISA with RDNA2 features ("RDNA 1.5"). gfx1030 binaries are the wrong target |
| 4 to 6 cards in one host | Each BC-250 is a complete computer with its own OS, NVMe and NIC. Six blades are six nodes |
| Multi-card scaling | Scale by routing requests, not sharding. RPC over Ethernet adds capacity, not per-token speed; a third node did not help a 27B [2] |
| Ollama serving | Acceptable for dense models once the stall is fixed. For MoE it measured 25 tok/s against 59.5 for llama.cpp directly [3] |

The chassis is the ASRock 4U12G: twelve slots, five 80×38 mm fans, two 1200 W supplies [4]. Six blades at the 235 W community peak draw 1,410 W, so both supplies must be live and there is no N+1 at worst case.

## 1. Kernel, driver and backend

### Boot parameters

```sh
# /etc/default/grub, then: sudo update-grub
GRUB_CMDLINE_LINUX_DEFAULT="amdgpu.runpm=0 amdgpu.gpu_recovery=0 ttm.pages_limit=4194304 ttm.page_pool_size=4194304 iomem=relaxed loglevel=3"
```

| Parameter | Why | Status |
|---|---|---|
| `ttm.pages_limit=4194304`, `page_pool_size` | Raises the GPU-mappable limit to 16 GiB. At the default, 14B models fail mid-inference [3] | Live on `nun1`; GTT reads 15.09 GiB [M] |
| `amdgpu.runpm=0` | No runtime power-down of the only GPU | Live |
| `iomem=relaxed` | Lets the CU-unlock and SMU tools reach registers | Live |
| `amdgpu.gpu_recovery=0` | Reset is not implemented on this chip; an attempt takes the host down [1] | **Add**, on blade 2 first |

Leave out:

- `amdgpu.gttsize`. Deprecated; removing it raised GTT to 16 GiB [3]. Our hapi-1 runbook still sets it.
- Any forced IOMMU option while IOMMU is off in BIOS. It panics [5].
- `RADV_PERFTEST=aco` and `RADV_DEBUG=noibs,nobinning`, also in the runbook. ACO has been the default for years, and `nun1` passed 48 hours without either.
- `mitigations=off`. `nun1` has it, but no measurement shows a decode gain.

`systemd-tmpfiles` runs last and can silently override the TTM value [3], so check it on every boot:

```sh
test "$(cat /sys/module/ttm/parameters/pages_limit)" = 4194304 || echo "TTM CAP WRONG"
```

**Memory split.** Use the smallest fixed carve-out and let GTT do the rest. `nun1` runs 256 MB on firmware reporting P3.00 [M]; 512 MB is the usual community value. Avoid P4.00.

**Versions.** Avoid kernels 6.15.0 to 6.15.6 and 6.17.8 to 6.17.10, which fail GPU init. Use 6.18.20 or later LTS, or current 7.3.x [6]. `nun1` runs 7.2.5 with Mesa 26.2.2 [M]. Mesa 25.0.2 is the floor.

**OS.** `nun1` runs SkillFishOS, which our platform pins reject as a blade OS, yet it is the only stack proven on our hardware. Clone it for blade 2, then trial headless Debian against it.

**40 CU unlock.** Median gain is 1.32× decode and 1.50× prefill [3]. The kernel-patch repository was archived in September 2026 [6], so use the runtime register method with a boot service, as `nun1` does. Test every board: some have bad CUs.

### Vulkan against ROCm

Same board, same source tree, 40 CU at 1500 MHz, 18-sample medians [1]:

| Model | Vulkan prefill / decode | ROCm prefill / decode |
|---|---|---|
| Qwen3-8B Q8_0 | 395 / **39.0** | **409** / 38.5 |
| Qwen3-14B Q4_K_M | **205** / **34.7** | 198 / 32.7 |
| Qwen3.6-35B-A3B IQ2_M | 457 / **86.9** | **589** / 71.2 |
| Qwen3.8-27B IQ3_XXS | **105** / **17.6** | 103 / 15.2 |

This supersedes our October note (ROCm decode at 40 to 63% of Vulkan, prefill ten times slower), which described an earlier patch set.

| | Vulkan (RADV) | ROCm / HIP |
|---|---|---|
| Install | Stock kernel and Mesa | Patched amdgpu, swapped SDMA firmware, native rocBLAS, 13 llama.cpp patches |
| Deep-context prefill | Slower: 143 against 247 tok/s at 8K | Faster, up to 2.4× at 28K |
| Maximum context | 1.17 to 2.27× deeper | Stops at a 13.1 GiB driver limit |
| Unattended running | Kept working after a fault | Can wedge until reboot; longest soak is 8 h |

ROCm's prefill lead may not last. llama.cpp #34153 merged on 2026-12-19 (first tag b13513) and speeds up flash attention on AMD RDNA, APUs included. The gate requires **f16 or q8_0 for both K and V**, so a q4_0 cache misses it. The author saw +19% at 8K on an RX 6800 XT [7]; I found no BC-250 figure.

**Decision:** Vulkan, `llama-server` b13735 or later, `-fa on -ctk q8_0 -ctv q8_0`. Keep ROCm for PyTorch on a bench blade.

### The per-token stall

I swept six models on `nun1` through Ollama 0.40.16 (40 CU, 1850 MHz, 1,650-token prompts, 220 tokens out, median of 3) [M]:

| Model | Prefill | Decode | ms/token | Decode W | tok/s per W |
|---|---|---|---|---|---|
| llama3.2:3b Q4_K_M | 1137 | 36.5 | 27.4 | 89 | 0.41 |
| phi4-mini Q4_K_M | 993 | 24.9 | 40.2 | 82 | 0.30 |
| qwen2.5-coder:7b Q4_K_M | 546 | 26.6 | 37.6 | 96 | 0.28 |
| qwen3:8b Q4_K_M | 486 | 24.7 | 40.5 | 94 | 0.26 |
| mistral-nemo:12b Q4_0 | 406 | 22.5 | 44.4 | 102 | 0.22 |
| deepseek-r1:14b Q4_K_M | 291 | 19.1 | 52.4 | 105 | 0.18 |

phi4-mini is half the size of the 7B yet slower. Its vocabulary is larger (200K against 152K). Two terms fit all six rows within 3%:

> ms per token = **0.161 × vocabulary (thousands)** + **3.39 × weights (GiB)**

The second term is healthy: 317 GB/s, close to the 290 GB/s another owner reports [8]. The first is 21 to 32 ms of dead time, 47 to 80% of each token. It works out to 161 ns per logit, about one uncached memory read each. All layers were on the GPU, and the delay appears in the runner's own timer, so Ollama's API layer is not the cause.

**Inference, not proof:** the CPU sampler is reading logits from uncached memory. Removing the first term predicts 35 tok/s for the 14B, which matches the published 35.1 [1]. The direct A/B test was not run.

**Fix, in order [D]:**

1. Run upstream `llama-server` b13735 or later, which also carries a faster top-k path (#32458).
2. If the stall remains, add `--backend-sampling`, which samples on the GPU.
3. Accept only if deepseek-r1:14b reaches 30 tok/s.

## 2. Model sizing for 16 GB

**Budget.** Linux sees 15.1 GiB. A headless OS takes about 1 GiB and compute buffers 0.2 to 0.3. Plan on **13 GiB for weights plus KV cache**; a 14 GiB dense model does not run [3].

KV cost per token is `2 × layers × KV heads × head size × bytes`, which matches the runner's log on `nun1`. For Qwen3-14B that is 1.3 GiB at 16K with q8_0 and 2.7 GiB at 32K.

| Class | Q4_K_M | Q6_K | Q8_0 |
|---|---|---|---|
| **4B** (4.8B) | 2.7 GiB, ~109 tok/s | 3.7 GiB, ~80 | 4.7 GiB, ~63. **Use this** |
| **9B** | 5.3 GiB, **55** [8] | 6.9 GiB, **44** [8]. **Use this** | 8.9 GiB, **32** [8] |
| **14B** (14.8B) | 8.6 GiB, **34.7** [1]. **Use this**, up to 32K | 11.3 GiB, ~26, 16K at most | 14.6 GiB. Does not fit |
| **35B-A3B MoE** | 20 GiB. Does not fit | Does not fit | Does not fit |

Bold speeds are published; `~` values are [calc] from the bandwidth term and assume the stall is fixed. The 9B set ran above 1500 MHz with CU count unstated.

MoE models that do fit:

| Model | Weights | Decode tok/s | Notes |
|---|---|---|---|
| Qwen3.6-35B-A3B IQ2_M | 10.7 GiB | 86.9 [1] | GGUF, stock llama.cpp. Default choice |
| gpt-oss-20b MXFP4 | 11.5 GiB | 87.5 [3] | Native 4-bit, so no 2-bit quality risk |
| granite-4.0-h-tiny Q4_K_M | 4.0 GiB | 129 [3] | Small and very fast |
| Qwen4-35B-A3B BCQ | 11.8 GiB | 90.5, or 134.9 with MTP, at 8K [M] | PreonStar engine only, AGPL-3.0. Tool calls 4/8 and judge 12/16, so not judge-ready |

Rules that follow:

- **Decode speed is weight bytes read per token.** Going from Q4_K_M to Q8_0 costs 41% at 9B [8]. Spend spare memory on quality at 9B and below.
- **Skip IQ4_XS.** It is 23% slower than Q4_K_M on this chip [8].
- **Prefer a q8_0 KV cache.** q4_0 wrecked models with few KV heads [3] and misses the new fast path.
- **At 2-bit, avoid thinking models.** Qwen3-30B-A3B Q2_K scored 27% because of leaked think tokens [3]. Keep the existing `hapi/eval` gate.
- **One model per blade.** A dense co-tenant slowed its neighbour by a median 4.2× [3].

**Placement:** hapi-1 (the role `nun1` fills today) stays on as judge and small-model host. hapi-2 and hapi-3 run the MoE. hapi-4 runs a 14B. hapi-5 and hapi-6 are on-demand copies of whichever queue is longest.

**Clock.** For prefill at 40 CU, 1500 MHz gives 2.97 tok/s per watt, against 2.57 at 2 GHz and 2.43 for a stock 24 CU board [6]. Decode is bandwidth-bound and should lose less. `nun1` runs 1850 MHz, so a 1500 MHz trial is the cheapest efficiency test available. Voltage curves differ by up to 100 mV between boards [2]; never copy one across.

## 3. Airflow, fans and thermal protection

### What one blade does

| Condition on `nun1` | Peak |
|---|---|
| Continuous judge load, before the cooling upgrade | 87 °C |
| Continuous 8K MoE at 1850 MHz, board's automatic fan control | 70 °C in 1 min 51 s, aborted |
| Same load, fans fixed at 100%, 30 min | 68.75 °C |
| Same load, `nun1-fanctl` curve, 15 min | 68.0 °C |

The 30-minute run averaged 128 W and peaked at 171 W. Firmware fan control loses; the custom curve wins with little margin.

### Air budget [calc]

`CFM = 1.756 × watts / ΔT(°C)`. Assume 190 W of heat per blade, adding about 60 W of memory and board loss to package power [2].

| Blades | ΔT 10 °C | ΔT 12 °C | ΔT 15 °C |
|---|---|---|---|
| 4 | 133 CFM | 111 | 89 |
| 6 | 200 CFM | 167 | 133 |

The fan wall at 167 CFM, assuming a straight-line fan curve:

| Wall | Free air | Max pressure | Pressure left at 167 CFM |
|---|---|---|---|
| 5 × Arctic S8038-7K (80×38) | 350 CFM | 25 mmH2O [9] | about 13 mmH2O |
| 3 × Arctic P12 Pro (120×25) | 231 CFM | 6.9 mmH2O [2] | about 2 mmH2O |

**Keep 80×38 mm fans for six blades.** The popular three-fan 120 mm panel is quieter but keeps a seventh of the pressure in reserve. Five S8038-7K draw 30 W at full speed, or 5 W per blade.

Mechanical rules:

1. **Blank every empty slot.** With six of twelve bays open, air takes the empty path and skips the fins. This matters more than fan choice.
2. **Comb the fins first.** Straightening bent fins is worth 5 to 10 °C [6].
3. **Move air over the backplate.** It carries GDDR6 with no temperature sensor.
4. **Test heat-pipe orientation.** Owners report swings of 10 to 20 °C on the stock heatsink, with no consensus [2]. Slot orientation is fixed, so measure in the chassis.

### Fan ownership

Each board has a five-channel fan header (J4003) meant for the chassis distribution board. How twelve boards share five fans is undocumented, so **meter it before powering a second blade**. Two failure cases matter: two boards driving one PWM line, and a sleeping blade leaving its line floating.

Until that is known, make hapi-1 the only fan master, since it never sleeps. `nun1-fanctl` already accepts `--tctl FILE`. An arbiter writes the hottest reading from all awake blades to that file and deletes it when data is over 10 s old, which the daemon already treats as a fault and answers with full speed [D]. PWM control needs the out-of-tree `nct6687` driver.

### Thermal watchdog

Keep the fan daemon and the load-shedder in separate processes, so one bug cannot take out both. `nun1-fanctl.service` carries over unchanged. The guard below passed simulated-sensor tests on every branch but has not run on a blade.

```ini
# /etc/systemd/system/hapi-thermal-guard.service
[Unit]
Description=hapi thermal guard (cap 78 C, shed 88 C, power off 95 C)
After=nun1-fanctl.service
StartLimitIntervalSec=0

[Service]
Type=notify
ExecStart=/usr/local/sbin/hapi-thermal-guard
WatchdogSec=10
Restart=always
RestartSec=1
OOMScoreAdjust=-950

[Install]
WantedBy=multi-user.target
```

```python
#!/usr/bin/env python3
# /usr/local/sbin/hapi-thermal-guard: sheds load, never touches fans
import glob, os, socket, subprocess, sys, time
E = os.environ.get
CAP, SHED, OFF = 78.0, 88.0, 95.0
HOLD, ROOT = E("HOLD", "/var/lib/hapi/THERMAL_HOLD"), E("HWMON", "/sys/class/hwmon")
GOV = "busctl call com.cyanskillfish.Governor /com/cyanskillfish/Governor com.cyanskillfish.Governor.PerformanceMode SetRange uu 0 "
ACT = {"cap": E("CAP_CMD", GOV + "1500"), "uncap": E("UNCAP_CMD", GOV + "1850"),
       "shed": E("SHED_CMD", "systemctl stop llama-swap.service"), "off": E("OFF_CMD", "systemctl poweroff")}
def temp(name):
    for p in glob.glob(f"{ROOT}/hwmon*/name"):
        try:
            if open(p).read().strip() == name:
                v = int(open(p[:-4] + "temp1_input").read()) / 1000
                return v if 5 <= v <= 115 else None
        except (OSError, ValueError): return None
def act(k, why):
    print(k, why, flush=True)
    if k in ("shed", "off"):
        os.makedirs(os.path.dirname(HOLD), exist_ok=True)
        open(HOLD, "a").write(f"{time.strftime('%F %T')} {k} {why}\n")
    subprocess.run(ACT[k].split(), check=False)
def notify(m):
    a = E("NOTIFY_SOCKET")
    if a:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s: s.sendto(m.encode(), "\0" + a[1:] if a[0] == "@" else a)
capped = shed = False; n = dict(cap=0, shed=0, off=0, cool=0, blind=0); notify("READY=1")
while True:
    t, g = temp("k10temp"), temp("amdgpu"); c = None if t is None or g is None else max(t, g)
    n["blind"] = n["blind"] + 1 if c is None else 0
    for k, lim in (("cap", CAP), ("shed", SHED), ("off", OFF)): n[k] = n[k] + 1 if c is not None and c >= lim else 0
    n["cool"] = n["cool"] + 1 if c is not None and c < 65 else 0
    if n["off"] >= 3: act("off", c); sys.exit(0)
    if not shed and (n["shed"] >= 5 or n["blind"] >= 10): act("shed", c or "sensor lost"); shed = True
    if not capped and n["cap"] >= 10: act("cap", c); capped = True
    if capped and not shed and n["cool"] >= 120: act("uncap", c); capped = False
    notify("WATCHDOG=1"); time.sleep(float(E("TICK", 1)))
```

- **The hold file is essential.** Without it, the next request would wake an overheated blade and repeat the trip. A person clears it.
- The cap command targets `cyan-skillfish-governor-smu` with D-Bus enabled. `nun1` uses a different governor that already steps down between 82 and 93 °C, so set `CAP_CMD` and `UNCAP_CMD` to `/bin/true` there.
- A hung kernel is covered by the SP5100 hardware watchdog, already armed at 2 minutes [M].

## 4. Wake, sleep and LiteLLM

### Which sleep state

| State | Plug power | Wake | Verdict |
|---|---|---|---|
| Idle, awake | 60 to 75 W typical [2]; 31 W PPT on `nun1` [M] | none | Baseline |
| s2idle | not useful | Hangs on resume [1] | **Never.** It is the only suspend mode `nun1` offers, so mask it |
| S3 with community patches | about 10 W [10] | 5 to 15 s | Lab only: BIOS variable write, two modules, 3-minute re-entry limit, only USB wake documented |
| **S5 (off) + WoL** | about 5 W [10], for a similar armed-off state | 30 s boot [M] plus model load | **Use this** |

Owners report WoL from power-off working on CachyOS [2]. The `nun1` NIC (RTL8168) reports `Supports Wake-on: pumbg` and is armed with `g` [M], but **S5 wake has not been tested on our hardware**.

"Near-zero" describes the blade, not the chassis. Two 1200 W supplies and the fan wall have a floor nobody has measured. Savings for five sleeping blades are roughly 5 × 60 W = 300 W [calc].

### Request path

```text
client -> LiteLLM :4000 -> wol-proxy@hapi-N (Lumen host, 172.17.0.1:820N) -> llama-swap :8080 (blade) -> llama-server
```

`wol-proxy` ships with llama-swap. It sends the magic packet, holds the request and forwards it once the blade answers [11]. It runs on the Lumen host because a broadcast from LiteLLM's bridge network never reaches the LAN.

Tested against a simulated blade: a cold request was held and returned 200; warm requests passed straight through.

```ini
# Lumen: /etc/systemd/system/wol-proxy@.service
# /etc/hapi/wol/hapi-2.env holds MAC=, IP=, LISTEN=172.17.0.1:8202
[Unit]
Description=Wake-on-LAN proxy for %i
After=network-online.target docker.service
Wants=network-online.target

[Service]
DynamicUser=yes
EnvironmentFile=/etc/hapi/wol/%i.env
ExecStart=/usr/local/bin/wol-proxy -mac ${MAC} -upstream http://${IP}:8080 -listen ${LISTEN} -broadcast 192.168.8.255 -timeout 120
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
```

```yaml
# LiteLLM (1.83.10)
- model_name: hapi-moe
  litellm_params: {model: openai/qwen36-moe, api_base: "http://172.17.0.1:8202/v1", api_key: none, timeout: 300}
  model_info: {disable_background_health_check: true}
```

**Cold latency:** 30 s boot, up to 10 s for the proxy to notice, and about 20 s to load 11 GiB. Expect 60 s and set timeouts for 120.

### Going to sleep

On the blade, llama-swap's `ttl: 600` unloads the model ten minutes after the last request. `hapi-idle.timer` runs every minute and calls `systemctl poweroff` only when all of these hold for 5 minutes:

- `/running` returns an empty list (an unreadable reply counts as busy)
- GPU load is 5% or less, nobody is logged in, and uptime exceeds 15 minutes
- neither `THERMAL_HOLD` nor `STAY_AWAKE` exists in `/var/lib/hapi`

`llama-swap.service` carries `ConditionPathExists=!/var/lib/hapi/THERMAL_HOLD`. Persist WoL with `WakeOnLan=magic` in a systemd `.link` file. Set the board's auto-power jumper so blades return after an outage; the idle timer then puts them back to sleep.

A boot costs about 6 kJ and sleep saves about 60 W, so break-even is under two minutes. The `ttl` protects latency, not energy.

### Fix the pollers first

`nun1` never idles for long. Three timers on Lumen send it real completions [M]:

| Timer | Interval | Target |
|---|---|---|
| `lumen-model-watchdog` | 10 min | `nun1-qwen3-8b` |
| `provider-health` | 15 min | `nun1-llama32-3b` |
| `litellm-completion-probe` | 30 min | a gateway route on `nun1` |

Pointed at a sleepable blade, any of these wakes it around the clock. Probe `GET /status` on `wol-proxy` instead; it answers locally and never sends a packet.

### Cheaper idle for blades that stay on

`nun1` exposes neither `cpuidle` nor `cpufreq` [M], so its CPU has no OS-managed idle states. The community ACPI tables add both [12]. Memory P-state tricks reach 30 to 46 W at the wall but crash some boards [2]; skip them.

## Rollout gates

The fleet deploy freeze of 2026-09-24 still applies. When it lifts:

1. **Stall fix on `nun1`.** Pass: deepseek-r1:14b at 30 tok/s or better, 48 h clean.
2. **1500 against 1850 MHz.** Pass: better tok/s per watt with under 5% decode loss.
3. **WoL drill, someone at the chassis.** Pass: 20 of 20 S5 wakes.
4. **Fan-line metering,** then two blades side by side. Pass: both under 75 °C for 30 min.
5. **Pollers moved** to `/status`. Pass: a blade stays off overnight.
6. **Wall meter** on the chassis at zero, one and six awake blades.

## Sources

Read 2026-12-28. [1] github.com/akandr/bc250-rocm. [2] github.com/katzzero/bc250-unofficial-community-guide. [3] github.com/akandr/bc250. [4] techspot.com/news/93980; reseller listings for fan depth. [5] github.com/lorek123/bc250-notes. [6] github.com/elektricM/amd-bc250-docs. [7] llama.cpp PR #34153; merge confirmed in git as 50e24fd. [8] github.com/TechMakesArt/llama.cpp-bc250. [9] Arctic S8038-7K specification sheet. [10] github.com/superkeka/bc250-sleep and movacx/bc250-native-sleep. [11] github.com/mostlygeek/llama-swap, cmd/wol-proxy. [12] github.com/e-tho/bc250-acpi-fix.

Fleet evidence on Lumen: `scratch/bc250-soak/s1-tokwatt/out.jsonl` (this sweep), `scratch/bc250-soak/wq5294/RESULT.md`, `scratch/bc250-soak/qwen4-qual/RESULT.md`, `foreman/ops/wq5190-nun1-thermal/FINDING.md`.
