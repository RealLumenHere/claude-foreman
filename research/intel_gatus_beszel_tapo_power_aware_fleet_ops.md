---
title: "What a token costs on a home inference fleet"
subtitle: "Power-aware monitoring and safe sleep with systemd, SQLite, Gatus, Beszel and ntfy"
status: "lumen-blog draft. Publishable through 'Sources'. Strip the internal appendix first."
date: 2026-12-29
---

# What a token costs on a home inference fleet

This is an ops guide for a small fleet of Linux machines serving local models through Ollama and LiteLLM. No Kubernetes, no Prometheus requirement, no vendor cloud API. The companion code is in `research/power_aware_fleet_ops/`.

## The short version

- Our BC-250 node produced **640 useful output tokens in seven days**. 2,140 of its 2,148 requests returned 16 tokens or fewer, which is health-probe traffic.
- Counting only the chip's own power sensor, that is about 8,000 kWh or more per million useful tokens, roughly $3,000. The same chip generating continuously works out near 2.3 kWh, about $1.
- Idle time and probes dominate the bill. Tuning batch sizes will not fix that. Fewer probes and powering off will.
- Safe power-off is mostly a locking problem. Treat every unknown as "stay awake".
- Monitoring can fail silently for weeks. Ours did.

## 1. Know what your meter measures

| Source | Sees | Misses | Use it for |
|---|---|---|---|
| Wall smart plug | Whole machine | Per-component split | Cost |
| Server BMC (`ipmitool dcmi power reading`) | Server input, if supported | Most consumer boards have no BMC | Cost, after checking against a wall meter |
| Chip sensor (amdgpu PPT, RAPL) | One package | Board, PSU loss, fans, disks | Trends and lower bounds |

The gap is large. One of our old Mac Pros drew **85 W at the wall** while its CPU package sensor read 16 W. Label every number with its scope, and never add a chip reading to a wall reading.

### Tapo P115: check the firmware mode first

The P115 is a cheap local-network energy meter, but "local" now comes in two protocols. On firmware 1.4.0 and later, the older KLAP protocol works only with **Third-Party Compatibility** switched on in the Tapo app; with it off, the plug speaks TPAP [1][2].

- `python-kasa` (0.13.0) does not support TPAP [4]. A pull request was still open when checked [5].
- The `tapo` library (Python and Rust, 0.11.1 or later) does speak TPAP [2].
- A firmware update has been reported to switch the compatibility setting off and break a working setup [3]. There is also a report of KLAP handshake failures on firmware 1.4.8 [6].

For stable polling: reserve the plug's address in DHCP and connect by IP, not broadcast discovery. Keep one session open, run one poller per plug, poll every 15 seconds, back off exponentially after errors, turn off automatic firmware updates, and alert when samples go stale. The collector ships a `kasa` adapter and a `tpap` adapter. Neither has been run against a plug in this round of work.

## 2. Architecture

```text
chip sensor over SSH, or plug ─> powerwatt.service (15 s) ─> SQLite
LiteLLM SpendLogs (Postgres) ──> powerwatt-report.timer (hourly) ─> JSON + Gatus heartbeat
Beszel agents ─> Beszel hub (temperature, load, failed units) ─> ntfy
Gatus (service checks, dead-man endpoints) ─> ntfy
nodesleep.timer (60 s) ─> wq + slock + node checks ─> poweroff; Wake-on-LAN to return
```

| Unit | Type | Job | If it breaks |
|---|---|---|---|
| `powerwatt.service` | `notify`, `WatchdogSec=120` | Sample power | systemd restarts a hung loop; `OnFailure=` alerts |
| `powerwatt-report.timer` | hourly oneshot | Roll up, join tokens, price, push heartbeat | Missing heartbeat alerts in Gatus |
| `nodesleep.timer` | 60 s oneshot | Decide whether to power off | `OnFailure=`; node stays on |
| `unit-alert@.service` | template | Send one ntfy message naming the failed unit | n/a |

The watchdog ping proves only that the sampling loop is alive. A dead plug or unreachable node does not trip it; the stale-sample check in the hourly report does.

### Where Beszel fits

