# Dell Edge Gateway 5200 with a Core i9-9900T: bring-up, power caps and fleet role

*Research playbook, 2026-12-28. Target OS: Ubuntu or Xubuntu 26.04 LTS, full (never minimized) install, systemd. On Debian, `turbostat` is in `linux-cpupower` and package versions differ.*

**Evidence level.** Desk research plus read-only checks on Lumen, Anubis and Maksoor. Nothing here has run on the gateway: it has POSTed but has no OS, fleet name or address yet. Units were checked with `systemd-analyze verify`, scripts with `shellcheck`, and both scripts were run against mock sensors. Numbers marked *(mine)* are engineering judgement, not vendor limits. Commands run as root on the gateway unless stated.

## Bottom line

- **Cap the CPU at 30 W, not 35 W.** Dell rates this chassis for 0–50 °C without airflow only with CPU power limited to 30 W. The full 0–60 °C rating needs 0.6 m/s of air across it [1].
- **Set the cap twice:** in BIOS, so it survives a dead OS, and in systemd, so it is visible and tunable.
- **Do not run stock `thermald`.** From its source, it will raise a 30 W cap to 35 W after its first thermal event. Section 3.5 has the fix.
- **Best role: Postgres/pgvector and orchestration state hub**, starting as a streaming standby for `lumen-pgvector`, with a capped reranker/embedding service beside it. **Worst role: build runner.** Sustained all-core load is what a fanless box does worst.

## 1. Facts that change the plan

| Fact | Consequence |
|---|---|
| Dell lists only the i7-9700TE, i5-9500TE and i3-9100TE [1] | The 9900T is off-list. POST proves boot, not thermals. The soak test is the qualification. |
| Stock limits: PL1 35 W, PL2 1.25 × PL1 = 43.75 W, Tau 28 s [2][3] | Every burst can run about 14 W over Dell's no-airflow figure until the moving average catches up. |
| 9900T: Tjmax 100 °C, configurable TDP-down 25 W at 1.6 GHz, no ECC [4] | 25 W is a supported operating point. Memory errors will be silent, so test RAM properly. |
| M.2 is Socket 2, key B or B+M, two PCIe lanes, shared with the 5G option [1] | A common M-key-only x4 NVMe drive will not fit. Buy B+M. Expect under 2 GB/s if the link is Gen3. |
| Two internal 2.5" SATA bays [1] | Put write-heavy data here and keep the hot M.2 for boot. |
| Dell measured an i7 unit at 24 W idle, 65 W CPU load, 97 W system load, and recommends at least 120 W at 24 V [5] | Check the adapter label before soaking. |
| Disabling "AMT BIOS Features" does not disable manageability in firmware [6] | AMT needs more than a BIOS toggle. See section 4. |
| Current Intel GPU compute packages start at Gen12; Gen9 is on a frozen legacy branch [7] | The UHD 630 is a bonus, not a foundation. |

## 2. Post-assembly validation

### 2.1 Firmware and inventory

```bash
dmidecode -s bios-version; dmidecode -t memory | grep -E 'Size|Speed|Part'
lscpu | grep -E 'Model name|Stepping|^CPU\(s\)'; grep -m1 microcode /proc/cpuinfo
cat /sys/devices/system/cpu/vulnerabilities/gather_data_sampling
journalctl -k | grep -iE 'mce|machine check|thermal|aer'
```

Expect 16 CPUs and two 32 GB modules at 2667 MT/s. `gather_data_sampling` must start with `Mitigation: Microcode`; `No microcode` means `intel-microcode` is missing.

The newest BIOS found is 2.00.10 (13 March 2024) [8]. Dell also shipped 1.04.10 and 1.06.10 on the same day in November 2023, which suggests parallel branches. Note the installed branch and use only the file offered for the unit's service tag. Dell's Linux route is a `fwupd` capsule. Do not update mid-soak.

### 2.2 Memory

Boot `memtest86+` 8.00 from GRUB and run **four full passes** *(mine)*, normally overnight at 64 GB. If Secure Boot blocks it, disable Secure Boot for the test. Then test from Linux, where the iGPU and NVMe are also active:

