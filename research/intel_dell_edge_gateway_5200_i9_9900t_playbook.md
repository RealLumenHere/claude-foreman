# Dell Edge Gateway 5200 with a Core i9-9900T: bring-up, power caps and fleet role

*Research playbook, 2026-12-28; revised 2026-12-29 for the purchased parts, PTM7950 and undervolting. Target OS: Ubuntu or Xubuntu 26.04 LTS, full (never minimized) install, systemd. On Debian, `turbostat` is in `linux-cpupower` and package versions differ.*

**Evidence level.** Desk research plus read-only checks on Lumen, Anubis and Maksoor. Nothing here has run on the gateway, which has no OS or address yet. Units pass `systemd-analyze verify`; scripts pass `shellcheck` and ran against mock sensors. *(mine)* marks engineering judgement, not a vendor limit. Commands run as root on the gateway unless stated.

## Bottom line

- **Aim for stock 35 W and let the soak decide.** Dell's 30 W limit without airflow covers rooms up to 50 °C [1]. A 25 °C room leaves far more margin, so 35 W will probably hold. If it does not, fall back to 30 W.
- **PTM7950 and undervolting help, but neither removes watts at the cap.** PTM7950 lowers die temperature. An undervolt buys clock speed for the same watts. Sections 2.3 and 3.6.
- **Set the cap twice:** in BIOS as the backstop, and in systemd so it is visible and tunable.
- **Do not run stock `thermald` with a cap below 35 W.** From its source, it restores 35 W after its first thermal event. Section 3.5 has the fix.
- **Best role: Postgres/pgvector and orchestration state hub**, starting as a streaming standby for `lumen-pgvector`, with a capped reranker/embedding service beside it. **Worst role: build runner**, because its load is sustained and all-core.

## 1. Facts that change the plan

| Fact | Consequence |
|---|---|
| Dell lists only the i7-9700TE, i5-9500TE and i3-9100TE [1] | The 9900T is off-list. The soak test is the qualification. |
| Stock limits: PL1 35 W, PL2 1.25 × PL1 = 43.75 W, Tau 28 s [2][3] | Fine at room temperature if the soak passes; about 14 W over Dell's 50 °C no-airflow figure. |
| 9900T: Tjmax 100 °C, configurable TDP-down 25 W at 1.6 GHz, no ECC [4] | 25 W is a supported operating point. Memory errors will be silent. |
| M.2 is Socket 2, key B or B+M, with SATA, USB and two PCIe lanes [1] | **Bought: Intel D3-S4510 240 GB (SSDSCKKB240G8), M.2 2280 SATA.** Its pinout lists both key notches, so it should fit; check for two notches. It is not NVMe, so `nvme` tooling does not apply. |
| The S4510 draws 2.8 W at most, runs at 0–70 °C, and has power-loss protection and 0.85 PB of write endurance [21] | Good match for a sealed box; about 465 GB of writes a day for five years. |
| Two internal 2.5" SATA bays [1] | Put growing data here and keep the 240 GB M.2 for the OS. |
| Dell measured an i7 unit at 24 W idle, 65 W CPU load, 97 W system load, and recommends at least 120 W at 24 V [5] | **Bought: FSP180-AAAN3, 24 V 7.5 A, 180 W.** Large enough. Wire and meter its leads: see 2.1. |
| Disabling "AMT BIOS Features" does not disable manageability in firmware [6] | A BIOS toggle is not enough. See section 4. |
| Current Intel GPU compute packages start at Gen12; Gen9 is on a frozen legacy branch [7] | Treat the UHD 630 as a bonus. |

## 2. Post-assembly validation

### 2.1 Power, boot drive and inventory

**Wire the adapter with AC unplugged.** The DC input is a two-hole green screw terminal: left is V+, right is V− [22]. Dell part 6R7R9 has two crimped leads in reseller photos; FSP's retail version has a 4-pin DIN plug that does not fit. **Do not trust wire colour.** Before the leads touch the gateway, power the adapter with them held apart and meter +24 V (21.6–26.4 V is in range [1]). Mark the positive lead, unplug, clamp both, tug-test, connect the chassis ground, then fasten the plug's captive screws. Dell warns that reversed polarity can damage the system.