Beszel is for host health, not energy accounting. Releases since 0.19.0 add alerts for failed systemd services and container health, and agents now verify HTTPS certificates, so a self-signed hub needs `CA_CERT_FILE` [7]. The hub's REST API is PocketBase: authenticate against the `users` collection and read `systems`. Its shape can change between minor releases [8], so do not build billing on it. A node that sleeps on purpose will look down to Beszel; disable its status alert or pause its system record.

## 3. The collector

`powerwatt.py sample` writes `(node, timestamp, watts)` rows. `powerwatt.py report` rolls completed hours into a second table and prunes raw rows after 14 days.

Energy is trapezoidal integration, split at hour boundaries. **Gaps longer than 60 seconds are never bridged.** The report prints a `coverage` fraction, and below 90% it prints no cost ratio at all, because partly measured energy makes a node look cheap.

Token counts come from LiteLLM's `LiteLLM_SpendLogs` table, read-only, with `startTime` in UTC:

```sql
SELECT count(*), count(*) FILTER (WHERE completion_tokens <= 16),
       sum(completion_tokens) FILTER (WHERE completion_tokens > 16)
FROM "LiteLLM_SpendLogs"
WHERE starts_with(api_base, 'http://node.lan:11434')
  AND coalesce(status,'success') <> 'failure'
  AND "startTime" > (now() AT TIME ZONE 'UTC') - interval '7 days';
```

Three details matter:

1. **One node, several `api_base` values.** LAN and VPN addresses both appear. List every one, or tokens vanish.
2. **Probes.** Their energy is real, but their tokens are not output. A token threshold is a stopgap that misclassifies real one-word answers. Give probes their own LiteLLM key, list it in `probe_aliases`, then set `probe_max_tokens = -1`.
3. **Bypass traffic.** Requests sent straight to Ollama never reach SpendLogs.

The report prints three ratios per node:

- **Amortized $/1M**: all measured energy, priced hour by hour, divided by useful output tokens. This is what the node actually costs.
- **Marginal $/1M**: only energy above the configured idle wattage. This is what one more job costs.
- **kWh per 1M**: the same as amortized, without a tariff that changes.

Pricing is time-of-use. The example uses PG&E E-TOU-C from June 2026: peak 4 to 9 p.m., $0.52240 summer and $0.39757 winter; off-peak $0.39940 and $0.36757; before the baseline credit. Rates are due to change on January 1, 2027 [12], and the report warns from that date. Use the figures on your own bill.

## 4. Per node

| Node | State | Meter | What we know |
|---|---|---|---|
| BC-250 (`nun1`) | Live | amdgpu `power1_average` (PPT) over SSH | 31 W PPT idle; external reports put wall idle at 60–75 W [13] |
| Mac Pro 6,1 (×3) | Retired October 2026 | Wall meter required | 85 W wall idle measured on one |
| Ryzen 9900X | Not built | Plug, or RAPL as a lower bound | Design estimate near 66 W average [14] |
| Orchestrator (Dell T5810) | Live, never sleeps | Wall meter preferred | About 108 W average, or $350–380 a year [14] |

**BC-250.** This is the one candidate. Seven days of results:

| Measure | Value |
|---|---|
| Requests / probes | 2,148 / 2,140 |
| Useful output tokens | 640 |
| Chip energy at 31 W (lower bound) | 5.2 kWh |
| kWh per 1M useful tokens | about 8,000 or more |
| Busy reference: 160 W PPT at 19.65 tokens/s | 2.3 kWh per 1M |

The 31 W and 160 W figures are earlier measurements, not a week of samples; a 50-second live sample during this work read 31–39 W. The collector will replace the estimate with its own. At the wall figures, leaving one blade off instead of idle would save about 480–610 kWh, or $180–245, a year. Worth automating, not worth buying hardware for.

**Mac Pro 6,1.** No collector entry. At 85 W each would cost about $275–300 a year just to idle. If one comes back, meter it at the wall and verify suspend and wake on that unit before automating either.

**Ryzen 9900X.** Add it when it exists. RAPL's `energy_uj` is a cumulative counter readable only by root, so a command meter has to take two readings a second apart. For Wake-on-LAN, disable ErP in firmware [14].

## 5. Safe power-off and wake