```bash
systemctl mask --now thermald   # keep the stock config from starting; section 3.5 unmasks it
apt install memtest86+ memtester stress-ng nvme-cli smartmontools thermald powertop linux-tools-generic
memtester 52G 2 | tee /root/memtester.log
```

Any single error fails the kit. With no ECC on this CPU there is no second warning.

### 2.3 Passive soak

A fanless chassis heats slowly. The unit weighs 4.7 kg [1]; treated as aluminium that is about 4.2 kJ/K. At roughly 0.5 K/W to ambient, the time constant is about 35 minutes and equilibrium takes near three hours *(mine, order of magnitude only)*. **A 20-minute stress test proves nothing here.**

**Before stage A, set the BIOS caps (3.1) and install the cap service (3.3).** Keep `thermald` masked for all three stages, so the result shows what the cap alone can hold.

Mount the box as it will live. Dell asks for 63.5 mm of clearance [1] and, on a wall, the front I/O panel facing down [9].

`/usr/local/sbin/egw-soak`:

```bash
#!/bin/bash
# egw-soak <minutes> <stress-ng args...>   prints and logs every 10 s, aborts on limits
set -euo pipefail
MIN=${1:?minutes}; shift
CPU_MAX=${CPU_MAX:-92} NVME_MAX=${NVME_MAX:-75}
D=/var/log/egw-soak/$(date +%Y%m%d-%H%M%S); mkdir -p "$D"
Z=$(dirname "$(grep -l x86_pkg_temp /sys/class/thermal/thermal_zone*/type | head -1)")
N=$(compgen -G '/sys/class/nvme/nvme0/hwmon*/temp1_input' | head -1 || true)
turbostat --quiet --Summary --interval 10 --out "$D/turbostat.tsv" \
  --show Time_Of_Day_Seconds,Busy%,Bzy_MHz,PkgTmp,PkgWatt,GFXWatt,CoreThr & T=$!
stress-ng "$@" --timeout "${MIN}m" --metrics-brief >"$D/stress.log" 2>&1 & S=$!
trap 'kill "$T" "$S" 2>/dev/null || true' EXIT
rd() {   # a sensor that stops reading must stop the test
  local v; v=$(<"$1") || v=""
  [[ $v =~ ^[0-9]+$ ]] || { echo "ABORT: cannot read $1" >&2; exit 1; }
  echo $(( v / 1000 ))
}
while kill -0 "$S" 2>/dev/null; do
  c=$(rd "$Z/temp"); n=0
  if [ -n "$N" ]; then n=$(rd "$N"); fi
  echo "$(date +%T),cpu=$c,nvme=$n" | tee -a "$D/temps.csv"
  if (( c >= CPU_MAX || n >= NVME_MAX )); then echo "ABORT: limit reached"; exit 1; fi
  sleep 10
done
wait "$S"; echo "logs: $D"
```

Run the stages in order, inside `tmux`:

| Stage | Cap | Command |
|---|---|---|
| A | 25 W (hot profile) | `egw-soak 60 --cpu 16 --cpu-method matrixprod --verify` |
| B | 30 W (default) | `egw-soak 180 --cpu 16 --cpu-method matrixprod --verify` |
| C | 30 W (default) | `egw-soak 60 --cpu 12 --vm 4 --vm-bytes 60% --hdd 1 --temp-path /var/tmp` |

| Signal | Pass *(mine)* | Hard limit |
|---|---|---|
| Package temperature, last 30 min | ≤ 80 °C and flat within 1 °C | 100 °C Tjmax [4] |
| `CoreThr` | 0 | any increase fails |
| `PkgWatt` | within 1 W of PL1 | above PL1 means the cap is not working |
| NVMe composite | 10 °C under the drive's own WCTEMP | WCTEMP |
| Centre of exposed base (IR or probe) | ≤ 60 °C | 75 °C, specified at 0.6 m/s [1] |

Record room temperature with each run. Adding the difference between today's room and the hottest expected room to the result is a fair first estimate for August.

### 2.4 NVMe health and heat soak

