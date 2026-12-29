# Ryzen 9 9900X + X870E Tomahawk in a CSE-836: low-idle server and T5810 migration blueprint

*Research brief, batch S3, 2026-12-28. Target: replace Lumen (Dell Precision T5810, 108 W average) with a GPU-less Ryzen 9 9900X host on Ubuntu 26.04 or Debian, `systemd` only.*

**Evidence level.** Nothing here was run on the new hardware. **[M]** = measured on Lumen, 2026-12-28. **[n]** = external source, listed at the end. **[E]** = my estimate, to be replaced by a meter reading. The 108 W figure is Frank's.

## Bottom line

1. **The CSE-836 is a 3U chassis, not 4U.** It is 5.2 in (132 mm) tall [1]. That caps CPU cooler height and makes a 120 mm fan wall a cut-and-print job. If 4U was the intent, the 24-bay sibling is the CSE-846.
2. **Drives decide the power bill, not the CPU.** NVMe-only, expect about 66 W average and $144/year saved [E]. Add an HBA, an expander backplane and eight spinning disks and the box uses *more* than the T5810.
3. **65 W Eco Mode does not lower idle.** It caps package power under load. Lumen averages about 5% CPU busy [M], so Eco Mode buys quiet and thermal margin, not kilowatt-hours.
4. **This board gives up two things the T5810 has or needs.** MSI documents only non-ECC memory support [7], and there is no BMC. Lumen's ECC is earning its keep: the state store records about 600 corrected errors in one August storm, with DIMM4 suspect.
5. **Settle the target before buying.** The fleet has a competing M70q replacement plan (Orchestrator 19), and the 2026-08-11 directive aims for a ~35 W-class low-core host. Lumen uses 17 GB of RAM and roughly 2.4 busy threads today [M].

**Recommendation:** build it NVMe-first, leave the backplane unpowered, and add spinning disks only for a named workload.

## Baseline: where the 108 W goes

| Item | Value |
|---|---|
| CPU package / DRAM (RAPL, 45 s) | 44 W / 4 W [M] |
| CPU busy, 45 s sample / `sar` day average | 5.4% / 5.4% of 44 threads [M] |
| Everything else at the wall | ~60 W (board, eight NVMe drives, GPU, NIC, fans, PSU loss) |
| PCIe ASPM | Off on 22 of 25 links, including all eight NVMe drives, which support L1. Dell's firmware declares no ASPM support [M] |
| Data in use | root 374 GB, `/data/lumen` 365 GB, `/scratch` 1.1 TB [M] |
| Workload | 80 running system services, 65 timers, 37 containers [M] |

More than half the draw is platform overhead: the part a new build can win, or lose again through add-in cards. Do not force ASPM on the T5810 to chase it; that is a stability gamble on the live host.

## 1. CPU limits and BIOS checklist

### What the power limits do

| Profile | PPT / TDC / EDC | Use |
|---|---|---|
| Stock (120 W TDP) | 162 W / 120 A / 180 A [3] | Benchmark reference only |
| 105 W class | 142 W / 110 A / 170 A [4] | If builds prove too slow |
| **65 W Eco** | **88 W / 75 A / 150 A** [3][4] | **Default** |
| Custom low | 65 W / 60 A / 120 A [E] | Experiment for summer or noise |

The curve flattens early. A 9950X scored 48,011 in Cinebench R23 at about 309 W, 46,904 at 253 W and 42,336 at 160 W [6]: 37% less power than the 253 W point for 10% less score. The 9900X is less forgiving at 88 W. PC Gamer found it slower than a Ryzen 9 7900 in all-core work in that mode, and wished for an 80 or 90 W TDP option [5]. I found no trustworthy 9900X score at 88 W. Plan on 15 to 25% less all-core throughput and almost no loss on one to four threads [E].

Below 88 W, the I/O die's roughly fixed draw takes a larger share, so work per joule can get worse [E]. Test it: run one fixed compile job at 65, 88 and 142 W and record watt-hours per job.

### Checklist

MSI's board manual does not document these menus, so paths are the usual MSI AM5 layout and **must be confirmed on screen**. Item names marked † appear in an ASUS X870E BIOS manual [9], which shares AMD's firmware base. Update the BIOS first, load defaults, then change one group at a time with a meter reading after each.