**Power off; do not suspend.** The BC-250 offers only `s2idle`, and it hangs on resume. The path is S5 poweroff plus a magic packet, with a measured cold boot of about 30 seconds [13].

`nodesleep.py` powers a node off only when every check passes:

1. No non-probe LiteLLM request for 30 minutes.
2. Five consecutive passing runs.
3. It can take both `node:<name>` and `<name>` locks.
4. No claimed work-queue ticket names the node.
5. On the node: up 15 minutes or more, 5-minute load at or below 0.5, GPU at or below 5%, no terminal logins, no shutdown inhibitor, no `STAY_AWAKE` or `THERMAL_HOLD` file, no model loaded in Ollama.

It then re-runs the checks **while holding the locks**, writes an `asleep` marker, runs `systemctl poweroff --check-inhibitors=yes`, and waits for ping to stop before releasing. Any error, timeout or unreadable value means the node stays on, and a refused power-off is not retried for about an hour. Without `--arm` it only reports.

The locking contract is one line: **work that uses a node must hold `node:<name>`.** Our work queue (`wq`, with its lock tool `slock`) takes locks on a ticket's declared subsystems when it is claimed, so `--subsystems node:nun1` is enough. Ad hoc work uses `slock acquire node:nun1 --ttl 2h`. A job that may find the node asleep runs `nodesleep.py wake nun1` first.

Tested with the real lock tool on a throwaway queue database: the gate was refused while another holder had the lock and succeeded once it was free. A live dry run on the BC-250 also caught a bug that mocks had missed: there, `who` lists the checker's own SSH session, so the node could never have qualified. It now counts only sessions with a terminal.

Before arming:

- Persist `WakeOnLan=magic` in a systemd `.link` file and set the board to power on after an outage.
- Prove S5 wake with someone able to press the power button. **We have not done this yet**, so `sleep = false`.
- Allow exactly one command in sudoers: `/usr/bin/systemctl poweroff --check-inhibitors=yes`.
- Make probes skip any node with an `asleep` marker. A probe through a wake proxy would boot the node; a direct probe would raise a false alarm.
- Run dry for a week and read the reasons it gives.

One race remains: a request arriving between the last check and shutdown fails unless a wake proxy holds it.

## 6. Alerting hygiene

Our case study is embarrassing and useful. A config edit left a duplicate YAML key, and Gatus crash-looped from then on, for more than three weeks. A separate watchdog published "Gatus is down" with raw `curl` every five minutes, about 7,200 repeats logged in the alert queue. The pinned Gatus 5.10.0 also had no heartbeat support, so every dead-man setting was silently ignored.

Rules that follow from it:

1. **Alert on transitions, not ticks.** `extra/sentinel-watch.sh` keeps a state file; a test of six timer runs sent exactly two messages, down and up.
2. **One path to the phone.** Everything goes through the wrapper that applies silences and burst grouping. No raw `curl` to ntfy.
3. **Reminders are deliberate.** Set `minimum-reminder-interval` in hours. Current Gatus honours it for external endpoints; before the fix, reminders repeated on every heartbeat tick [10].
4. **Update rather than append** where the client supports it: publishing again with the same ntfy sequence ID replaces the message [11]. Not yet tested on our server.
5. **Every pipeline gets a dead man.** No success push means failure. Test by stopping the pusher.
6. **Watch the watcher** from a second host. A monitor cannot report its own host's death.
7. **Validate before restart, verify after.** Run `yamlstrict.py`, restart, then compare the endpoint count with what you expect. Our bad edit also removed seven unrelated checks.
8. **Monitor expected state.** Asleep on purpose is healthy. Awake when it should sleep, or silent when it should be awake, is not.
9. **Catch silent stalls by progress.** Alert on stale samples, on a completion probe that returns no tokens, and on throughput under half of baseline. For heat, start at 90 °C sustained for five minutes on a BC-250, above the 83–87 °C seen under continuous load [13].

A dead-man endpoint in Gatus [9]:

```yaml
external-endpoints:
  - name: powerwatt
    group: power
    token: "${POWERWATT_GATUS_TOKEN}"
    heartbeat:
      interval: 90m
    alerts:
      - type: ntfy
        failure-threshold: 1
        minimum-reminder-interval: 6h
```