```bash
nvme id-ctrl /dev/nvme0 | grep -E 'wctemp|cctemp|hctma|mntmt|mxtmt'   # raw values are kelvin
nvme smart-log /dev/nvme0 | tee /root/nvme-before.txt                  # repeat after stage C
lspci -vv | grep -A40 'Non-Volatile' | grep -E 'LnkCap|LnkSta'         # expect Width x2
```

After stage C, `warning_temp_time`, `critical_comp_time` and `media_errors` must be unchanged. If the drive runs hot, work in this order:

1. **Move the heat source.** Databases and WAL go on mirrored SATA SSDs.
2. **Give it a metal path.** If the gap from the drive to a chassis panel is a few millimetres, bridge it with a thermal pad. A finned heatsink in still, sealed air mostly delays the problem.
3. **Lower the drive's own throttle point.** If `hctma` is 1, set light throttling at 70 °C and heavy at 75 °C, provided both fall between `mntmt` and `mxtmt`: `nvme set-feature /dev/nvme0 --feature-id=0x10 --value=0x0157015c`.
4. **Let NVMe temperature pull CPU power down**, through `thermald` below. In a sealed box the CPU heats the drive.

## 3. Power capping

### 3.1 BIOS first

Under Advanced → CPU Configuration [2]: Power Limit 1 Override **Enabled**, Power Limit 1 **30000** (milliwatts), time window **8**, Power Limit 2 Override **Enabled**, Power Limit 2 **35000**. Leave TCC Activation Offset at 0 until the soak data argues otherwise. Under Power Management, set State After G3 to **Power On** so the node returns after an outage [10].

If a later sysfs write fails with a permission error, firmware has locked the limit register. The kernel logs `locked by BIOS` [11]. BIOS is then the only control, which is safe.

### 3.2 Profiles

| Profile | PL1 | PL2 | Tau | Use when |
|---|---|---|---|---|
| hot | 25 W | 30 W | 8 s | closet, room above 35 °C, or NVMe limits reached |
| **default** | **30 W** | **35 W** | **8 s** | still air, Dell's no-airflow limit |
| airflow | 35 W | 44 W | 28 s | a fan delivers a measured 0.6 m/s or more |

PL1 decides chassis temperature. PL2 and Tau decide junction spikes. Eight seconds keeps interactive bursts quick and stops a 28-second run at 44 W. Intel notes that settling takes three to five times Tau [3], so wait 40 s before judging a change.

### 3.3 systemd service (recommended)

`/etc/default/egw-powercap`:

```ini
PL1_W=30
PL2_W=35
TAU_S=8
```

`/usr/local/sbin/egw-powercap`:

```bash
#!/bin/bash
# egw-powercap apply|check|show
set -euo pipefail
PL1_W=30 PL2_W=35 TAU_S=8
CONF=${EGW_CONF:-/etc/default/egw-powercap}
# shellcheck source=/dev/null
if [ -r "$CONF" ]; then . "$CONF"; fi
Z=${RAPL_ZONE:-/sys/class/powercap/intel-rapl:0}
die() { echo "egw-powercap: $*" >&2; exit 1; }
[ "$(<"$Z/name")" = package-0 ] || die "$Z is not package-0"
[ "$(<"$Z/constraint_0_name")" = long_term ] || die "constraint_0 is not PL1"
[[ "$PL1_W $PL2_W $TAU_S" =~ ^[0-9]+\ [0-9]+\ [0-9]+$ ]] || die "limits must be integers"
(( PL1_W >= 15 && PL1_W <= 35 && PL2_W >= PL1_W && PL2_W <= 44 && TAU_S >= 1 && TAU_S <= 28 )) \
  || die "refusing PL1=$PL1_W PL2=$PL2_W Tau=$TAU_S"
cmd=${1:-show}
if [ "$cmd" = apply ]; then
  echo $(( PL1_W * 1000000 )) >"$Z/constraint_0_power_limit_uw"
  echo $(( TAU_S * 1000000 )) >"$Z/constraint_0_time_window_us"
  echo $(( PL2_W * 1000000 )) >"$Z/constraint_1_power_limit_uw"
  echo 1 >"$Z/enabled"
fi
p1=$(<"$Z/constraint_0_power_limit_uw"); p2=$(<"$Z/constraint_1_power_limit_uw")
on=$(<"$Z/enabled")
echo "PL1=$p1 PL2=$p2 tau=$(<"$Z/constraint_0_time_window_us") enabled=$on"
if [ "$cmd" != show ]; then
  [[ "$p1 $p2 $on" =~ ^[1-9][0-9]*\ [1-9][0-9]*\ 1$ ]] || die "limits unreadable or disabled"
  (( p1 <= PL1_W * 1000000 && p2 <= PL2_W * 1000000 )) || die "live limit above configured cap"
fi
```