| # | Setting | Value | Usual location | Why |
|---|---|---|---|---|
| 1 | ECO Mode † | 65 W | OC > Advanced CPU > AMD Overclocking | Applies 88/75/150. Do not also set manual PBO limits |
| 2 | Core Performance Boost | Auto (on) | OC > Advanced CPU | Keeps single-thread burst |
| 3 | Global C-state Control † | Enabled | OC > Advanced CPU | Explicit value; Auto varies by BIOS |
| 4 | Power Supply Idle Control † | Low Current Idle | Same | "Typical" holds a higher idle floor. Revert first if idle hangs appear |
| 5 | CPPC, Preferred Cores | Enabled | Same | Needed by `amd_pstate` |
| 6 | EXPO | Off; JEDEC speed | OC > DRAM | Lower SoC voltage. Use 2 DIMMs, not 4 |
| 7 | Curve Optimizer | Off at first | AMD Overclocking | Instability on a database host costs more than it saves |
| 8 | Native ASPM † | Enabled | Settings > Advanced > PCIe | Gives Linux control of link states |
| 9 | CPU PCIe ASPM † | L1 | Same | Skip L0s |
| 10 | M2_2 link | Force x4 | Same | **Disables the USB4 ports** [7] |
| 11 | Wi-Fi / Bluetooth | Disabled, or pull the module | Integrated Peripherals | Unused radio and PCIe link |
| 12 | HD Audio (ALC4080) | Disabled | Same | Unused USB device |
| 13 | Integrated graphics | Enabled, minimum memory | Integrated Graphics | Only local console on a headless box |
| 14 | Restore after AC loss | Power On | Power Management | Lumen relies on this today |
| 15 | ErP Ready † | **Disabled** | Power Management | Only affects S4/S5 [9]; can break Wake-on-LAN. No benefit on a 24/7 host |
| 16 | SMT, both CCDs | Enabled | OC > Advanced CPU | Disabling a CCD throws away the burst you paid for |

If you enter PBO limits by hand, check the unit. Some boards take milliwatts and milliamps.

### X870E pitfalls

- **Two chipsets.** X870E is a pair of daisy-chained Promontory 21 chips at up to about 7 W each [10]. You cannot switch one off. The second chip can cost up to $24/year against a single-chip board.
- **USB4.** The ASM4242 controller shares CPU lanes with M2_2. Forcing M2_2 to x4 disables the USB4 ports [7][8]. Populate M2_2 and do that.
- **Slot choice.** PCI_E1 is CPU-attached x16. PCI_E3 is only x4 through the chipset [7]. With no GPU, any HBA belongs in PCI_E1.
- **NIC.** There is one Realtek 8126 5 GbE port and no Intel NIC [7]. Lumen's kernel already supports the 8126 in `r8169` [M].
- **Review idle figures scatter.** This board family is reported at 45 to 50 W, 80 W, 85 W and 108 W [11][12][13][14] on differing benches. The best anchor is heise's stock 9900X: 41 W idle, 212 W load [15].

**If ECC or a remote console matters more than this exact board,** price ASRock Rack's B650D4U family: Ryzen 9000 support on a single B650E chipset [16]. Confirm its BMC and ECC support first.

## 2. Linux tuning and ROI

### CPU driver

Lumen's Ubuntu 7.0 kernel is built with `amd_pstate` defaulting to mode 3 (active) and without the dynamic-EPP option [M]. The boot parameter is therefore redundant on Ubuntu; set it on Debian after checking `/sys/devices/system/cpu/amd_pstate/status`.

**Do not carry over `lumen-power.service`.** It writes `schedutil` to every core [M]. Active mode offers only the `performance` and `powersave` governors, so that write fails. Here `powersave` is the dynamic governor, not a low clock lock. EPP biases the hardware from performance (0x0) to efficiency (0xff) [17].

```bash
#!/bin/bash
# /usr/local/sbin/lumen-power-apply
set -euo pipefail
EPP="${1:-balance_power}"
[ "$(cat /sys/devices/system/cpu/amd_pstate/status)" = active ] || { echo "amd_pstate not active" >&2; exit 1; }
for p in /sys/devices/system/cpu/cpufreq/policy*; do
  echo powersave > "$p/scaling_governor"
  echo "$EPP" > "$p/energy_performance_preference"
done
for h in /sys/class/scsi_host/host*/link_power_management_policy; do
  [ -w "$h" ] && echo med_power_with_dipm > "$h" || true
done
echo "EPP: $(sort -u /sys/devices/system/cpu/cpufreq/policy*/energy_performance_preference)"
```