`skip-invalid-config-update` helps with bad live reloads [9], but it is not a substitute for validating before a restart.

## 7. Rollout order

1. Repair monitoring first, then upgrade Gatus as its own change with a backup of config and database.
2. Give probes their own key and slow them down for sleepable nodes.
3. Start `powerwatt.service`, then the hourly report. Collect a week.
4. Run `nodesleep` in dry-run for a week.
5. Prove wake by hand. Only then set `sleep = true` and add `--arm`.

## What is verified, and what is not

Verified: 18 unit tests; the sampler against the BC-250's live sensor; the SpendLogs queries on the live database; lock behaviour with the real tool; a live dry run of the gate.

Not verified: either plug adapter; any actual power-off or wake; the systemd units installed and running; Gatus heartbeats on the current release; wall power on the BC-250.

## Sources

1. tapo troubleshooting: https://raw.githubusercontent.com/mihai-dinculescu/tapo/HEAD/TROUBLESHOOTING.md
2. Tapo speaks TPAP: https://mihai.dinculescu.dev/posts/tapo-speaks-tpap/
3. Home Assistant issue 160406: https://github.com/home-assistant/core/issues/160406
4. python-kasa on PyPI: https://pypi.org/project/python-kasa
5. python-kasa TPAP pull request: https://github.com/python-kasa/python-kasa/pull/1592
6. KLAP handshake report: https://github.com/ZeliardM/python-kasa/pull/11
7. Beszel releases: https://github.com/henrygd/beszel/releases
8. Beszel REST API: https://beszel.dev/guide/rest-api
9. Gatus README: https://raw.githubusercontent.com/twin/gatus/master/README.md
10. Gatus reminder fix: https://github.com/TwiN/gatus/pull/1773
11. ntfy publishing: https://docs.ntfy.sh/publish
12. PG&E time-of-use rates: https://www.mybigbill.com/blog/pge-time-of-use-rates
13. Internal BC-250 design study (measurements and cited external figures)
14. Internal Ryzen 9900X design study (RAPL measurement and estimates)

---

## Internal appendix (strip before publishing)

**Gatus is still down** (checked 2026-12-29, 9,417+ restarts; wq#5603). Last database write 2026-12-03 22:21 PT. Orphan `alerts:` at line 205 of `/home/lumen/sentinel/config/config.yaml`. The same edit dropped seshat, anubis, maat, apep, thor and thoth `-sshauth` plus `sshauth-probe`. Minimal restart fix, tested on a copy, does not restore those seven:

```bash
ssh lumen@192.168.8.160 'cd /home/lumen/sentinel/config && V=/home/lumen/foreman/research/power_aware_fleet_ops/yamlstrict.py && cp -a config.yaml config.yaml.bak.$(date +%Y%m%d%H%M) && python3 $V config.yaml 2>&1 | grep -q "line 205" && sed -i "205{/^    alerts: \[{type: ntfy}\]$/d}" config.yaml && python3 $V config.yaml && docker restart sentinel-gatus'
```

For the dropped checks, diff against `config.yaml.bak.20261204_isis` and restore all but the three isis entries.

**Install the collector** (sampler only; the report needs `/etc/powerwatt/gatus.token`, a value Frank must create, and the matching external endpoint):

```bash
ssh -t lumen@192.168.8.160 'cd /home/lumen/foreman/research/power_aware_fleet_ops && sudo install -d /opt/powerwatt /etc/powerwatt && sudo install -m 0644 powerwatt.py nodesleep.py yamlstrict.py /opt/powerwatt/ && sudo install -m 0644 powerwatt.toml /etc/powerwatt/ && sudo install -m 0644 units/* /etc/systemd/system/ && sudo python3 -m venv /opt/powerwatt/venv && sudo systemctl daemon-reload && sudo systemctl enable --now powerwatt.service'
```

**Smart plugs.** The 2026-11-05 standing order removed all TP-Link plugs and says not to propose reintroducing them. This work was asked to cover the P115, so the adapters exist, but the running design needs no plug. Buying or refitting one is Frank's call. The cost: every BC-250 figure stays a chip-only lower bound.

**Probes to move off `nun1`:** `lumen-model-watchdog` (10 min), provider-health (15 min), `litellm-completion-probe` (30 min).