`/etc/systemd/system/egw-powercap.service`:

```ini
[Unit]
Description=Cap CPU package power for fanless operation
Before=thermald.service docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStartPre=/usr/sbin/modprobe intel_rapl_msr
ExecStart=/usr/local/sbin/egw-powercap apply

[Install]
WantedBy=multi-user.target
```

```bash
chmod 755 /usr/local/sbin/egw-{soak,powercap}
systemctl daemon-reload && systemctl enable --now egw-powercap && egw-powercap show
```

Tau reads back as 7995392, not 8000000, because the hardware stores a coarse 7-bit value. Change profile by editing the defaults file and running `systemctl restart egw-powercap`. Point monitoring at `egw-powercap check`: it exits non-zero if a limit is raised, disabled or unreadable.

### 3.4 tmpfiles alternative

Smaller, but it has no range check or read-back, and it silently skips if the RAPL module loads late. Use one method, never both.

```
# /etc/modules-load.d/egw-rapl.conf
intel_rapl_msr
```

```
# /etc/tmpfiles.d/egw-powercap.conf
w /sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw - - - - 30000000
w /sys/class/powercap/intel-rapl:0/constraint_0_time_window_us - - - - 8000000
w /sys/class/powercap/intel-rapl:0/constraint_1_power_limit_uw - - - - 35000000
```

### 3.5 thermald without the cap-raising trap

Ubuntu 26.04 ships `thermald` 2.5.11 with `--adaptive`, which ignores XML when firmware thermal tables exist. The larger problem is in its RAPL code [12]. Without those tables, it treats the zone's advertised maximum, which is TDP, as the uncooled state. It cuts PL1 during a thermal event, then **restores to that maximum: 35 W, not 30 W**. Setting `MinState` for `rapl_controller` replaces that value. This comes from reading the source, so prove it with the forced trip in section 7.

`/etc/thermald/egw5200.xml`:

```xml
<?xml version="1.0"?>
<ThermalConfiguration>
 <Platform>
  <Name>EGW-5200 fanless</Name>
  <ProductName>*</ProductName>
  <Preference>QUIET</Preference>
  <ThermalSensors>
   <ThermalSensor>
    <Type>nvme_composite</Type>
    <Path>/run/egw5200/nvme_temp</Path>
    <AsyncCapable>0</AsyncCapable>
   </ThermalSensor>
  </ThermalSensors>
  <ThermalZones>
   <ThermalZone>
    <Type>x86_pkg_temp</Type>
    <TripPoints><TripPoint>
     <SensorType>x86_pkg_temp</SensorType>
     <Temperature>85000</Temperature>
     <type>passive</type>
     <CoolingDevice><type>rapl_controller</type><influence>100</influence><SamplingPeriod>10</SamplingPeriod></CoolingDevice>
    </TripPoint></TripPoints>
   </ThermalZone>
   <ThermalZone>
    <Type>nvme_zone</Type>
    <TripPoints><TripPoint>
     <SensorType>nvme_composite</SensorType>
     <Temperature>68000</Temperature>
     <type>passive</type>
     <CoolingDevice><type>rapl_controller</type><influence>100</influence><SamplingPeriod>60</SamplingPeriod></CoolingDevice>
    </TripPoint></TripPoints>
   </ThermalZone>
  </ThermalZones>
  <CoolingDevices>
   <CoolingDevice>
    <Type>rapl_controller</Type>
    <MinState>30000000</MinState>
    <MaxState>18000000</MaxState>
   </CoolingDevice>
  </CoolingDevices>
 </Platform>
</ThermalConfiguration>
```