```ini
# /etc/systemd/system/lumen-power-apply.service
[Unit]
Description=Lumen power policy (amd_pstate EPP, SATA link power)

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/lumen-power-apply balance_power

[Install]
WantedBy=multi-user.target
```

Compare `balance_power` with `balance_performance` for 24 hours each, and keep the latter if gateway p95 latency moves by more than 10%. EPP barely changes idle, because idle cores are already asleep.

Set PPT in BIOS. Linux reads AMD package energy through RAPL but offers no in-tree control for the socket limit.

### PCIe ASPM and devices

1. Boot and read the truth: `sudo lspci -vvv | grep -E '^[0-9a-f]|LnkCtl:|L1SubCtl1:'` and `sudo dmesg | grep -i aspm`.
2. If `dmesg` says the OS lacks ASPM control, fix BIOS item 8. Do not reach for `pcie_aspm=force`.
3. Enable L1 per device through `/sys/bus/pci/devices/<address>/link/l1_aspm`, NVMe first. This sysfs route is the r8169 maintainer's own suggestion [18].
4. **Treat the NIC last.** One homelab with firmware-forced ASPM on `r8169` nodes hit transmit timeouts and host lockups under load [19]. This host carries tunnels and Commander. Leave NIC ASPM at the driver default, and enable L1 only after a week of clean soak. A watt is worth $3.42/year.
5. Do not run `powertop --auto-tune` as a service; it changes USB and NIC settings wholesale. Use it to find candidates, then pin each with a udev rule.
6. Swap the watchdog. Lumen uses `softdog` because Dell locks the Intel timer. AMD's is `sp5100_tco`, present in the current kernel [M]. Keep `RuntimeWatchdogSec=60`.
7. Do not copy `mitigations=off` by reflex. This host runs agent-written code.

AMD desktop parts do not report Intel-style package C-states, so judge by wall watts and `turbostat --Summary --show Busy%,PkgWatt`.

### HBA choice

| Card | Typical power | Verdict |
|---|---|---|
| None (four onboard SATA ports) | 0 W | **First choice for up to four disks** |
| 9500-8i | 5.96 W [20] | Choice if an HBA is required |
| 9400-8i | 10.05 W [20] | Acceptable if already owned |
| 9300-8i | 13.0 W, 19 W worst case [20] | Costs about $27/year more than the 9500-8i; needs direct airflow |

### ROI

**Rate.** PG&E E-TOU-C, effective 2026-06-01: summer $0.52240 peak and $0.39940 off-peak; winter $0.39757 and $0.36757. Peak is 16:00 to 21:00 daily. Baseline usage gets an $0.08140 credit, and prices change again on 2027-01-01 [21]. A flat 24/7 load blends to **$0.391/kWh**. That treats the server as above-baseline usage; inside baseline, use $0.310. Confirm the plan on the actual bill.

T5810 today: 108 W × 8.76 = 946 kWh, or **$370/year**.

Model [E]: 47 W base (board, CPU, RAM, one NVMe), 13 W workload adder, 4 W fans, 2 W extra NVMe. Disks at 5.3 W idle [22] and add-in cards are divided by 90% PSU efficiency. The expander is assumed at 10 W because I found no published figure.

| Configuration | Avg W | kWh/yr | Cost/yr | Versus T5810 |
|---|---|---|---|---|
| **A. NVMe only, no HBA** | **66** | **578** | **$226** | **saves 368 kWh, $144** |
| B. A + 4 disks on onboard SATA | 92 | 802 | $314 | saves $56 |
| C. A + 9500-8i + expander + 8 disks | 131 | 1,146 | $448 | **costs $78 more** |
| C2. As C, all disks in standby | 95 | 835 | $326 | saves $44 |
| D. As C with 16 disks | 178 | 1,559 | $609 | costs $240 more |

- Configuration A could land anywhere from 55 to 80 W, which is $96 to $181/year saved.
- Each always-spinning disk costs about $20/year. Behind an HBA and expander, break-even is four disks.
- Simple payback for A: 3.5 years at $500 of parts, 5.6 at $800, 8.3 at $1,200. I did not price parts; get a live DDR5 quote first.
- Eco Mode's own contribution is under $13/year, even assuming 5% of hours at full load.

