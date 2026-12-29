# Multi-gig PoE switching, CAKE SQM and Topton firewall blueprint

*Batch S5, 2026-12-28. Research only: no router, switch or firewall was touched.*

**Evidence level.** "Source-verified" means read in the upstream code tonight. "Tested" means run in an isolated network namespace. "Measured" means a read-only probe from Lumen tonight. "Fleet record" means `lumen_state` or a landed report. Bracketed numbers are web sources.

## Bottom line

1. **The popular OPNsense tunable is backwards.** `dev.igc.N.eee_control=0` turns Energy Efficient Ethernet on. The driver default is already off. Delete those entries.
2. **`pcie_aspm=off` does not disable ASPM on Linux.** It leaves the BIOS setting alone. Turn L1 off per NIC instead.
3. **The two Toptons need different care.** Linux works around the i226-V fault. It does nothing for the i225-V.
4. **Shape on the Topton, not the BE3600.** SQM on GL.iNet firmware gives up hardware acceleration.
5. **Settle the WAN path first.** Fleet records show a 6 GHz wireless hop upstream. A fixed CAKE rate is wrong on a link whose speed moves.
6. **Do not buy a PoE switch yet.** The core is already 24×2.5G managed, and no PoE device is on record. When one arrives, add one fanless 8-port switch.

## Corrections to the brief

| Brief | Actual state |
|---|---|
| Edge is a GL-BE3600 | Fleet gateway 192.168.8.1 is a Flint 3 (GL-BE9300). The BE3600 is the workbench router at 192.168.0.1 |
| BE3600 state | Recorded offline since June. Tonight it is on the tailnet via relay `sfo`, advertising no routes |
| MW-JSL has a 1 TB 970 EVO | Recorded with 256 GB NVMe, and 16 or 32 GB RAM depending on the record. It runs OPNsense 26.7.4_1 and was last seen 84 days ago |
| J6413 box | No fleet record. Confirm with `lspci -nn` and `dmidecode` |
| Upcoming PoE switch upgrade | The 2026-08-10 roster decision says no further switch is needed. This brief is newer, so section 5 sets a purchase gate |

## 1. Stable igc links at low idle power

### 1.1 Three faults that look alike

| Kernel log | Fault | Fix |
|---|---|---|
| `PCIe link lost, device now detached` | The NIC fell off the PCIe bus | ASPM, 1.2 |
| `NIC Link is Down` then `Up` | Copper link renegotiated | Cable, switch-side EEE, then force 1G as a test |
| `Detected Tx Unit Hang` or a watchdog timeout | Transmit ring stalled | ASPM first, then kernel version |

EEE tuning cannot fix a detached device.

### 1.2 ASPM

Intel traced I226 packet loss to slow wake-up from L1.2 and judged the extra power of L1.1 negligible [1]. The first patch checked the device ID before setting it, so it never ran; a follow-up repaired it [2].

| Platform | i226-V | i225-V |
|---|---|---|
| Linux 6.12.40 to 6.12.43 | Fix present but inert | No workaround |
| Linux 6.12.44+, 6.18, 7.x | L1.2 disabled | **No workaround** |
| OPNsense 26.7 | None | None |
| OPNsense 26.7.2 to 26.7.11 | All ASPM and L1.2 disabled | L1.2 disabled |

All rows are source-verified. The BSD drivers cite a separate Intel erratum for I225 that can strike while idle. Linux has no equivalent.

One owner of an i225-V rev 3 logged 8 detachments in 108 hours, six of them with `pcie_aspm=off` set. With `pcie_aspm.policy=performance` there were none in 68 hours [3]. That is one PC, but it matches the kernel documentation, where `off` only leaves the firmware's settings in place.

That policy also stops the NVMe drive from sleeping. Disable ASPM on the NICs only:

```sh
#!/bin/sh
# /usr/local/sbin/igc-aspm-off, run by a udev rule when igc binds
for d in /sys/bus/pci/drivers/igc/0000:*; do
  for s in l1_aspm l0s_aspm; do
    if [ -w "$d/link/$s" ]; then echo 0 > "$d/link/$s"; fi
  done
done
```

Clearing `l1_aspm` also clears the L1 substates (source-verified). If the `link/` files are missing, the BIOS has kept ASPM control. Disable it there.

### 1.3 EEE