`/etc/systemd/system/thermald.service.d/10-egw5200.conf`:

```ini
[Unit]
After=egw-powercap.service

[Service]
RuntimeDirectory=egw5200
ExecStartPre=-/bin/sh -c 'ln -sfn /sys/class/nvme/nvme0/hwmon*/temp1_input /run/egw5200/nvme_temp'
ExecStart=
ExecStart=/usr/sbin/thermald --systemd --dbus-enable --ignore-default-control --config-file /etc/thermald/egw5200.xml
```

Then run `systemctl unmask thermald && systemctl daemon-reload && systemctl restart thermald`. Keep `MinState` equal to PL1 whenever the profile changes. On a SATA-only build, delete the NVMe sensor and zone. If this proves fussy, leaving `thermald` masked is acceptable: the RAPL cap and the CPU's own throttling remain.

## 4. Idle power and management-engine hygiene

Tune only after the soak passes; otherwise two variables move at once.

**C-states and ASPM.** In BIOS, enable C states, Enhanced C-states, Speed Shift and Package C State Limit **Auto** [2]. The manual pages read for this guide show no ASPM option, so control it from Linux. This extends the pattern Anubis already runs as `anubis-power.service`:

```ini
# /etc/systemd/system/egw-idle.service
[Unit]
Description=Idle power tuning (EPP, ASPM, PCI runtime PM)
After=multi-user.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'for f in /sys/devices/system/cpu/cpu*/cpufreq/energy_performance_preference; do echo balance_power > $$f; done'
ExecStart=-/bin/sh -c 'echo powersupersave > /sys/module/pcie_aspm/parameters/policy'
ExecStart=/bin/sh -c 'for d in /sys/bus/pci/devices/*/power/control; do echo auto > $$d || true; done'

[Install]
WantedBy=multi-user.target
```

Check with `turbostat --quiet --Summary --interval 30`. On Coffee Lake, one PCIe device without ASPM can hold the package at PC3; a kernel developer measured PC8 saving about 3 W more on a laptop [13]. Use `powertop` to find the blocker, but do not deploy `powertop --auto-tune`: it also suspends USB devices, including a KVM's keyboard. Watch `journalctl -k | grep -i aer` for a day after enabling ASPM, and revert if link errors appear.

After 24 hours idle, `cat /sys/devices/system/clocksource/clocksource0/current_clocksource` must still say `tsc`. Coffee Lake systems have been reported falling back to `hpet` after PC10 [14], which makes timestamps expensive for Postgres. If it flips, set the package limit to C8.

**AMT/ME.** Dell lists iAMT for its i5 and i7 options [1]; assume the 9900T exposes it too.

1. While MEBx is still reachable, change its default password, store it in Vaultwarden, and unconfigure or disable manageability.
2. *Then* set AMT BIOS Features to Disabled. That order matters, because disabling it removes MEBx access [6].
3. Leave the i219-LM port unplugged. Wired AMT uses that port only. Use an i210 or i225 port; `ls -l /sys/class/net/*/device/driver` shows `e1000e` for the port to avoid.
4. From another node, `nc -zv -w2 <gateway-ip> 16992 16993 16994 16995 623 664` must fail on every port. Frank or the provisioning run supplies the IP.

## 5. What the silicon is good for

**CPU inference.** The 9900T has AVX2 but no AVX-512 or VNNI. In one controlled test, INT8 sped up an AVX2-only CPU by 1.27×, and the authors credit VNNI for the larger gain on newer hardware [15]. INT8 can also saturate on AVX2-only parts [16]. Compare FP32 and INT8 embeddings on 500 fleet documents before trusting INT8. Maksoor's i5-12500 does have AVX-VNNI, so this is not the fleet's best INT8 chip. Its edge is 64 GB and silence.