**Boot drive in BIOS.** Set SATA Mode Selection to AHCI and SATA Support to All Sata Devices. If the drive does not appear, look under Chipset → M.2 Device Configuration; Dell's manual lists that page without documenting it.

```bash
dmidecode -s bios-version; dmidecode -t memory | grep -E 'Size|Speed|Part'
lscpu | grep -E 'Model name|Stepping|^CPU\(s\)'; grep -m1 microcode /proc/cpuinfo
cat /sys/devices/system/cpu/vulnerabilities/gather_data_sampling
journalctl -k | grep -iE 'mce|machine check|thermal|aer'
```

Expect 16 CPUs and two 32 GB modules at 2667 MT/s. `gather_data_sampling` must start with `Mitigation: Microcode`; `No microcode` means `intel-microcode` is missing.

The newest BIOS found is 2.00.10 (13 March 2024) [8]. Dell appears to ship parallel branches, so use only the file offered for the unit's service tag, through its `fwupd` capsule. Do not update mid-soak.

### 2.2 Memory

Boot `memtest86+` 8.00 from GRUB and run **four full passes** *(mine)*, normally overnight at 64 GB. If Secure Boot blocks it, disable Secure Boot for the test. Then test from Linux:

```bash
systemctl mask --now thermald   # keep the stock config from starting; section 3.5 unmasks it
apt install memtest86+ memtester stress-ng smartmontools thermald powertop linux-tools-generic
memtester 52G 2 | tee /root/memtester.log
```

Any single error fails the kit; without ECC there is no second warning.

### 2.3 Passive soak

The unit weighs 4.7 kg [1], about 4.2 kJ/K if treated as aluminium. At roughly 0.5 K/W to ambient, equilibrium takes near three hours *(mine, order of magnitude only)*. **A 20-minute stress test proves nothing here.**

**PTM7950 between CPU and chassis.** Its rated impedance is 0.04–0.08 °C·cm²/W [24]. At 35 W that is a drop of about 1.6 °C even if all the heat crossed an area the size of the die *(mine)*. So it nearly removes that interface as a concern, and it should not pump out over years. It does nothing for chassis-to-air heat flow, which sets the long-run limit here. It also flows to under 0.05 mm and wants 30–40 psi [25], so **it cannot replace a thick gap pad.** If the factory interface was a pad, check that the CPU actually touches the heatsink. It softens at 45 °C, so judge temperatures only after stage A.

**Before stage A, set the BIOS caps (3.1) and install the cap service (3.3).** Keep `thermald` masked and the CPU at stock voltage throughout, so the result shows what the hardware alone can hold.

Mount the box as it will live. Dell asks for 63.5 mm of clearance [1] and, on a wall, the front I/O panel facing down [9].

The boot SSD reports temperature through the kernel's `drivetemp` module. `/usr/local/sbin/egw-ssdtemp` finds it by model, so adding data drives cannot shift it:

```bash
#!/bin/bash
# egw-ssdtemp   print the sensor path of the M.2 boot SSD
set -euo pipefail
d=$(compgen -G '/dev/disk/by-id/ata-*SSDSCKKB240G8*' | grep -v -- '-part' | head -1)
compgen -G "/sys/block/$(basename "$(readlink -f "$d")")/device/hwmon/hwmon*/temp1_input" | head -1
```

```bash
echo drivetemp > /etc/modules-load.d/egw-drivetemp.conf && modprobe drivetemp
```

`/usr/local/sbin/egw-soak`:

```bash
#!/bin/bash
# egw-soak <minutes> <stress-ng args...>   prints and logs every 10 s, aborts on limits
set -euo pipefail
MIN=${1:?minutes}; shift
CPU_MAX=${CPU_MAX:-92} SSD_MAX=${SSD_MAX:-66}
D=/var/log/egw-soak/$(date +%Y%m%d-%H%M%S); mkdir -p "$D"
Z=$(dirname "$(grep -l x86_pkg_temp /sys/class/thermal/thermal_zone*/type | head -1)")
N=$(/usr/local/sbin/egw-ssdtemp) || { echo "ABORT: no SSD sensor" >&2; exit 1; }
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
  c=$(rd "$Z/temp"); n=$(rd "$N")
  echo "$(date +%T),cpu=$c,ssd=$n" | tee -a "$D/temps.csv"
  if (( c >= CPU_MAX || n >= SSD_MAX )); then echo "ABORT: limit reached"; exit 1; fi
  sleep 10
done
wait "$S"; echo "logs: $D"
```