Measure with a plug-in, non-networked watt meter, seven days before and seven after. Smart plugs stay out by standing order.

## 3. CSE-836 chassis conversion

### Fit

The chassis accepts ATX and E-ATX and has seven full-height slots [1]; the board is 244 × 305 mm ATX [7]. At 132 mm external height, keep the cooler at **110 mm or less**. Lumen's Noctua NH-D9DX i4 3U is a 110 mm design, so check Noctua for an AM5 kit before buying another. The front-panel ribbon is Supermicro's 16-pin type; the MSI header needs a breakout cable.

### Fans

Stock cooling is three 80 × 38 mm, 7,000 RPM middle fans and two 80 × 32 mm, 6,700 RPM rear fans [2]. Two routes work:

| Route | Work | Trade-off |
|---|---|---|
| **80 mm swap (start here)** | Printed carriers put Noctua NF-A8 fans in the stock positions [23] | Reversible and keeps hot-swap; low pressure across 16 loaded bays |
| **120 mm wall** | A printed SC836 wall exists; you destroy the metal one to fit it [24] | Quieter per unit of airflow; permanent; must be sealed to the lid and sides |

A 120 mm frame leaves roughly 9 mm of vertical slack [E], so dry-fit with the lid on before cutting. One owner instead added a printed front shroud with three 120 mm fans [25]. For configuration A, the 80 mm swap is enough.

- **Header limits.** SYS_FAN1 to 6 supply 1 A each, CPU_FAN1 2 A and PUMP_SYS1 3 A [7]. Read the stock fan label before plugging it into a 1 A header.
- **Fan control on Linux is doubtful.** Many MSI boards use a Nuvoton chip that mainline drivers can read but not control [E]. Set curves in BIOS, and check with `sudo sensors-detect`.
- **BIOS cannot see disk temperature.** Give the disk wall a fixed minimum speed, found by testing: warmest disk at 45 °C or below in a scrub at summer ambient. Seagate's limit is 60 °C [22].
- Blank every empty bay so air does not skip the populated ones.

### Power supply

| Option | Noise and efficiency | Verdict |
|---|---|---|
| **One PWS-920P-SQ** | Platinum, 94% [1]; Supermicro calls it super quiet [26]; an owner cites 23 dBA at 300 to 400 W [27] | **Default.** Recent used listings ran about $23 to $38 |
| PWS-501P-1R | 500 W Platinum; one owner finds it far quieter than the older 801 [28] | Better loaded at 66 W; limited spin-up margin |
| ATX conversion | Quietest | Metalwork, loses hot-swap, weak 5 V rail for 16 disks |

Run one module and shelve a second as a cold spare; Lumen is already on a UPS. Check whether the distributor alarms with one bay empty.

### Backplane

Read the board label first. Your variant decides the HBA.

| Variant | Wiring | Fit |
|---|---|---|
| TQ | 16 individual ports | Best with onboard SATA |
| A / BA | Direct-attach, mini-SAS | Four disks through one reverse-breakout cable, no HBA |
| EL1 / E16 / BE1C | Expander | Needs a SAS HBA; expander power is always on |

Budget for 16 Exos-class disks, from Seagate's currents [22]:

| Rail | Idle | Peak |
|---|---|---|
| 12 V | 5 A | 32 A spin-up DC (388 W); 46 A instantaneous |
| 5 V | 5 A | 19 A |

- Connect **all four** backplane power inputs (PWR1 to PWR4) [29]. One Molex chain is not enough for 16 disks.
- Enable staggered spin-up in the HBA; with a 500 W module it is mandatory.
- With no disks installed, leave the backplane unpowered.
- Before full spin-down (1.3 W), try Seagate's Idle_B (3.5 W) and Idle_C (2.7 W) states [22], which avoid start-stop wear.

### Storage layout

| | ZFS 2.4.1 | Btrfs | mdadm + ext4/XFS |
|---|---|---|---|
| Checksums and self-heal | Yes | Yes (RAID1/10) | No |
| Parity RAID | RAIDZ | Avoid RAID5/6 | RAID5/6; mind the write hole |
| Snapshots, send/receive | Best | Good | LVM only |
| Ubuntu 26.04 | Prebuilt module [M] | In kernel | In kernel |
| Debian | DKMS build on each kernel | In kernel | In kernel |
| Best role here | **Data and disk pools** | Single-disk scratch | **Boot and root** |