**UHD 630 compute.** OpenVINO still lists UHD Graphics [17], but on Ubuntu 26.04 install `intel-opencl-icd-legacy` (24.35), not `intel-opencl-icd`. Intel promises no new features there [7]. The iGPU also spends from the same 30 W. Benchmark it; do not plan around it.

**Quick Sync.** The media driver covers H.264 plus 8- and 10-bit HEVC encode and decode, VP9 decode only, and no AV1 [18]. Gen9 needs the old Media SDK runtime [19], and `libmfx1` has no candidate in Lumen's 26.04 repositories. Use FFmpeg's `h264_vaapi` and `hevc_vaapi`, not `_qsv`.

## 6. Fleet role

### What the fleet needs today (checked 2026-12-28)

- `lumen-pgvector` (PG16, pgvector 0.8.2) holds 2.9 GB on disk: `litellm` 1.8 GB and `research` 940 MB, with a 330 MB HNSW index. The container uses about 210 MB of RAM. **It has no size problem.** `wal_level` is `replica` with 10 WAL senders, so it can already feed a standby.
- Lumen's root is 84% full and `/data/lumen` 83%. It also hosts six other Postgres containers, Qdrant, Chroma, LiteLLM and Ollama. **The problem is concentration.**
- Gitea on Anubis sits at a load of 0.06 with 25 GB of RAM free. No Gitea or Dagger runner was found on Lumen or Anubis, and standing policy is that builds run on Lumen.
- Embeddings (`nomic-embed-text`, `bge-m3`) run on Lumen's CPU through Ollama. `lumen-rerank.service` is disabled and inactive, although the state store lists live consumers.

### Trade-off

| Role | Fit at 30 W, fanless | Fleet value | Main risk | Verdict |
|---|---|---|---|---|
| Postgres/pgvector and orchestrator state hub | **Strong.** RAM-bound, bursty, low average CPU | **High.** Takes critical state off a crowded single host | No ECC; needs mirrored SSDs | **Primary** |
| Embedding/reranker server | **Fair.** Small models suit it; no VNNI | **Medium.** Gives the reranker a home | Bulk re-embeds are sustained load | **Co-tenant, capped** |
| Gitea/Dagger build runner | **Poor.** All-core for minutes, heavy scratch writes | **Low.** Anubis is idle; policy puts builds on Lumen | Lives at the thermal limit, wears the SSD | **No** |

The return on the hub comes from failure isolation, not speed. A 44-thread Xeon will beat this box on throughput, but it cannot be its own standby. The 64 GB buys headroom: a 768-dimension vector takes 3,080 bytes [20], so ten million need about 31 GB before index overhead, or half that as `halfvec`.

### Recommended layout

- M.2 B+M drive: OS only. Two 2.5" SATA SSDs with power-loss protection: `md` RAID1 for Postgres.
- **Phase 1:** streaming standby of `lumen-pgvector`, same `pgvector/pgvector:pg16` image. The primary listens on `127.0.0.1:5433`, so it needs a tailnet listener, a replication role and a `pg_hba` entry. That is a separate, gated change.
- **Phase 2:** after 30 clean days, consider a planned switchover. Checksums are off on the current cluster. Turn them on with `pg_checksums` during that window, because this node has no ECC to catch corruption.
- **Phase 3:** move small orchestration databases such as Temporal and n8n one at a time.

Starting Postgres values: `shared_buffers=16GB`, `effective_cache_size=44GB`, `maintenance_work_mem=4GB`, `max_parallel_maintenance_workers=4`. HNSW builds are much faster when the graph fits in `maintenance_work_mem` [20], but they are also the hub's one sustained load, so run them at night.

Keep inference from starving the database:

```ini
# /etc/systemd/system/inference.slice
[Slice]
CPUWeight=20
CPUQuota=800%
MemoryMax=12G
```

Run the reranker with `Slice=inference.slice` and 6–8 threads. The recorded baseline is a 236 ms median for a 20-document pool on 16 Xeon threads. Move it only if the gateway gets close.

## 7. Go-live gates