Run in order, inside `tmux`:

| Stage | Cap | Command |
|---|---|---|
| A | 30 W (still-air) | `egw-soak 180 --cpu 16 --cpu-method matrixprod --verify` |
| B | 35 W (stock) | `egw-soak 180 --cpu 16 --cpu-method matrixprod --verify` |
| C | the highest that passed | `egw-soak 60 --cpu 12 --vm 4 --vm-bytes 60% --hdd 1 --temp-path /var/tmp` |

| Signal | Pass *(mine)* | Hard limit |
|---|---|---|
| Package temperature, last 30 min | ≤ 80 °C and flat within 1 °C | 100 °C Tjmax [4] |
| `CoreThr` | 0 | any increase fails |
| `PkgWatt` | within 1 W of PL1 | above PL1 means the cap is not working |
| Boot SSD | ≤ 60 °C | 70 °C operating maximum [21] |
| Centre of exposed base (IR or probe) | ≤ 60 °C | 75 °C, specified at 0.6 m/s [1] |

Record room temperature with each run. For a first August estimate, add the difference between today's room and the hottest expected one. **If stage B passes with that added, run stock 35 W.**

### 2.4 Boot SSD health and heat soak

```bash
S=$(compgen -G '/dev/disk/by-id/ata-*SSDSCKKB240G8*' | grep -v -- -part | head -1)
smartctl -x "$S" | tee /root/ssd-before.txt     # repeat after stage C
smartctl -t long "$S"                           # before any data goes on it
smartctl -l scttempsts "$S"; cat "$(egw-ssdtemp)"
```

If the drive is not new, check power-on hours and wear first. The two temperature readings must agree within 2 °C; if not, trust `smartctl` and do not rely on the cut-back in 3.5. After stage C, reallocated sectors, CRC errors and the error log must be unchanged.

If the SSD runs hot:

1. **Give it a metal path.** If the gap from the drive to a chassis panel is a few millimetres, bridge it with a thermal pad. Dell fits a pad to the cellular modules that use this slot [23].
2. **Let SSD temperature pull CPU power down**, through `thermald` (3.5). At under 3 W, most of its heat comes from the CPU.
3. **Drop to the hot profile.**

## 3. Power capping

### 3.1 BIOS first

Under Advanced → CPU Configuration [2]: Power Limit 1 Override **Enabled**, Power Limit 1 **30000** (milliwatts), time window **8**, Power Limit 2 Override **Enabled**, Power Limit 2 **35000**. If stage B earns stock power, set both overrides back to Disabled. Leave TCC Activation Offset at 0. Under Power Management, set State After G3 to **Power On** so the node returns after an outage [10].

If a later sysfs write fails with a permission error, firmware has locked the register and the kernel logs `locked by BIOS` [11]. BIOS is then the only control, which is safe.

### 3.2 Profiles

| Profile | PL1 | PL2 | Tau | Use when |
|---|---|---|---|---|
| **stock (target)** | **35 W** | **44 W** | **28 s** | stage B passed with summer margin |
| still-air | 30 W | 35 W | 8 s | stage A; rooms that can exceed 35 °C; or stage B failed |
| hot | 25 W | 30 W | 8 s | sealed closet, or SSD limits reached |

PL1 decides chassis temperature; PL2 and Tau decide junction spikes. Settling takes three to five times Tau [3], so wait 40 s before judging a change.

### 3.3 systemd service (recommended)