**Linux** (source-verified)**:** `igc` switches EEE off at probe. Confirm with `ethtool --show-eee wan0`. Running `--set-eee eee off` then returns an error, which is harmless.

**OPNsense** (source-verified)**:** the sysctl reads and writes a variable named `eee_disable`. The default is 1, meaning disabled. Guides recommending 0 [4] enable the feature they mean to remove. Some owners report stable links with 0 [5], so EEE is probably not the main cause. Set no tunable, and expect `sysctl dev.igc.0.eee_control` to return 1.

**Switch side:** the core switch has a per-port EEE page. Turn it off on the firewall ports.

### 1.4 BIOS

Menu names follow the usual AMI layout and need checking on both units.

| Setting | Value | Why |
|---|---|---|
| ASPM and L1 substates on the four NIC root ports | Disabled | Removes the fault below the OS |
| ASPM on the NVMe root port | L1 | Keeps the idle saving |
| CPU C-states | Enabled | Saves idle power; not implicated in link loss |
| Restore on AC loss | Power on | A firewall must return unattended |

A six-port J6413/i226 box idled under 12 W, drew 14–15 W on one thread and 19–21 W under heavy load [6]. Measure the ASPM change on a Tapo P115 with `plug-ctl <plug> watts`, ten minutes before and after.

### 1.5 Order of work and acceptance

1. Record `lspci -vv`, `ethtool -i` and `uname -r`. For i225-V, `rev 03` is the wanted stepping.
2. Apply the BIOS settings and the script. On OPNsense, update to 26.7.11 and delete the `eee_control` entries.
3. Leave NVM firmware alone. One reporter moved an i226-V from 2.17 to 2.32 without curing the hang [7].
4. Soak for 72 hours: `iperf3` for one hour in every six, idle otherwise. Detachments also happen at rest.

**Pass:** no detach, link-down or transmit-hang lines, and no growth in `rx_missed_errors`.

## 2. Operating system

| | Debian 13 | OpenWrt 25.12.7 | OPNsense 26.7.11 |
|---|---|---|---|
| Kernel | 6.12 stable; needs .44+ | 6.12.122 | FreeBSD 15.1 |
| CAKE | Yes, single-queue | Yes, plus `cake_mq` backport [8] | Third-party module; stock shaper is FQ-CoDel [9] |
| Variable-rate SQM | `cake-autorate` supports it [10] | Supported [10] | Not supported |
| Rules | One nftables file | UCI, generates nftables | GUI and API |
| Fleet fit | Same tooling as other nodes | Image-based, easy rollback | Existing runbook; Suricata |

ServeTheHome judged the J6413 fast enough for 2.5 Gbit/s NAT [11]. I found no trustworthy benchmark of all three systems on this CPU.

**Decision.** J6413 (i226-V) runs Debian 13 as the edge router. The rules live in git, pass `nft -c` before loading, and fit existing fleet tooling. MW-JSL (i225-V) keeps OPNsense as the cold spare and IDS lab. Choose OpenWrt only if bench tests show one CAKE queue cannot fill the WAN.

## 3. Segmentation

### 3.1 Ports and VLANs