Recommended, assuming the 1.84 TB in use:

- **M2_1 + M2_2 (CPU lanes), 2 × 2 TB:** mdadm RAID1 for `/boot` and an ext4 root of about 300 GB, with a second ESP kept in sync. The remainder is a ZFS mirror for `/data/lumen` and databases. Avoid ZFS root: Ubuntu 26.04 uses dracut, and initramfs repair on a headless box is a fleet no-go.
- **M2_3 (chipset), 2 to 4 TB:** single-disk XFS for `/scratch`. Today's is a RAID0, so no redundancy is lost.
- **SAS/SATA pool, only if needed:** mirrored pairs up to four disks, RAIDZ2 from six. No databases, logs or containers here, or it never sleeps. Use `smartd -n standby`.
- ZFS: `ashift=12`, `compression=lz4`, `atime=off`, `recordsize=16K` for database datasets, and a 4 to 8 GB ARC cap.
- The board has four M.2 slots and Lumen has eight NVMe drives. Consolidate; do not move the old PM951s.

Without ECC, ZFS can faithfully checksum data already damaged in RAM, so memory testing is not optional.

## 4. Migration: T5810 to 9900X

**Honest target.** With one IP, single-writer SQLite and one tunnel identity, true zero downtime is not available. A realistic goal is **no data loss and one blip of two to five minutes** at cutover, with per-service freezes under a minute.

The Postgres estate is small: six clusters of 48 to 74 MB and one pgvector cluster of 2.9 GB [M]. Only pgvector justifies streaming replication.

Temporary identity: hostname `lumen-next`, address **192.168.8.161** (no ping reply on 2026-12-28; reserve it on the router first).

### Phase A: build and soak (T-14 to T-3 days)

- [ ] Full Ubuntu Server install, **not minimized**. Same `lumen` UID and GID.
- [ ] memtest86+ overnight, then 24 hours of `stress-ng` plus a ZFS scrub. No machine-check events in `journalctl -k`.
- [ ] Record wall watts for: BIOS defaults, after the checklist, after Linux tuning.
- [ ] Prove remote recovery: KVM attached, power restored after AC loss, watchdog reboot tested.
- [ ] Find hard-coded identity. Fifteen files mention `ens1` or the LAN address today [M]:

```bash
ssh lumen@192.168.8.160 'grep -rlE "ens1|192\.168\.8\.160" /etc/systemd/system /etc/netplan /home/lumen/bin'
```

### Phase B: seed while the T5810 stays live (T-3 days)

- [ ] Save the inventory, which is also the rollback list:

```bash
ssh lumen@192.168.8.160 'mkdir -p /scratch/migrate && systemctl list-units --type=service,timer --state=active --no-legend --plain | cut -d" " -f1 > /scratch/migrate/active-units.txt && systemctl list-unit-files --state=enabled --no-legend | cut -d" " -f1 > /scratch/migrate/enabled-units.txt && docker ps -q | xargs docker inspect --format "{{.Name}} {{.Config.Image}} {{.Image}}" > /scratch/migrate/images.txt && wc -l /scratch/migrate/*.txt'
```

- [ ] Copy unit files **without** the enablement links. A plain `rsync -a` also copies the `*.wants` symlinks, and the new host would start duplicate writers at next boot:

```bash
ssh lumen@192.168.8.160 'sudo rsync -aHAX --info=progress2 --exclude="*.wants/" --exclude="*.requires/" -e "ssh -i /home/lumen/.ssh/id_ed25519 -o StrictHostKeyChecking=accept-new" --rsync-path="sudo rsync" /etc/systemd/system/ lumen@192.168.8.161:/etc/systemd/system/'
```

- [ ] Delete the copied `lumen-power.service`; use section 2.
- [ ] Seed `/home/lumen`, `/data/lumen` and needed parts of `/scratch` with the same `rsync` form. Live database files copied now are placeholders.
- [ ] Move images with `docker save` and `docker load`, then compare IDs with `images.txt`. Some are local builds with no registry copy, and a changed base image can alter collation and corrupt text indexes.
- [ ] Keep three identities off the new host: `tailscaled` state, `cloudflared` credentials, and all timers. A second connector on the same tunnel would receive live traffic.

### Phase C: rehearse (T-1 day)

- [ ] Restore every database from copies and start each service with outbound writes blocked.
- [ ] Run `systemd-analyze verify` on every custom unit, and compare `systemctl --failed` across hosts.
- [ ] Time the whole sequence. Do not schedule cutover until two rehearsals pass.