`/etc/default/egw-powercap` (starts at still-air; use 35, 44 and 28 for stage B):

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
chmod 755 /usr/local/sbin/egw-{soak,powercap,ssdtemp}
systemctl daemon-reload && systemctl enable --now egw-powercap && egw-powercap show
```

Tau reads back as 7995392 because the hardware stores a coarse value. To change profile, edit the defaults file and run `systemctl restart egw-powercap`. Point monitoring at `egw-powercap check`: it exits non-zero if a limit is raised, disabled or unreadable.

### 3.4 tmpfiles alternative

No range check or read-back, and it silently skips if the RAPL module loads late. Use one method, never both.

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

Ubuntu 26.04 ships `thermald` 2.5.11 with `--adaptive`, which ignores XML when firmware thermal tables exist. Without those tables, its RAPL code [12] treats the zone's advertised maximum (TDP) as the uncooled state. It cuts PL1 during a thermal event, then **restores to 35 W**. That is harmless at stock and wrong for any lower cap. Setting `MinState` for `rapl_controller` replaces that value. This is from the source, so prove it with the forced trip in section 7.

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
    <Type>boot_ssd</Type>
    <Path>/run/egw5200/ssd_temp</Path>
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
    <Type>ssd_zone</Type>
    <TripPoints><TripPoint>
     <SensorType>boot_ssd</SensorType>
     <Temperature>62000</Temperature>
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
ExecStartPre=-/bin/sh -c 'ln -sfn "$$(/usr/local/sbin/egw-ssdtemp)" /run/egw5200/ssd_temp'
ExecStart=
ExecStart=/usr/sbin/thermald --systemd --dbus-enable --ignore-default-control --config-file /etc/thermald/egw5200.xml
```

Then run `systemctl unmask thermald && systemctl daemon-reload && systemctl restart thermald`. **Keep `MinState` equal to PL1:** 35000000 on the stock profile. If the boot drive is ever swapped, update the model in `egw-ssdtemp`. Leaving `thermald` masked is acceptable: the RAPL cap and the CPU's own throttling remain.

### 3.6 Undervolting: what it buys and what it risks

Under all-core load this CPU always runs into PL1. An undervolt therefore gives **more clock at the same watts, not less heat**. Dynamic power follows voltage squared, so −50 to −80 mV at about 0.85 V saves roughly 11–18% *(mine)*. In effect, 30 W undervolted would perform about like 35 W stock. Below the cap, it does save power.

**It may be locked.** Dell's BIOS lists no voltage control [2], and Intel provides none for non-K parts [26]. Linux tools use MSR 0x150, which many vendors locked after Plundervolt. A BIOS update could add that lock, so check before updating. Raw MSR writes also need Secure Boot off, and they taint the kernel [27].

```bash
apt install msr-tools python3-venv && modprobe msr
rdmsr -f 20:20 0x194                  # 1 = locked by firmware: stop here
python3 -m venv /opt/undervolt && /opt/undervolt/bin/pip install undervolt
/opt/undervolt/bin/undervolt --core -30 --cache -30 && /opt/undervolt/bin/undervolt --read
```

If the readback stays at 0, it is locked. **Do not patch hidden BIOS variables to unlock it:** a wrong offset can brick the board.

If it works, keep core and cache equal and step by 10 mV. At each step run `stress-ng --cpu 16 --cpu-method all --verify` for 30 minutes, then the same with `--cpu 1`, because light load reaches 4.4 GHz. At the first error, crash or `mce` line, back off 30 mV and repeat stage C.

**Recommendation: leave it at stock voltage while this node holds Postgres.** A marginal undervolt can miscompute without crashing, there is no ECC to notice, and the database is not CPU-bound. Use it if stage B fails and 30 W proves too slow, or if the role becomes compute. This unit waits two minutes after boot, and adding `egw.noundervolt` to the GRUB line skips it:

```ini
# /etc/systemd/system/egw-undervolt.service   replace -50 with the validated value
[Unit]
Description=Apply validated CPU undervolt
ConditionKernelCommandLine=!egw.noundervolt

[Service]
Type=exec
ExecStartPre=/usr/sbin/modprobe msr
ExecStart=/bin/sh -c 'sleep 120 && exec /opt/undervolt/bin/undervolt --core -50 --cache -50'

[Install]
WantedBy=multi-user.target
```

## 4. Idle power and management-engine hygiene

Tune only after the soak passes.