The fleet keeps 192.168.8.0/24, so no server is renumbered. IDs 10, 20, 30 and 99 match the existing SG250-26P plan (wq#3431).

| VLAN | Subnet | Members | J6413 port |
|---|---|---|---|
| 8 FLEET | 192.168.8.0/24, unchanged | Lumen, inference nodes, vault, Home Assistant | `fleet0`, untagged |
| 10 MGMT | 192.168.10.0/24 | Switch, AP and KVM admin pages | `trunk0.10` |
| 20 CLUSTER | Reserved | Spectrio players | none |
| 30 LAB | 192.168.30.0/24 | Bench, devices under test | `trunk0.30` |
| 50 IOT | 192.168.50.0/24 | Tapo P115, Roborock | `trunk0.50` |
| 99 BLACKHOLE | none | Trunk native VLAN, unused ports | none |

The other ports are `wan0` and `rescue0`, a direct laptop port for when the switch is misconfigured. Pin all four names by MAC in systemd `.link` files so an update cannot swap WAN and LAN.

**Keep inference inside FLEET.** Traffic within a VLAN is switched. Traffic between VLANs crosses a 2.5G router port, so separating model servers from callers makes the firewall the bottleneck.

**Use the BE3600 as the IoT access point.** Put it in AP mode on an access port in VLAN 50. That needs no VLAN tagging on vendor firmware. Reuse the current IoT SSID and password so the plugs rejoin without setup. Their addresses will change.

### 3.2 Ruleset

```nft
table inet edge
delete table inet edge
table inet edge {
  define WAN = "wan0"
  set private4 { type ipv4_addr; flags interval; elements = {
    10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10 } }
  set iot_ctl { type ipv4_addr; elements = {
    192.168.8.160, 192.168.8.177 } }          # Lumen, Home Assistant

  chain input {
    type filter hook input priority filter; policy drop;
    ct state established,related accept
    ct state invalid drop
    iif "lo" accept
    meta l4proto { icmp, ipv6-icmp } limit rate 50/second accept
    iifname { "rescue0", "trunk0.10", "tailscale0" } tcp dport 22 accept
    udp dport 41641 accept
    iifname { "fleet0", "trunk0.10", "trunk0.30", "trunk0.50" } meta l4proto { tcp, udp } th dport 53 accept
    iifname { "fleet0", "trunk0.10", "trunk0.30", "trunk0.50" } udp dport { 67, 123 } accept
    limit rate 5/minute log prefix "edge-in-drop "
  }
  chain forward {
    type filter hook forward priority filter; policy drop;
    ct state established,related accept
    ct state invalid drop
    iifname "fleet0" oifname "trunk0.50" ip saddr @iot_ctl tcp dport { 80, 58867 } accept
    iifname "fleet0" oifname "trunk0.50" ip saddr @iot_ctl udp dport 20002 accept
    iifname "fleet0" oifname "trunk0.30" accept
    iifname "tailscale0" oifname { "trunk0.10", "trunk0.30" } accept
    iifname { "fleet0", "trunk0.30", "trunk0.50" } oifname $WAN ip daddr != @private4 accept
    limit rate 5/minute log prefix "edge-fwd-drop "
  }
  chain mark_egress {
    type filter hook postrouting priority mangle; policy accept;
    oifname $WAN ip saddr 192.168.8.218 ip dscp set cs1    # Thoth bulk
  }
  chain srcnat {
    type nat hook postrouting priority srcnat; policy accept;
    oifname $WAN masquerade      # never add random or fully-random
  }
}
```

**Tested:** the logic above loads and reloads cleanly, and 16 of 16 TCP reachability checks matched intent across simulated hosts. Lumen reaches a plug on port 80, another fleet host does not, and IoT cannot reach LiteLLM. Router SSH works only from MGMT, the rescue port and the tailnet. UDP, Tailscale and IPv6 were not tested. IPv6 forwarding stays closed until a rule is added.

**IoT ports.** Tapo's local API uses TCP 80. Some firmware opens it only after a probe on UDP 20002 [12]. Home Assistant reaches Roborock on TCP 58867 [13]. The vacuum also needs outbound TCP 8883 and stops answering locally without its cloud [14], so leave its internet access open. Discovery broadcasts do not cross VLANs, so use fixed addresses.

### 3.3 Tailscale

- **Advertise only what cannot run Tailscale:** `tailscale set --advertise-routes=192.168.10.0/24,192.168.30.0/24`. The wq#3653 runbook advertises 192.168.8.0/24 instead. Fleet nodes are already on the tailnet, and a LAN node that accepts a route to its own subnet can send local traffic through the tunnel.
- **Its accept rules do not override yours.** Tailscale adds its own nftables chains with an accept policy (source-verified). A drop in any base chain is final, so the `tailscale0` forward rule is needed.
- **Avoid its mark bits.** It uses `0xff0000` in packet and connection marks.
- **Source ports survive.** Plain masquerade keeps free ports, which favours direct connections. OPNsense needs a static-port rule.
- **Throughput:** apply `ethtool -K wan0 rx-udp-gro-forwarding on rx-gro-list off` [15].

### 3.4 What segmentation can break

1. **Power recovery.** `power-remediate` cycles nodes through Tapo plugs. Update the `plug-ctl` address map in the same window. Never power the firewall, core switch or IoT AP from a plug reachable only through them.
2. **Wake-on-LAN** does not cross VLANs. Its sender must stay in FLEET.
3. **Core switch login.** Fleet records list factory credentials. Store a new one in the vault, then change it.

## 4. CAKE SQM

### 4.1 Find the bottleneck

CAKE controls delay only where it is the slowest point. Fleet records put a TP-Link BE550 and a 6 GHz wireless hop between the fleet and the Sonic fibre.

| Uplink | Shaper |
|---|---|
| **A. Cable from the BE550 to `wan0` (recommended)** | Fixed rate, 90% of the measured floor |
| B. Flint 3 stays as wireless client, Topton behind it | `cake-autorate` with minimum, base and maximum rates; expect triple NAT |

`cake-autorate` is meant for links whose capacity varies [10]. Confirm the wireless hop is still in use before designing around it.

### 4.2 Configuration

```sh
#!/bin/sh
# edge-sqm UP DOWN   (Mbit/s, measured)
set -eu
ip link show ifb0 >/dev/null 2>&1 || ip link add ifb0 type ifb
ip link set ifb0 up
tc qdisc replace dev wan0 root cake bandwidth "${1}mbit" \
  diffserv4 dual-srchost nat nowash split-gso ethernet
tc qdisc replace dev wan0 handle ffff: ingress
tc filter replace dev wan0 parent ffff: protocol all prio 1 handle 1 \
  matchall action mirred egress redirect dev ifb0
tc qdisc replace dev ifb0 root cake bandwidth "${2}mbit" \
  besteffort dual-dsthost nat wash ingress split-gso ethernet
```

The CAKE options parse on iproute2 6.1. The test kernel had no CAKE module, so the script has not shaped traffic yet.

| Option | Reason |
|---|---|
| `nat` | Sees the inside address; without it every host looks like the router |
| `dual-srchost` up, `dual-dsthost` down | Shares bandwidth per host first, then per flow |
| `diffserv4` up | Bulk (CS1) keeps a 6.25% share when the link is full |
| `besteffort wash` down | Manual's advice for untrusted inbound markings |
| `ingress` | Counts dropped packets, which already used the link |
| `ethernet` | 38 bytes overhead, 84 minimum. Add 4 per VLAN tag with `ether-vlan`; use `overhead 46 mpu 84` for PPPoE |

**Multi-queue.** `cake_mq` spreads one shaper across cores. It needs Linux 7.0 (source-verified) or OpenWrt 25.12. Host fairness then holds only within each queue, so use it only if one core saturates.

### 4.3 Tailscale through CAKE

- **Nodes running their own Tailscale are treated fairly.** Its tunnels count against that host.
- **Flows inside one tunnel share one queue.** An SSH session and an rsync to the same peer look like a single UDP flow. Rate-limit the bulk job.
- **Priority marks do not survive.** Tailscale 1.104.7 sets no DSCP on its outer socket (source search), so tunnels land in Best Effort. Mark bulk hosts by address, as the ruleset does for Thoth.
- **Traffic through the subnet router counts as one host,** another reason not to advertise FLEET.

### 4.4 BE3600 or J6413

| | GL-BE3600 | Topton J6413 |
|---|---|---|
| CPU | 4× Cortex-A53, 1.1 GHz [16] | 4× x86 Atom-class |
| Kernel | 5.4.213 vendor build [17] | 6.12 or later |
| Routing without SQM | About 4.2–4.4 Gbit/s, both directions combined [18] | 2.5 Gbit/s NAT [11] |
| SQM side effect | Disables Network Acceleration [19] | None |
| CAKE capacity | No published test found. Plan 500 Mbit/s (estimate) | Plan 1.5 Gbit/s until benched (estimate) |
| OpenWrt | Unofficial builds only [16] | Official x86 |

The BE3600 estimate leans on its faster sibling: with acceleration off and no shaper, Flint 3 owners report from 600 Mbit/s of upload [20] to 1.5 Gbit/s each way [21]. The J6413 estimate leans on the similar N5105: one owner recalled 2.5 Gbit/s both ways [22], another measured 1.1 Gbit/s in a VM [23].

### 4.5 Verification

**Stage A, bench.** Client → J6413 → a Linux box posing as the internet, with `netem delay 10ms` on that box and `netserver` running.

```sh
flent rrul -l 60 -H 203.0.113.1 -t "cake-${RATE}" -o "rrul-${RATE}.png"
tc -s qdisc show dev wan0; tc -s qdisc show dev ifb0
mpstat -P ALL 1 60; cat /proc/net/softnet_stat
```

Sweep 500 to 2300 Mbit/s in 300 Mbit/s steps, five runs each, with SQM off and on. The highest passing rate is the box's limit.

**Stage B, live.** Sample raw throughput hourly for a day. Then, in a maintenance window, set the shaper to 90% of the fifth percentile and repeat the load test.

| Check | Pass |
|---|---|
| Added delay under load, 95th percentile | ≤ 5 ms over idle median |
| Goodput | ≥ 90% of the shaper rate |
| Busiest core, softirq | < 80% |
| Host fairness: 16 flows against 1 flow | Each host gets 45–55% |
| Drops in `softnet_stat` | None |

High delay with no CAKE backlog means the bottleneck is elsewhere, so lower the rate. One pinned core means the box is the limit, so try `cake_mq`.

**Idle baseline** (measured, 20 pings): 0.23 ms to the gateway, 4.5 ms average and 5.4 ms worst to 1.1.1.1. No load test was run, because Commander shares that uplink.

## 5. Switch buyer's matrix

| Switch | Ports | PoE budget | Noise and idle | Management | Price seen |
|---|---|---|---|---|---|
| **Sodola SL-SWTGW2224AS** (owned, core) | 24×2.5G, 2×SFP+ | None | Not measured | Web, SNMP; VLAN, IGMP snooping, per-port EEE (vendor manual) | Owned |
| **Cisco SG250-26P** (owned) | 1G | PoE+; confirm budget on unit | Not measured | SSH, SNMPv3 | Owned |
| Zyxel GS1900-10HP | 8×1G, 2×SFP | 77 W [24] | Fanless | Web, SNMP; A1 revision has an OpenWrt target | Not checked |
| **Zyxel XMG1915-10EP** | 8×2.5G, 2×SFP+ | 130 W, up to 60 W per port | Fanless; 7.75 W minimum [25] | Web or cloud, SNMP v1–v3, IGMP snooping | €339, one EU listing [26] |
| TP-Link SG2210XMP-M2 | 8×2.5G, 2×SFP+ | 160 W | Fanless; owner measured a 42 °C case [27] | Web or Omada | Not checked |
| TP-Link SG3210XHP-M2 | 8×2.5G, 2×SFP+ | 240 W | Two fans, about 20 W; reports conflict | SSH CLI [28], Omada | $386 on 9 November [29] |
| Ruckus ICX7150-48ZP (used) | 16×2.5G, 32×1G, SFP+ | 740 W per supply [30] | Up to 52 dBA, no fanless mode; 89 W idle [31] | Full CLI, SNMP, L3 | $350 used [32]; $885 refurbished [33] |
| Cisco 3850-12X48U (used) | 12 multigig, 36×1G | UPOE | About 50 dB, 125 W idle [34] | IOS-XE CLI | $750 in 2022 [34] |

**SG3210XHP-M2 noise.** A review of the older TL- version measured 45 dB at idle [35]. A reseller lists the current one at 13.7 dBA with fans off below 210 W [36]. Confirm the revision.

**Used enterprise costs power.** An idle ICX7150-48ZP uses about 780 kWh a year. The XMG1915-10EP's minimum is 68 kWh. The Ruckus only suits a remote rack needing 16 powered multigig ports.

**Routers.** Since March 2026 the FCC blocks approval of new foreign-made consumer models. Existing units are unaffected and may get updates until at least January 2029 [37].

### Decision

1. **Now: buy nothing.** Fit VLANs on the core switch. Link-test both SFP+ cages first; records say unverified.
2. **For 1G PoE loads:** use the SG250-26P.
3. **When a 2.5G PoE load arrives**, such as a Wi-Fi 7 access point: buy the **XMG1915-10EP** and uplink it to the core by SFP+. It is silent, with 60 W ports and SNMPv3. Choose the SG2210XMP-M2 if total budget matters more than watts per port.
4. **If a CLI is mandatory**, take the SG3210XHP-M2. The Zyxel is mainly web-managed.

## 6. Rollout gates

Each gate needs Frank's go-ahead.

| Gate | Pass condition |
|---|---|
| G0 Facts | J6413 inventoried; WAN cabling confirmed; core and Flint configs backed up |
| G1 Bench | 72-hour igc soak and Stage A SQM both pass |
| G2 Vault HA | Failover state understood. Tonight the monitor timer is inactive while auto-promote is armed. `OPNSENSE_REWIRE_PREP.md` names `wadjet-ha-*`, but the live scripts are `vault-ha-*`. Fix it first |
| G3 Edge swap | With uplink A cabled, J6413 takes 192.168.8.1 on the flat LAN. Flint DHCP goes off first, so two gateways never coexist |
| G4 Verify | Commander, Cloudflare tunnel, `tailscale netcheck` and Stage B pass |
| G5 VLANs | MGMT, then LAB, then IOT, one per window. After IOT, `plug-ctl all state` must pass |

**Rollback for G3:** unplug the J6413, then restore the Flint's address, DHCP and cable. Rehearse it first.

## 7. Not verified

- CAKE throughput on either device, until Stage A runs.
- BIOS menu names, NIC stepping and RAM on both Toptons.

## Sources

Code read: Linux master and 6.12.x tags, `opnsense/src` 26.7 tags, `freebsd-src`, OpenWrt v25.12.7, Tailscale v1.104.7, iproute2 `tc-cake(8)`.

1. https://www.opennet.ru/kernel/5.15.187.html
2. https://www.mail-archive.com/intel-wired-lan@osuosl.org/msg12371.html
3. https://github.com/DutchProcrastinator/igc-pcie-link-lost
4. https://github.com/advallespir/intel-i226v-fix-bsd
5. https://github.com/Atom5233/OPN-sense-RTL8125-Writeup
6. https://www.servethehome.com/intel-celeron-j6413-powered-6x-i226-2-5gbe-fanless-firewall-review/4/
7. https://lists.freebsd.org/archives/freebsd-net/2025-December/008035.html
8. https://forum.openwrt.org/t/cake-mq-backport-of-multi-core-capable-cake-implementation-to-25-12-branch/246349
9. https://github.com/pletch/opnsense-cake
10. https://github.com/lynxthecat/cake-autorate
11. https://www.servethehome.com/intel-celeron-j6413-powered-6x-i226-2-5gbe-fanless-firewall-review/3/
12. https://raw.githubusercontent.com/mihai-dinculescu/tapo/HEAD/TROUBLESHOOTING.md
13. https://www.home-assistant.io/integrations/roborock/
14. https://selorahomes.com/docs/how-to/integrations/roborock/roborock-integration-setup/
15. https://tailscale.com/docs/reference/best-practices/performance
16. https://github.com/gregordinary/gl-be3600-firmware ; CPU: https://forums.hardwarezone.com.sg/threads/starting-openwrt-on-gl-inet-routers-for-new-users.6592979/page-8
17. https://routermag.com/routers/gl-inet-slate-7-gl-be3600/
18. https://www.servethehome.com/gl-inet-gl-be3600-slate-7-mini-wifi-7-router-openwrt-review/3/
19. https://bufferspeed.com/blog/best-openwrt-routers
20. https://forum.gl-inet.com/t/flint-3-gl-be9300-discussion-thread/60345?page=16
21. https://forum.gl-inet.com/t/be9300-terrible-performance-w-o-network-acceleration-or-w-features/65378
22. https://forum.openwrt.org/t/2-5gbps-throughput-sqm-what-do-i-need/169280
23. https://forum.openwrt.org/t/intel-i225-v3-issues/136019?page=2
24. https://www.newegg.com/p/pl?N=50007208
25. https://www.broadbandbuyer.com/products/50686-zyxel-xmg1915-10ep-gb0101f/specifications/
26. https://www.luna-time.de/ZYXEL-XMG1915-10EP-Switch_1
27. https://community.tp-link.com/en/business/forum/topic/845932
28. https://homelabpicks.com/networking/best-25g-switch/
29. https://computingforgeeks.com/best-25gbe-10gbe-managed-switch-homelab/
30. https://www.ebay.com/itm/204274205414
31. https://support.alcadis.nl/Support_files/Ruckus/ICX/Hardware%20Documentation/ICX%207150/Ruckus%20ICX%207150%20-%20Technical%20Specifications.pdf
32. https://www.ebay.com/itm/405640299878
33. https://www.townsendassets.com/collections/icx7150
34. https://forums.servethehome.com/index.php?threads/sold-cisco-3850-12x48u-for-sale.38130/
35. https://www.techradar.com/reviews/tp-link-tl-sg3210xhp-m2
36. https://omansevenstar.com/product/tp-link-sg3210xhp-m2-omada-2-5g-poe-switch/
37. https://cybersec24.com/guides/fcc-router-rules-2026/