### Database procedures

**SQLite** (`queue.db`, `minerva.db`, `alerts.db`, Chroma and others). Never `rsync` a live WAL database. Stop its writers, then:

```bash
ssh lumen@192.168.8.160 'set -e; mkdir -p /scratch/migrate/db; for f in /home/lumen/agents/work-queue/queue.db /home/lumen/minerva/minerva.db /home/lumen/agents/alert-queue/alerts.db; do o=/scratch/migrate/db/$(basename $f); sqlite3 "$f" "PRAGMA wal_checkpoint(TRUNCATE);"; sqlite3 "$f" ".backup $o"; echo "$f $(sqlite3 "$o" "PRAGMA integrity_check;")"; done; sha256sum /scratch/migrate/db/*.db'
```

On arrival, compare hashes, delete stale `-wal` and `-shm` files beside the target, then move the file into place. Copy Chroma's whole directory with the service stopped, because its index lives outside SQLite.

**Six small Postgres clusters.** Stop the app, stop the database container cleanly, `rsync` the data directory, start the same image ID on the new host, compare row counts. Take a `pg_dump` first as an independent fallback.

**pgvector (2.9 GB).**

1. Create a replication role. Keep its password in a 0600 `.pgpass`, never on a command line.
2. Reach the loopback-bound port through an SSH tunnel. Run `pg_basebackup -X stream -C -S lumen_next -R -P` from the same image.
3. At cutover, stop writers and confirm `pg_current_wal_lsn() = replay_lsn` in `pg_stat_replication`. Then run `SELECT pg_promote();`.
4. Check `postgresql.auto.conf`. A base backup carries over the source's `listen_addresses`, which has bitten this fleet before.
5. If you abort, drop the replication slot, or WAL fills the T5810's root, already 84% full [M].

Take Redis and Qdrant with the service stopped. Rebuild Prometheus if history is not needed.

### Phase D: cutover (T0, Frank present)

Drive this through Horus, so the control path does not depend on Lumen. Run network steps under detached `systemd-run` with a ten-minute rollback timer.

| Step | Action | Gate |
|---|---|---|
| 1 | Run critical, important and offsite backups on the T5810 | All succeed; snapshot IDs recorded |
| 2 | Stop T5810 timers, then dispatch and workers | No claimed work in `wq` |
| 3 | Stop writers; run the final database procedures and delta `rsync` | Hashes match, integrity `ok`, lag zero |
| 4 | **Add 192.168.8.162 to the T5810** and log in through it | You can still reach the old host after it loses .160 |
| 5 | Stop `cloudflared` and `tailscaled` on the T5810; release .160 | Old identity dark |
| 6 | Move Tailscale state and tunnel credentials; bring up .160 on `lumen-next` | LAN, tailnet and tunnel all answer |
| 7 | Start databases, then LiteLLM and gateways, then apps, then timers | Each tier healthy before the next |
| 8 | Enable units from `enabled-units.txt`; reboot once | Comes back unattended, `systemctl --failed` empty |
| 9 | First backup from the new host within one hour | Test restore passes |

The new host keeps its own MAC addresses. Never clone Lumen's `enp0s25` MAC. The vault stack runs on other nodes and stays out of scope.

### Phase E: soak and rollback

- **Roll back within ten minutes** if any database fails integrity, the tunnel or tailnet is down, or a control-plane service will not start. Stop writers on the new host, release .160, and restart the T5810 from `active-units.txt`.
- **After new writes land, rollback is a reverse migration.** Copy the databases back with the same procedures, or lose the difference.
- Keep the T5810 fenced and its arrays intact for 14 days. Leave it powered off except for checks, or the savings do not start.
- Close out with seven days of meter data. Above 80 W average, revisit ASPM, backplane and disks before the CPU.

## Buy and decide list

1. Confirm the target: this build or the M70q plan.
2. Confirm the chassis: 3U CSE-836 or 4U CSE-846.
3. Accept no documented ECC and no BMC, or switch boards.
4. Read the backplane label before ordering any HBA or cable.
5. Order: 110 mm-class AM5 cooler, 2 × 32 GB DDR5 at JEDEC speed, 2 × 2 TB NVMe, one scratch NVMe, one PWS-920P-SQ, 80 mm fans with printed carriers.