1. Adapter is at least 120 W; M.2 drive is keyed B+M; four clean memtest passes.
2. BIOS caps set; `egw-powercap check` passes after a cold boot.
3. Stages A–C pass, with logs and room temperature kept.
4. `thermald` drop-in active and the cap still at 30 W after a forced trip. Lower the CPU trip to 60000, load the box, let it cool, then check.
5. AMT ports closed from another node; clocksource still `tsc` after 24 hours.
6. Watchdog enabled as on Anubis (`iTCO_wdt`, `RuntimeWatchdogSec=120s`); node registered in fleet state.
7. Seven days as a standby with zero `CoreThr` and no NVMe warning time.

**Not settled here:** whether firmware locks the RAPL register, sustained clocks at each cap, where the M.2 slot sits relative to the lid, and real wall power. The first bench session answers all four.

## Sources

1. Dell, EGW-5200 User's Guide, system specifications: https://www.dell.com/support/manuals/en-us/dell-edge-gateway-5200/egw-5200-users-guide/egw-5200-system-specifications?guid=guid-08a269b0-16fa-4e6e-b3cf-2194de9f924f&lang=en-us
2. Dell, same guide, CPU Configuration: https://www.dell.com/support/manuals/en-pf/dell-edge-gateway-5200/egw-5200-users-guide/cpu-configuration?guid=guid-e7e00909-8a1e-4321-b3f5-fae01fea9c8e&lang=en-us
3. Intel datasheet 337344-009, tables 5-5 and 5-7: https://cdrdv2-public.intel.com/337344/337344_8th-gen-core-family-datasheet-vol-1_Rev009.pdf
4. Intel, i9-9900T specifications: https://www.intel.com/content/www/us/en/products/sku/191044/intel-xeon-e2288g-processor-16m-cache-3-70-ghz/specifications.html (the slug names another CPU; the page is the 9900T)
5. Dell, same guide, Power consumption: https://www.dell.com/support/manuals/en-us/dell-edge-gateway-5200/egw-5200-users-guide/power-consumption?guid=guid-65185f11-476a-45a8-a5c7-030b24d69d8e&lang=en-us
6. Dell, same guide, AMT Configuration: https://www.dell.com/support/manuals/en-pf/dell-edge-gateway-5200/egw-5200-users-guide/amt-configuration?guid=guid-668cd5dd-ef5b-45d1-b062-a66081f29aa4&lang=en-us
7. Intel compute-runtime, legacy platforms: https://github.com/intel/compute-runtime/blob/master/documentation/LEGACY_PLATFORMS.md
8. Dell, BIOS 2.00.10: https://www.dell.com/support/home/en-id/drivers/driversdetails?driverid=j23mk
9. Dell, same guide, Mount the device: https://www.dell.com/support/manuals/en-us/dell-edge-gateway-5200/egw-5200-users-guide/mount-the-device?guid=guid-c1d0f827-666b-40f1-a531-d7d71562c730&lang=en-us
10. Dell, same guide, Power Management: https://www.dell.com/support/manuals/en-pf/dell-edge-gateway-5200/egw-5200-users-guide/power-management?guid=guid-efb855ae-ea8c-402f-8c2c-c08d45a1177e&lang=en-us
11. Linux, `drivers/powercap/intel_rapl_common.c` and `Documentation/power/powercap/powercap.rst`
12. thermald 2.5.11, `src/thd_cdev_rapl.cpp`: https://github.com/intel/thermal_daemon/blob/v2.5.11/src/thd_cdev_rapl.cpp
13. r8169 ASPM patch thread: https://lkml.rescloud.iu.edu/1806.2/01701.html
14. Kernel bug 203183: https://bugzilla.kernel.org/show_bug.cgi?id=203183
15. INT8 on commodity x86: https://arxiv.org/abs/2610.37056
16. OpenVINO PR 39028: https://github.com/openvinotoolkit/openvino/pull/39028
17. OpenVINO system requirements, `docs/articles_en/about-openvino/release-notes-openvino/system-requirements.rst`
18. Intel media-driver README (KBLx column): https://github.com/intel/media-driver
19. Intel libvpl README, dispatcher table: https://github.com/intel/libvpl
20. pgvector README: https://github.com/pgvector/pgvector