**C-states and ASPM.** In BIOS, enable C states, Enhanced C-states, Speed Shift and Package C State Limit **Auto** [2]. The manual pages read here show no ASPM option, so set it from Linux, as `anubis-power.service` does:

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

Check with `turbostat --quiet --Summary --interval 30`. On Coffee Lake, one PCIe device without ASPM can hold the package at PC3; one laptop saved about 3 W more in PC8 [13]. Suspect the NICs, the Wi-Fi card and SATA link power. For the last, try `med_power_with_dipm` in `/sys/class/scsi_host/host*/link_power_management_policy` by hand, and revert it if `ata` errors appear. Do not deploy `powertop --auto-tune`: it also suspends USB devices, including a KVM's keyboard. After enabling ASPM, watch `journalctl -k | grep -i aer` for a day and revert on link errors.

After 24 hours idle, `cat /sys/devices/system/clocksource/clocksource0/current_clocksource` must still say `tsc`. Some Coffee Lake systems fall back to `hpet` after PC10 [14], which makes Postgres timestamps expensive. If it flips, set the package limit to C8.

**AMT/ME.** Dell lists iAMT for its i5 and i7 options [1]; assume the 9900T exposes it too.

1. While MEBx is still reachable, change its default password, store it in Vaultwarden, and unconfigure or disable manageability.
2. *Then* set AMT BIOS Features to Disabled. That order matters, because disabling it removes MEBx access [6].
3. Leave the i219-LM port unplugged. Wired AMT uses that port only. Use an i210 or i225 port; `ls -l /sys/class/net/*/device/driver` shows `e1000e` for the port to avoid.
4. From another node, `nc -zv -w2 <gateway-ip> 16992 16993 16994 16995 623 664` must fail on every port. Frank or the provisioning run supplies the IP.

## 5. What the silicon is good for

**CPU inference.** The 9900T has AVX2 but no AVX-512 or VNNI. One controlled test measured only a 1.27× INT8 gain on an AVX2-only CPU [15], and INT8 can saturate on such parts [16]. Compare FP32 and INT8 on 500 fleet documents first. Maksoor's i5-12500 has AVX-VNNI, so this is not the fleet's best INT8 chip.

**UHD 630 compute.** OpenVINO still lists UHD Graphics [17], but on Ubuntu 26.04 install `intel-opencl-icd-legacy` (24.35), not `intel-opencl-icd`. That branch gets no new features [7], and the iGPU spends from the same 30 W. Benchmark it first.

**Quick Sync.** The media driver covers H.264 plus 8- and 10-bit HEVC encode and decode, VP9 decode only, and no AV1 [18]. Gen9 needs the old Media SDK runtime [19], and `libmfx1` has no candidate in Lumen's 26.04 repositories. Use FFmpeg's `h264_vaapi` and `hevc_vaapi`, not `_qsv`.

## 6. Fleet role

### What the fleet needs today (checked 2026-12-28)

- `lumen-pgvector` (PG16, pgvector 0.8.2) holds 2.9 GB on disk: `litellm` 1.8 GB and `research` 940 MB, with a 330 MB HNSW index. **It has no size problem.** `wal_level` is `replica` with 10 WAL senders, so it can already feed a standby.
- Lumen's root is 84% full and `/data/lumen` 83%. It also hosts six more Postgres containers, Qdrant, Chroma, LiteLLM and Ollama. **The problem is concentration.**
- Gitea on Anubis sits at a load of 0.06 with 25 GB of RAM free. No Gitea or Dagger runner was found there or on Lumen, and policy is that builds run on Lumen.
- Embeddings (`nomic-embed-text`, `bge-m3`) run on Lumen's CPU through Ollama. `lumen-rerank.service` was disabled and inactive.

### Trade-off

| Role | Fit, fanless | Fleet value | Main risk | Verdict |
|---|---|---|---|---|
| Postgres/pgvector and orchestrator state hub | **Strong.** RAM-bound, bursty, low average CPU | **High.** Moves state off a crowded host | No ECC; needs mirrored SSDs | **Primary** |
| Embedding/reranker server | **Fair.** Small models suit it; no VNNI | **Medium.** Gives the reranker a home | Bulk re-embeds are sustained load | **Co-tenant, capped** |
| Gitea/Dagger build runner | **Poor.** All-core for minutes, heavy scratch writes | **Low.** Anubis is idle; policy puts builds on Lumen | Lives at the thermal limit, wears the SSD | **No** |