## Sources

Accessed 2026-12-28. Forum, reseller and aggregator items are single reports, not specifications.

1. Supermicro, SC836BA-R920B: https://www.supermicro.com/en/products/chassis/3U/836/SC836BA-R920B
2. Supermicro, SC836BE26-R920B parts list: https://supermicro.com/products/chassis/3U/836/SC836BE26-R920B
3. Hardware Busters, 9900X review: https://hwbusters.com/cpu/amd-ryzen-9-9900x-cpu-review-performance-thermals-power-analysis/
4. AMD Community, Eco Mode equivalents: https://community.amd.com/t5/pc-processors/need-configuration-help-with-amd-ryzen-9-7950x/m-p/610171
5. PC Gamer, 9900X review: https://www.pcgamer.com/hardware/processors/amd-ryzen-9-9900x-review/
6. Notebookcheck, 9950X power scaling: https://www.notebookcheck.net/Ryzen-9-9950X-tested-at-different-power-levels-CPU-shows-excellent-perf-watt-and-beats-Ryzen-9-7950X-using-less-power.865020.0.html
7. MSI, MAG X870E Tomahawk WiFi manual: https://download-2.msi.com/archive/mnu_exe/mb/MAGX870ETOMAHAWKWIFI_English.pdf
8. MSI, lane sharing on X870E/X870: https://www.msi.com/blog/pcie-lane-bifurcation-and-bandwidth-sharing-on-msi-x870e-x870-motherboards
9. ASUS, ROG Strix X870E BIOS manual: https://dlcdnets.asus.com/pub/ASUS/mb/13MANUAL/E25598_ROG_STRIX_X870E_Series_BIOS_Manual_EM_WEB.pdf
10. Angstronomics, Promontory 21: https://www.angstronomics.com/p/site-launch-exclusive-all-the-juicy
11. Vivid Repairs, board review: https://www.vividrepairs.co.uk/msi-mag-x870e-tomahawk-wifi-review
12. Technoyard, board review: https://technoyard.com/2026/03/17/mag-x870e-tomahawk-wi-fi-review/
13. Tom's Hardware, Tomahawk MAX PZ variant: https://www.tomshardware.com/pc-components/motherboards/msi-mag-x870e-tomahawk-max-wifi-pz-review/3
14. Tech4Gamers, board review: https://tech4gamers.com/msi-mag-x870e-tomahawk-wifi-review/
15. heise, 9900X test: https://heise.de/-9834827
16. ASRock Rack, B650D4U manual: https://download.asrock.com/Manual/B650D4U-2L2TBCM.pdf
17. Linux kernel, amd-pstate: https://docs.kernel.org/admin-guide/pm/amd-pstate.html
18. Linux kernel list, r8169 ASPM via sysfs: https://lkml.rescloud.iu.edu/hypermail/linux/kernel/2003.2/03118.html
19. jomcgi-org/homelab PR 10425: https://github.com/jomcgi-org/homelab/pull/10425
20. ComputingForGeeks, HBA comparison: https://computingforgeeks.com/best-hba-card-truenas/
21. MyBigBill, PG&E TOU rates: https://www.mybigbill.com/blog/pge-time-of-use-rates
22. Seagate, Exos X18 manual copy: https://www.scribd.com/document/545344151/100865854-c and datasheet: https://www.seagate.com/www-content/datasheets/pdfs/exos-x18-mango-DS2045-1N-2007US-en_US.pdf
23. MakerWorld, 80 mm carrier: https://makerworld.com/en/models/205811
24. Printables, SC836 120 mm wall: https://www.printables.com/model/1162639-120mm-fan-wall-replacement-super-micro-3u-chassis
25. 45HomeLab forum: https://forum.45homelab.com/t/fan-noise-what-kind-brand-model-are-the-included-fans-in-the-chassis-backplane-config/73
26. Supermicro FAQ 25078: https://supermicro.com/support/faqs/faq.cfm?faq=25078
27. HardForum, 846 quiet options: https://hardforum.com/threads/supermicro-846tq-r900b-quiet-options.1838623/
28. ServeTheHome forum: https://forums.servethehome.com/index.php?threads/need-supermicro-replacement-parts-where-to-get-for-reasonable-price.32840/
29. Supermicro, BPN-SAS2-836EL guide: https://www.supermicro.com/manuals/other/BPN-SAS2-836EL.pdf
