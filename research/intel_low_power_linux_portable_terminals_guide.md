# All-day low-power Linux portable terminals: Galaxy Book Pro and Surface Go 2

Date: 2026-12-28. Scope: Linux and FydeOS only. Device facts for Thor were read live and read-only. No Surface Go 2 was reachable, so everything about those units needs the check in section 2.

## 0. Read this first

| Item | State | Consequence |
|---|---|---|
| "Galaxy Book Pro" | It is **Thor**: Book Pro 360 13 (930QDB), i7-1165G7, AMOLED 1920x1080, Intel AX210, Ubuntu 26.04.1, kernel 7.0.0-48 | Never reboot or suspend it without Frank |
| Thor's July 2026 hard freezes | Fixed by removing `mem_sleep_default=deep`, ASPM `default`, USB autosuspend off | Do not add any of the three back |
| Thor kernel line | `acpi_osi=Windows 2020` is the fan-control ACPI fix (a firmware compatibility string) | Keep it through any GRUB edit or reinstall |
| Charge limit | 100, on purpose | No TLP charge thresholds |
| Lid | logind ignores it, on purpose | Closing the lid does not suspend |
| `/home/lumen/fleet/thor-power/` on Lumen | Stale kit: freeze-era TLP settings and an 85% charge unit | **Do not run `install.sh`** |
| Debian Bookworm | Full support ended July 2026; LTS to June 2028 | New installs: Debian 13 Trixie |
| FydeOS v22.0 | Superseded by the 23.x line | Upgrade after a backup |
| Set | Down at `grub>` since 2026-12-26 (wq#5586) | Test against Lumen for now |

## 1. Power stack: what to run

**Run TLP alone.** It, `auto-cpufreq` and `power-profiles-daemon` all write the same CPU knobs.

| Tool | Verdict |
|---|---|
| TLP | Use it. Covers CPU, PCIe, Wi-Fi, USB, radios, audio. Ubuntu 26.04 and Trixie ship 1.8.0 |
| TLP from trixie-backports (1.10.2) | Optional on the Go 2. Adds three profiles and `tlp-pd` |
| auto-cpufreq | CPU-focused; its authors advise removing TLP. No gain here |
| power-profiles-daemon | Three-way switch, little tuning. Remove or mask when TLP runs |
| powertop | Measure with it. Skip `--auto-tune`: it turns on USB autosuspend, undoing Thor's freeze fix |
| thermald | Keep. Not a competing tuner |

**Kernel.** Mainline is enough on both machines. The linux-surface project's notes show Go 2 touch, pen, Wi-Fi, suspend, hibernate and S0ix working, performance modes not available, and cameras needing libcamera plus kernel 6.14 or newer. Trixie's stock kernel is 6.12, so add linux-surface (or try the 7.x backports kernel) only if you need cameras.

**Sleep.** `s2idle` never reaches zero drain. For zero, power off or hibernate.

## 2. Measure before tuning

Surface Go 2 facts, read-only. Run on each unit:

```bash
cat /sys/class/dmi/id/product_name /sys/class/dmi/id/product_sku
lscpu | grep 'Model name'
grep -qw avx2 /proc/cpuinfo && echo avx2=yes || echo avx2=no
grep PRETTY_NAME /etc/os-release; uname -r
cat /sys/power/mem_sleep /sys/power/state
lsblk -d -o NAME,MODEL,TRAN,SIZE
lspci -nn | grep -iE 'network|vga|non-volatile|sd host'
free -h; swapon --show
```

Average battery draw, both machines. Save as `~/bin/idle-watts.sh`:

```bash
#!/usr/bin/env bash
# usage: idle-watts.sh [seconds]   (unplugged)
set -euo pipefail
PS_ROOT=${PS_ROOT:-/sys/class/power_supply}
STEP=${STEP:-10}
BAT=$(ls -d "$PS_ROOT"/BAT* | head -n1)
n=$(( ${1:-600} / STEP )); sum=0
(( n > 0 )) || { echo "duration too short"; exit 1; }
[ "$(cat "$BAT/status")" = Discharging ] || { echo "unplug first"; exit 1; }
for ((i = 0; i < n; i++)); do
  if [ -r "$BAT/power_now" ]; then uw=$(cat "$BAT/power_now")
  else uw=$(( $(cat "$BAT/current_now") * $(cat "$BAT/voltage_now") / 1000000 )); fi
  uw=${uw#-}; sum=$(( sum + uw )); sleep "$STEP"
done
awk -v s="$sum" -v n="$n" 'BEGIN { printf "avg %.2f W\n", s / n / 1e6 }'
```

Test conditions, identical every run: unplugged, fixed brightness, same Wi-Fi, one tmux session over Tailscale, same tabs, hands off for 10 minutes. Change one thing per run.

For a per-device view: `sudo powertop --html=/tmp/powertop.html --time=60`.

**Runtime = usable Wh / average W.** Thor's battery reads about 55.6 Wh full today (62 Wh design; computed from charge and minimum design voltage). That gives about 11 h at 5 W, 7 h at 8 W, 4.6 h at 12 W. An 8-hour day needs a whole-system average under about 7 W. That is arithmetic, not a measured result.

## 3. Galaxy Book Pro (Thor) profile

### Where it stands

TLP 1.8.0 is active and its battery settings are already sensible: turbo off, `balance_power`, `low-power` platform profile, Wi-Fi power save, runtime PM. PSR2 is on and NVMe APST is at kernel default. I see no case for i915 or iwlwifi module options. The large wins are elsewhere:

1. **The screen never powers down.** DPMS is disabled; only X's 10-minute screensaver blank remains. Fix in section 5.
2. **The `claude-command-center` Electron app** runs about 35 processes; in a 10-second sample its busiest ones used 5 to 19% of a core each. Quit it on battery and measure the difference.
3. **`usb_charging` is 1**, so USB ports can power devices while the laptop sleeps or is off.

A spot reading showed about 13 W CPU package power, but on AC, on the `performance` profile, with everything running. It is not a battery idle figure.

### Small TLP overlay

A new drop-in leaves `01-thor.conf` untouched. Run in a terminal on Thor:

```bash
sudo cp -a /etc/tlp.d /root/tlp.d.bak-$(date +%Y%m%d)
sudo tee /etc/tlp.d/02-portable.conf >/dev/null <<'EOF'
CPU_ENERGY_PERF_POLICY_ON_BAT=power
DEVICES_TO_DISABLE_ON_BAT_NOT_IN_USE="bluetooth"
EOF
sudo tlp start
sudo tlp-stat -p | grep -E 'energy_performance_preference|platform_profile'   # unplug to see battery values
```

Roll back: `sudo rm /etc/tlp.d/02-portable.conf && sudo tlp start`. If the desktop feels sluggish, return the first line to `balance_power`.

Stop USB power during sleep or off (undo with `1`):

```bash
echo 0 | sudo tee /sys/class/firmware-attributes/samsung-galaxybook/attributes/usb_charging/current_value
```

### Kernel parameters

Add none. Do not set `mem_sleep_default=deep`, `pcie_aspm=force`, or TLP `powersupersave`. If PSR ever causes flicker, `i915.enable_psr=0` is the escape hatch, at a power cost.

### Suspend drain

The lid is ignored so you can carry it between rooms. For zero drain, shut down. Hibernate would need swap larger than the current 4 GB file plus a `resume=` setup; leave it unless you ask for it. If you ever choose to suspend, check that it reached deep idle:

```bash
cat /sys/power/suspend_stats/last_hw_sleep    # microseconds, last suspend
```

Zero or a small fraction of the time asleep means something blocked S0ix. Intel's S0ixSelftestTool (`sudo ./s0ix-selftest-tool.sh -s`) names the blocker.

Carry a full-wattage USB-C PD charger. Fleet notes record hard power deaths when a ~30 W source could not keep the battery above zero.

## 4. Surface Go 2 (Debian + Xfce) profile

m3-8100Y and Pentium 4425Y units both have UHD 615. Neither panel is OLED.

Your Debian unit runs Bookworm, which is now LTS-only. The TLP profile below works there as is (every key exists in TLP 1.5.0). Differences: kernel 6.1 has no `last_hw_sleep` counter, and its terminal is configured by file (section 5). Rebuild on Trixie when convenient.

### Install

```bash
sudo apt update
sudo apt install tlp tlp-rdw powertop thermald mosh tmux autossh iio-sensor-proxy \
  intel-media-va-driver vainfo intel-gpu-tools onboard
systemctl is-active power-profiles-daemon    # want: inactive
```

### TLP profile

```bash
sudo tee /etc/tlp.d/01-go2.conf >/dev/null <<'EOF'
CPU_SCALING_GOVERNOR_ON_AC=powersave
CPU_SCALING_GOVERNOR_ON_BAT=powersave
CPU_ENERGY_PERF_POLICY_ON_AC=balance_performance
CPU_ENERGY_PERF_POLICY_ON_BAT=power
CPU_BOOST_ON_AC=1
CPU_BOOST_ON_BAT=0
CPU_HWP_DYN_BOOST_ON_BAT=0
RUNTIME_PM_ON_BAT=auto
PCIE_ASPM_ON_BAT=default
WIFI_PWR_ON_AC=off
WIFI_PWR_ON_BAT=on
SOUND_POWER_SAVE_ON_BAT=1
USB_AUTOSUSPEND=1
DEVICES_TO_DISABLE_ON_BAT_NOT_IN_USE="bluetooth"
EOF
sudo systemctl enable --now tlp && sudo tlp start && sudo tlp-stat -s
```

TLP skips input devices during USB autosuspend, so the Type Cover should be unaffected; verify anyway. Try `PCIE_ASPM_ON_BAT=powersave` later as a single, measured change. Bluetooth LE peripherals, the Surface Pen included, cost battery according to linux-surface.

### Sleep

Default is `s2idle`. Two levers, one at a time:

- **microSD reader.** The linux-surface Go 2 page traces high s2idle drain on one unit to it. If unused, disable it in UEFI.
- **S3 `deep`.** The same page lists it as available and lower-drain (try it only if `/sys/power/mem_sleep` shows `deep`). Test without touching GRUB, with nothing unsaved: `echo deep | sudo tee /sys/power/mem_sleep && sudo systemctl suspend`. It reverts at reboot. An old-kernel resume hang is on record.

### Kernel parameters

None are required. Only if the `deep` test above resumes reliably, make it permanent (Go 2 only, never Thor):

```bash
sudo cp -a /etc/default/grub /etc/default/grub.bak-$(date +%Y%m%d)
sudo sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="/&mem_sleep_default=deep /' /etc/default/grub
grep CMDLINE /etc/default/grub && sudo update-grub
```

### Zero drain: hibernate

At install time create a swap **partition** at least as large as RAM. Secure Boot lockdown blocks hibernation. Check, then test with work saved:

```bash
swapon --show; cat /etc/initramfs-tools/conf.d/resume
cat /sys/kernel/security/lockdown /sys/power/state
sudo systemctl hibernate
```

Only after resume works, make lid-close sleep first and hibernate later:

```bash
sudo mkdir -p /etc/systemd/logind.conf.d /etc/systemd/sleep.conf.d
printf '[Login]\nHandleLidSwitch=suspend-then-hibernate\n' | sudo tee /etc/systemd/logind.conf.d/10-lid.conf
printf '[Sleep]\nHibernateDelaySec=30min\n' | sudo tee /etc/systemd/sleep.conf.d/10-hibernate.conf
xfconf-query -c xfce4-power-manager -p /xfce4-power-manager/logind-handle-lid-switch -n -t bool -s true
```

It applies at your next reboot. Confirm that closing the cover raises a lid event: `journalctl -fu systemd-logind`.

## 5. Xfce, touch, HiDPI, OLED, Thorium

Run inside the Xfce session. Over SSH, first borrow the session environment:

```bash
export $(tr '\0' '\n' </proc/$(pgrep -xo xfce4-power-man)/environ | grep -E '^(DISPLAY|DBUS_SESSION_BUS_ADDRESS|XAUTHORITY)=')
cp -a ~/.config/xfce4 ~/.config/xfce4.bak-$(date +%Y%m%d)
```

### Panel power (both)

Off on battery after 5 minutes, AC behaviour unchanged:

```bash
q() { xfconf-query -c xfce4-power-manager -p /xfce4-power-manager/$1 -n -t $2 -s $3; }
q dpms-enabled bool true
q dpms-on-ac-sleep uint 0
q dpms-on-ac-off uint 0
q dpms-on-battery-sleep uint 4
q dpms-on-battery-off uint 5
xset q | grep -A4 DPMS
```

Panel off right now, lid open or shut: `xset dpms force off`.

### Scaling and touch

| | Thor (13.3", ~166 DPI) | Go 2 (10.5", ~220 DPI) |
|---|---|---|
| Font DPI | 120 | 144 |
| Panel height | default | 48 |
| Cursor size | default | 32 |
| Thorium scale | 1.25 | 1.5 |

```bash
xfconf-query -c xsettings -p /Xft/DPI -n -t int -s 144              # Thor: 120
xfconf-query -c xfce4-panel -p /panels/panel-1/size -s 48           # Go 2
xfconf-query -c xsettings -p /Gtk/CursorThemeSize -n -t int -s 32   # Go 2
```

- On-screen keyboard: `onboard` (already installed on Thor).
- Xfce does not auto-rotate. `monitor-sensor` shows the sensor; the Go 2 for Business (SKU 1927) has no accelerometer. Manual rotate, touch included:

```bash
#!/usr/bin/env bash
# usage: rot.sh normal|left|right|inverted
xrandr --output eDP-1 --rotate "${1:-normal}"
xinput list --name-only | grep -iE 'touch|pen|stylus|wacom|ipts' | grep -vi touchpad |
while read -r dev; do xinput map-to-output "$dev" eDP-1 2>/dev/null; done
```

### OLED true black (Thor only)

On the Go 2's LCD, black saves almost nothing; lower brightness instead.

```bash
for p in $(xfconf-query -c xfce4-desktop -l | grep '/image-style$'); do
  b=${p%/image-style}
  xfconf-query -c xfce4-desktop -p "$p" -s 0
  xfconf-query -c xfce4-desktop -p "$b/color-style" -n -t int -s 0
  xfconf-query -c xfce4-desktop -p "$b/rgba1" -n -t double -t double -t double -t double -s 0 -s 0 -s 0 -s 1
done
xfconf-query -c xsettings -p /Net/ThemeName -n -t string -s Adwaita-dark
xfconf-query -c xfce4-panel -p /panels/panel-1/autohide-behavior -n -t uint -s 2
t() { xfconf-query -c xfce4-terminal -p /$1 -n -t $2 -s "$3"; }
t color-use-theme bool false
t color-background string '#000000'
t color-foreground string '#b8b8b8'
t misc-cursor-blinks bool false      # both machines: fewer redraws
```

Panel autohide and grey rather than white text also reduce burn-in risk.

Bookworm ships xfce4-terminal 1.0.4, which ignores those `xfconf` terminal settings. There, close the terminal and set these under `[Configuration]` in `~/.config/xfce4/terminal/terminalrc`:

```ini
ColorUseTheme=FALSE
ColorBackground=#000000
ColorForeground=#b8b8b8
MiscCursorBlinks=FALSE
```

### Thorium

On Thor, the GPU process has the Intel VA-API driver loaded and no GPU-disable flags. That does not prove video is decoding in hardware. The wrapper reads `~/.config/thorium/thorium-flags.conf`, one flag per line, no comments (use `1.5` for the scale on a Go 2):

```bash
mkdir -p ~/.config/thorium
tee ~/.config/thorium/thorium-flags.conf <<'EOF'
--force-device-scale-factor=1.25
--force-dark-mode
--touch-events=enabled
EOF
```

Verify decode:

```bash
vainfo 2>&1 | grep -E 'Driver version|VAProfile(H264|HEVC|VP9|AV1).*VLD'
sudo intel_gpu_top     # Video engine should be busy during playback
```

In `chrome://media-internals`, a hardware path shows `GpuVideoDecoder`. If it does not and `chrome://gpu` shows decode disabled, add these three lines to the flags file. Chromium's own docs call Linux VA-API unsupported, so treat it as best effort:

```text
--use-gl=angle
--use-angle=gl
--enable-features=AcceleratedVideoDecodeLinuxGL
```

Add `--ignore-gpu-blocklist` only as a last resort. UHD 615 has no AV1 decode, so steer Go 2 video to VP9 or H.264. A stale `~/.config/thorium-flags.conf` on Thor (software rendering) is not read; delete it to avoid confusion.

**Two cautions.** Thorium 154 is behind Chrome stable 159, whose 15 December 2026 update alone carried 236 security fixes; keep sensitive logins in a current browser. And check `avx2` before installing a Thorium build on a Pentium Go 2; if it says `no`, use Debian's `chromium` (flags go in `/etc/chromium.d/`).

## 6. Mobile SSH: tmux over Tailscale

Three layers: Tailscale keeps the address constant, the transport handles the gap, tmux keeps the work.

| | plain ssh | mosh | Eternal Terminal | autossh |
|---|---|---|---|---|
| Wi-Fi to tether switch | May survive if timeouts allow | Built for it | Reconnects | Restarts ssh |
| Laggy cellular typing | Waits for echo | Predictive local echo | Waits for echo | Waits for echo |
| Native scrollback | Yes | No (use tmux) | Yes | Yes |
| Port forwarding | Yes | No | Yes | Yes (its best use) |
| Server cost | sshd | `mosh-server` per session, UDP 60000-61000 | Always-on daemon, TCP 2022 | None |

**Default: mosh + tmux.** Use autossh for tunnels. Choose ET only if you must have native scrollback or forwarding on a roaming link.

Mosh runs inside the Tailscale tunnel, so the outside network sees only Tailscale, including when it falls back to a relay. Lumen's nftables already accepts `tailscale0`, so no firewall change is needed by tailnet address. Keep Tailscale SSH disabled, per fleet policy.

### Setup

Lumen has no mosh yet. This changes Lumen, so precheck first:

```bash
ssh -t lumen@100.117.66.102 'python3 /home/lumen/minerva/lumen_episode.py precheck "install mosh on lumen"'
ssh -t lumen@100.117.66.102 'sudo apt-get install -y mosh'
```

On each portable:

```bash
sudo apt-get install -y mosh tmux autossh
mkdir -p ~/.ssh && tee -a ~/.ssh/config <<'EOF'

Host lumen-ts
  HostName 100.117.66.102
  User lumen
  ServerAliveInterval 30
  ServerAliveCountMax 4
  TCPKeepAlive no
EOF
mosh lumen-ts -- tmux new -A -s main
```

A lower keepalive interval detects dead links faster but wakes the radio more often.

Tunnel or fallback session:

```bash
AUTOSSH_GATETIME=0 autossh -M 0 -t lumen-ts 'tmux new -A -s main'
```

Set, once it is back: address `100.102.79.122`. Its SSH user is not recorded where I could check; confirm it before use.

Optional `~/.tmux.conf` on the server (Lumen has none today):

```bash
ssh lumen@100.117.66.102 'test -e /home/lumen/.tmux.conf || printf "%s\n" "set -g history-limit 50000" "set -g mouse on" "set -g status-interval 30" "set -g status-style bg=black,fg=colour244" > /home/lumen/.tmux.conf'
```

Lumen's sshd drops an unreachable plain-SSH client after about 10 minutes (300 s, twice). tmux survives; reattach.

### If you pick ET

Current upstream is 7.x. It is not in the distro archives; upstream provides a PPA (`ppa:jgmath2000/et`) and a Debian repo. Check that your release is published first. Two defaults to change:

- **Telemetry is on.** Set `ET_NO_TELEMETRY=1` on clients and `telemetry = false` in `/etc/et.cfg`.
- **Reattach credentials are stored in plaintext** under `~/.et/sessions`. On a portable, use `et --no-persist`.

### Drop test

Start a session running `while true; do date; sleep 5; done`. Then switch Wi-Fi to tether; go offline for 30 seconds, 5 minutes and 15 minutes; close and reopen the lid. Record what reconnects unaided. `tailscale ping 100.117.66.102` shows direct or relayed.

## 7. FydeOS or Debian on the Go 2

There is a dedicated FydeOS for You (subscription edition) image for the Go 2: 23.1, dated 2026-10-30. I found no published like-for-like battery comparison. One user report gives about 5 hours of Chromium browsing on a 4425Y Go 2 under Linux.

| Reach for | When |
|---|---|
| **Debian/Xfce** | SSH and tmux work all day; you want mosh, measurable power, hibernate, and every knob |
| **FydeOS** | Tablet-first use, web apps, meetings, on-screen keyboard, camera (partial support) |

FydeOS caveats:

- Release notes say deep sleep is unsupported on Surface except "Surface Go"; whether that covers Go 2 is unclear. If the lid fails to wake it, disable "Sleep when lid is closed".
- On ChromeOS-family systems Tailscale runs as an Android app, so FydeOS needs its Android subsystem. Whether FydeOS's Linux container routes through it is unverified: run `ssh lumen@100.117.66.102 true` from the Linux terminal before relying on it.
- Back up before moving from v22.0 to 23.x.

For your current pair (FydeOS v22.0 and Bookworm): take the Bookworm unit for a terminal day, the FydeOS unit for touch and web.

**Settle it by measurement.** Charge both to 100%, match brightness, run the same session for 60 minutes, compare the percentage used. Default to Debian for terminal duty until FydeOS beats it in that test.

## 8. Order of work

1. Thor: enable DPMS, quit the Electron app on battery, take a 10-minute reading.
2. Thor: add the TLP overlay, measure again.
3. Lumen: install mosh, run the drop test.
4. Go 2: run the facts check, then the TLP profile.
5. Go 2: sleep experiments, then hibernate.

## Sources

- TLP news: https://linrunner.de/tlp/news.html
- Debian Bookworm status: https://www.debian.org/releases/bookworm/
- Debian package indexes (bookworm, trixie, trixie-backports): http://deb.debian.org/debian/dists/
- linux-surface support table: https://github.com/linux-surface/linux-surface/wiki/Supported-Devices-and-Features
- linux-surface Go 2 page: https://github.com/linux-surface/linux-surface/wiki/Surface-Go-2
- Go 2 user report: https://ivonblog.com/en-us/posts/install-linux-on-surface-go-2/
- Samsung Galaxy Book driver: https://docs.kernel.org/admin-guide/laptops/samsung-galaxybook.html
- Intel S0ix self-test: https://github.com/intel/S0ixSelftestTool
- Chromium VA-API: https://chromium.googlesource.com/chromium/src.git/+show/lkgr/docs/gpu/vaapi.md
- Thorium releases: https://github.com/Alex313031/thorium/releases
- Chrome 159 update: https://www.malwarebytes.com/pt-br/blog/bugs/2026/12/chrome-update-fixes-236-security-flaws-22-of-them-critical
- mosh: https://mosh.org/
- Eternal Terminal README: https://github.com/MisterTea/EternalTerminal
- auto-cpufreq: https://github.com/AdnanHodzic/auto-cpufreq
- FydeOS Go 2 download: https://fydeos.io/download/device/surface-go2/
- FydeOS v22 notes: https://fydeos.io/blog/release-note-v22/
- Tailscale on Chromebooks: https://tailscale.com/blog/tailscale-chromebook-taildrop-taildrive