The return comes from failure isolation, not speed: Lumen cannot be its own standby. The 64 GB buys headroom: a 768-dimension vector takes 3,080 bytes [20], so ten million need about 31 GB before index overhead, or half that as `halfvec`.

### Recommended layout

- S4510 on M.2: OS, plus the phase 1 standby. A 2.9 GB database fits easily, and the drive has power-loss protection.
- **Before phase 2**, add two 2.5" SATA SSDs with power-loss protection as `md` RAID1 for Postgres. One drive suits a disposable standby, not a primary.
- **Phase 1:** streaming standby of `lumen-pgvector`, same `pgvector/pgvector:pg16` image. The primary listens only on `127.0.0.1:5433`, so it needs a tailnet listener, a replication role and a `pg_hba` entry: a separate, gated change.
- **Phase 2:** after 30 clean days, consider a switchover. Checksums are off today; enable them with `pg_checksums` in that window, because this node has no ECC.
- **Phase 3:** move small orchestration databases such as Temporal and n8n one at a time.

Starting values: `shared_buffers=16GB`, `effective_cache_size=44GB`, `maintenance_work_mem=4GB`, `max_parallel_maintenance_workers=4`. HNSW builds are faster when the graph fits in `maintenance_work_mem` [20], but they are sustained load, so run them at night.

Keep inference from starving the database:

```ini
# /etc/systemd/system/inference.slice
[Slice]
CPUWeight=20
CPUQuota=800%
MemoryMax=12G
```

Run the reranker with `Slice=inference.slice` and 6–8 threads. The recorded baseline is a 236 ms median for a 20-document pool on 16 Xeon threads. Move it only if the gateway comes close.

## 7. Go-live gates

1. Adapter polarity metered and leads tug-tested; SSD passes its long self-test; four clean memtest passes.
2. Power profile chosen from stage B; `egw-powercap check` passes after a cold boot.
3. Stages A–C pass, with logs and room temperature kept.
4. `thermald` drop-in active and the cap still at its set value after a forced trip. Lower the CPU trip to 60000, load the box, let it cool, then check.
5. AMT ports closed from another node; clocksource still `tsc` after 24 hours.
6. Watchdog enabled as on Anubis (`iTCO_wdt`, `RuntimeWatchdogSec=120s`); node registered in fleet state.
7. Seven days as a standby with zero `CoreThr` and the SSD at or below 60 °C.

**Still unknown until bench day:** whether firmware locks the RAPL register, whether voltage control is locked, sustained clocks at each cap, M.2 clearance to the lid, and wall power.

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
21. Intel, D3-S4510 M.2 product specification 338122-001: https://www.ssd.group/wp-content/uploads/2022/07/V-49100094-000-d3-s4510-m-2-avd-prod-spec-338122-001us.pdf
22. Dell, same guide, Attach the DC power connector: https://www.dell.com/support/manuals/en-hn/dell-edge-gateway-5200/egw-5200-users-guide/attach-the-dc-power-connector?guid=guid-7e8a918b-a12f-4847-bdc3-5b55987e44b0&lang=en-us
23. Dell, EGW-5200 Service Manual: https://www.manualslib.com/manual/2574402/Dell-Emc-Edge-Gateway-5200.html
24. Honeywell/Solstice PTM7950 product data: https://ws.solstice.com/us/en/products/advanced-semiconductor-materials/thermal-management/phase-change-materials/ptm7950
25. Krayden, PTM7950 application notes: https://www.krayden.com/products/solstice-ptm7950
26. Intel, undervolting locked processors: https://www.intel.com/content/www/us/en/support/articles/000094707/processors.html
27. Linux `arch/x86/kernel/msr.c` (lockdown and taint), coreboot `intelblocks/msr.h` (lock bit 20 of 0x194), and linvolt's notes on firmware locks: https://github.com/Valranir/linvolt
