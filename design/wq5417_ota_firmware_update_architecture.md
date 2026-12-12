# wq#5417 — OTA firmware update architecture: SWUpdate vs RAUC, A/B partitioning, rollback

> Status: design — wq#5417
> Scope: on-device update engine selection, partition strategy, and rollback
> architecture for Limpet appliances. This document informs the eventual
> implementation ticket; it does not install or configure anything.

## 0. Context and constraints

Limpet is an embedded RE appliance (i5-14500T, 32GB DDR5, NVMe storage) running
Xubuntu 26.04 LTS. The current update mechanism (`docs/deployment-spec.md` §10)
is apt-based for packages and USB-sideload for air-gapped boxes, with no
image-level A/B redundancy. This works for package-granularity updates but
leaves the system vulnerable to a failed kernel or initramfs update bricking
a field unit with no recovery path short of a full re-image from USB.

This design adds an image-level update layer beneath the existing package
updates, giving Limpet atomic OS-level rollback without changing the
operator-facing update workflow (manual policy, never silent, USB sideload
primary).

Constraints inherited from the deployment spec and CLAUDE.md standing rules:

1. **Offline-first.** The box may never have a network. USB sideload is the
   primary update path; online OTA is optional and operator-initiated.
2. **Manual policy, never silent.** `update.policy = manual` is the default;
   the agent never applies an update the operator didn't request.
3. **Signed bundles.** Every update artifact is signed against the release key;
   unsigned bundles are rejected. Per `docs/deployment-spec.md` §10.
4. **NVMe storage.** Limpet's reference hardware has 256GB–1TB NVMe. Storage
   is not severely constrained, so A/B partitioning is affordable.
5. **Xubuntu 26.04 / GRUB / UEFI.** The installer is stock Xubuntu; the
   bootloader is GRUB with UEFI. The update engine must work with GRUB, not
   just U-Boot.
6. **No dd.** Standing rule §2.4 — Balena Etcher for USB writes. The update
   engine must not require `dd` for any operator-facing step.

## 1. Update engine comparison: SWUpdate vs RAUC

Both are mature, GPLv2-licensed, Yocto-integrated update engines for embedded
Linux. The comparison below is sourced from primary documentation and the
Rugix 2026-02-28 comparison (https://rugix.org/blog/2026-02-28-ota-update-engines-compared/,
fetched 2026-12-12).

### 1.1 Architecture

**SWUpdate** (https://sbabic.github.io/swupdate/, Stefano Babic et al.)
operates as a streaming handler pipeline. An `.swu` archive contains a
`sw-description` manifest (libconfig or JSON) plus payload images. SWUpdate
parses the manifest and dispatches each image to a handler (raw, rawfile,
shellscript, or custom C/Lua) that streams it to the target partition or file.
Handlers are the extension point: a custom handler can flash NAND, update an
MCU over UART, or run an arbitrary script. SWUpdate exposes IPC + REST
interfaces for programmatic control and integrates with Eclipse hawkBit for
fleet management.

- Language: C (with Lua extension handlers)
- Build system: Yocto meta-layer (`meta-swupdate`), Buildroot support
- Bootloader support: U-Boot (native), GRUB (via EFI Boot Guard or grubenv),
  Barebox
- Partition schemes: A/B symmetric, asymmetric/recovery, multi-slot — all
  configurable via handlers
- Delta updates: supported (via `zchunk` or custom handler)
- Fleet backend: hawkBit (native suricatta daemon), custom via IPC

**RAUC** (https://rauc.readthedocs.io/, Pengutronix)
operates as a slot-based bundle installer with a D-Bus system service. A
`.raucb` bundle contains signed images and a manifest. RAUC's `system.conf`
defines the slot topology (which partitions exist, their types, boot names).
The bootloader integration is a first-class abstraction: RAUC manages the
boot-order state via a backend (U-Boot, GRUB, Barebox, EFI). RAUC enforces
signature verification unconditionally — there is no `--force-unsigned` flag.

- Language: C (GLib/GIO)
- Build system: Yocto meta-layer (`meta-rauc`), Buildroot, Debian packaging
- Bootloader support: U-Boot, GRUB, Barebox, EFI (native backends for each)
- Partition schemes: symmetric A/B, asymmetric/recovery, multi-slot with
  slot classes, split kernel+rootfs slots
- Storage backends: block devices, NAND/NOR, UBI/UBIFS, eMMC hardware boot
  partitions — the widest flash support of any engine
- Delta updates: casync-based (adaptive block-level) or via bundle streaming
- Security: mandatory signing, block-wise dm-verity verification (`verity`
  bundle format), encrypted bundles with per-device asymmetric key wrapping
- Fleet backend: hawkBit (via rauc-hawkbit-updater), custom via D-Bus API

### 1.2 Feature matrix

| Dimension                | SWUpdate              | RAUC                        |
|--------------------------|-----------------------|-----------------------------|
| A/B symmetric            | Yes                   | Yes                         |
| Asymmetric / recovery    | Yes (handler)         | Yes (native slot class)     |
| Multi-slot               | Yes (handler)         | Yes (native)                |
| GRUB backend             | Via EFI Boot Guard    | Native backend              |
| Mandatory signing        | No (opt-in)           | **Yes (enforced)**          |
| Block-wise verification  | No                    | **Yes (dm-verity)**         |
| Encrypted bundles        | Yes (AES+asymmetric)  | Yes (AES+asymmetric)        |
| D-Bus API                | No (IPC/REST)         | **Yes**                     |
| Lua scripting            | **Yes**               | No                          |
| Streaming install        | **Yes (native)**      | Yes (since v1.5)            |
| Delta updates            | Yes (zchunk)          | Yes (casync)                |
| Yocto layer              | meta-swupdate         | meta-rauc                   |
| License                  | GPLv2                 | LGPLv2.1                    |
| Production at scale      | Industrial, automotive| Steam Deck, industrial      |

### 1.3 Recommendation for Limpet: RAUC

RAUC is the stronger fit for three load-bearing reasons:

1. **Native GRUB backend.** Limpet ships with GRUB/UEFI. SWUpdate's GRUB
   support routes through EFI Boot Guard, adding a component. RAUC's GRUB
   backend is first-class and maintains the grubenv state directly.

2. **Mandatory signing, no bypass.** Limpet's threat model (RE appliance
   handling potentially adversarial firmware) demands that unsigned bundles
   are rejected unconditionally. RAUC enforces this at the engine level;
   SWUpdate allows opt-out. Mandatory signing aligns with the deployment
   spec's existing signed-bundle requirement.

3. **D-Bus system service.** Limpet's agent TUI and MCP meta-server can
   query update status and trigger installs programmatically via D-Bus,
   which is the native Linux IPC already on the system. SWUpdate's
   IPC/REST interface works but is a custom protocol.

SWUpdate's Lua handler extensibility is valuable for heterogeneous
update payloads (MCU firmware, FPGA bitstreams), but Limpet's update
scope is the OS image and tool packages — standard block-image handlers
suffice. If a future ticket adds MCU-over-UART update support, SWUpdate's
handler model should be re-evaluated; for now, RAUC's tighter security
posture wins.

## 2. A/B partition layout

### 2.1 Scheme: symmetric A/B with shared data

The reference partition table for a 256GB NVMe (minimum Limpet config):

```
+--------+------------------+------+---------------------------------------+
| Part # | Label            | Size | Purpose                               |
+--------+------------------+------+---------------------------------------+
|   1    | ESP              | 512M | EFI System Partition (FAT32, GRUB)    |
|   2    | rootfs-a         | 24G  | Root filesystem slot A (ext4)         |
|   3    | rootfs-b         | 24G  | Root filesystem slot B (ext4)         |
|   4    | data             | rest | Shared persistent data (ext4/btrfs)   |
+--------+------------------+------+---------------------------------------+
```

**Rationale:**

- **24G per rootfs slot.** Xubuntu 26.04 base + Limpet packages + all RE
  tools from `limpet/tool-catalog.json` fit within 16G. The 24G ceiling
  leaves 50% headroom for growth without requiring a repartition.
- **Single ESP.** GRUB is the same binary on both slots; only `grubenv`
  changes to select the active slot. No need for redundant ESPs.
- **Shared data partition.** Workspaces, settings, the tool/plugin registry,
  LLM models, and exploit-DB signatures live here. An OS-level rollback
  must not destroy workspace data or in-progress RE sessions. The data
  partition is never touched by the update engine.

### 2.2 RAUC system.conf

```ini
[system]
compatible=limpet-amd64
bootloader=grub

[keyring]
path=/etc/rauc/keyring.pem

[slot.rootfs.0]
device=/dev/nvme0n1p2
type=ext4
bootname=A

[slot.rootfs.1]
device=/dev/nvme0n1p3
type=ext4
bootname=B
```

GRUB's `grubenv` variables (`rauc_slot`, `BOOT_ORDER`, `BOOT_<slot>_LEFT`)
are managed by RAUC's GRUB backend. The bootloader tries the primary slot;
on three consecutive boot failures (watchdog or systemd `ConditionNeedsUpdate`),
GRUB falls back to the secondary slot automatically.

### 2.3 Kernel placement

The kernel and initramfs are stored inside each rootfs slot (under `/boot`),
not on the ESP. This keeps each slot fully self-contained: a rollback
restores the exact kernel that was validated with that rootfs. GRUB loads
the kernel from the active rootfs partition via its `grub.cfg` chain.

## 3. Rollback architecture

### 3.1 Update flow (happy path)

```
 Operator triggers update (TUI or CLI)
        │
        ▼
 RAUC D-Bus: InstallBundle("/media/usb/limpet-2.1.0.raucb")
        │
        ▼
 RAUC verifies bundle signature against /etc/rauc/keyring.pem
        │  (reject → abort, no state change)
        ▼
 RAUC writes image to inactive slot (B if running from A)
        │
        ▼
 RAUC marks B as "good" in grubenv, sets BOOT_ORDER=B A
        │
        ▼
 Operator confirms reboot (manual policy — never auto-reboot)
        │
        ▼
 GRUB boots slot B
        │
        ▼
 systemd boot-complete target reached → RAUC marks B "good"
        │
        ▼
 Done. Slot A is now the fallback.
```

### 3.2 Automatic rollback (boot failure)

```
 GRUB boots slot B (new)
        │
        ▼
 Boot fails (kernel panic, systemd timeout, health-check fail)
        │
        ▼
 GRUB decrements BOOT_B_LEFT (initially 3)
        │
        ▼
 BOOT_B_LEFT == 0 → GRUB sets BOOT_ORDER=A B, boots slot A
        │
        ▼
 Slot A boots (known-good) → system is recovered
        │
        ▼
 RAUC marks B as "bad" → operator sees "rollback occurred" in TUI
```

The retry count (3) is configurable in `grub.cfg`. Three attempts allows
for transient failures (filesystem journal replay, one-time hardware init)
while keeping rollback latency under 90 seconds on NVMe.

### 3.3 Manual rollback

The operator can force a rollback at any time via CLI:

```sh
rauc status          # show slot status (active, booted, good/bad)
rauc status mark-active rootfs.0   # force next boot to slot A
systemctl reboot     # (operator-initiated, never automatic)
```

Or via the agent TUI, which wraps these D-Bus calls.

### 3.4 Health check integration

RAUC's post-install hook and the `boot-complete` target integrate with
Limpet's existing `health.py` module (`limpet/health.py`). The sequence:

1. RAUC installs the bundle → marks slot as "pending".
2. On next boot, `limpet-health.service` runs the system health checks
   (MCP meta-server reachable, HAL daemon running, tool registry loadable).
3. If all checks pass, the service calls `rauc status mark-good booted` →
   the slot is confirmed.
4. If checks fail within the watchdog window, the system does not reach
   `boot-complete.target` → GRUB's retry counter handles rollback.

This reuses the health check infrastructure already in `limpet/health.py`
without duplicating probe logic.

### 3.5 Relationship to atomic_apply.py

`limpet/atomic_apply.py` (wq#4828) handles config-file-level transactions
(compose restart, litellm_config swap). It is complementary, not replaced:

- **RAUC A/B** = OS-image-level atomicity (kernel, packages, rootfs).
- **atomic_apply** = config-file-level atomicity (settings, service configs
  on the shared data partition).

A full system update uses RAUC for the OS image and `atomic_apply` for any
config migrations on the data partition. The two layers do not overlap.

## 4. Bundle format and signing

RAUC bundles (`.raucb`) contain:

- A signed manifest listing images and their target slots.
- One or more filesystem images (ext4, squashfs, or raw).
- An outer CMS signature (X.509, OpenSSL-compatible).

For Limpet:

- **Bundle type:** `verity` format — includes dm-verity hash tree for
  block-wise verification during install. This catches bitrot or
  truncation that whole-file checksums miss.
- **Signing key:** the same release key used for ISO signing
  (`docs/deployment-spec.md` §1). One key pair, one trust root.
- **Per-device encryption:** not needed initially (Limpet firmware images
  are not trade-secret IP), but RAUC supports adding it later via the
  `crypt` bundle format with per-device asymmetric key wrapping.

## 5. USB sideload integration

The existing `limpet-update --from-usb` workflow (`docs/deployment-spec.md`
§10) adapts to RAUC bundles:

1. Companion online box: `limpet-update --export <usb>` stages a `.raucb`
   bundle alongside the existing package/tool updates.
2. Air-gapped box: `limpet-update --from-usb <mountpoint>` detects the
   `.raucb` bundle and calls `rauc install <bundle>` via D-Bus.
3. The operator sees progress in the TUI, confirms reboot when ready.

No change to the operator-facing workflow. The `.raucb` is just another
signed artifact on the USB alongside the existing package bundle.

## 6. Online OTA integration (future)

When the optional online update path is built (`network.update_repo_url`),
RAUC integrates with hawkBit via `rauc-hawkbit-updater` or a custom
polling agent. The manual policy gate remains: the agent notifies ("update
available"), the operator confirms, RAUC installs. No silent updates.

Delta updates via casync reduce bandwidth for online OTA: only changed
blocks are transferred. For USB sideload, full images are acceptable
given NVMe write speeds (~2GB/s).

## 7. Migration path from current layout

Existing Limpet installs use a single-rootfs partition. Migration to A/B
requires a one-time repartition, which is a re-image (the same USB install
flow the operator already knows). The migration sequence:

1. `limpet-workspace export` all workspaces to USB.
2. Re-image with a new ISO that uses the A/B partition table.
3. `limpet-workspace import` to restore workspaces.
4. Settings restore from config backup (`docs/deployment-spec.md` §11).

This is consistent with the appliance model: a Limpet is re-imaged, not
upgraded in-place for major partition changes. Data survives via
export/import.

## 8. Open questions for implementation ticket

1. **Squashfs vs ext4 for rootfs slots.** Squashfs is read-only and smaller
   (better for dm-verity), but requires an overlay for `/var` and `/tmp`.
   Ext4 is simpler but larger. The implementation ticket should benchmark
   both on the i5-14500T reference hardware.
2. **GRUB grubenv atomicity.** GRUB's `grubenv` write is not atomic on all
   filesystems. The implementation ticket should verify that NVMe + FAT32
   ESP handles this correctly, or use RAUC's `grub.conf`-based approach.
3. **Installer changes.** The stock Xubuntu installer needs a custom
   partitioning preset for the A/B layout. This may require a preseed file
   or a post-install repartition script.
4. **Bundle size budget.** A 24G rootfs slot as a compressed ext4 image is
   ~6-8G. USB 3.0 transfer at ~100MB/s = ~80 seconds. Acceptable, but
   delta updates would cut this for minor releases.

## Sources

- Rugix OTA engines comparison, 2026-02-28:
  https://rugix.org/blog/2026-02-28-ota-update-engines-compared/ (fetched 2026-12-12)
- RAUC documentation, scenarios:
  https://rauc.readthedocs.io/en/v1.9/scenarios.html (fetched 2026-12-12)
- SWUpdate documentation:
  https://sbabic.github.io/swupdate/ (fetched 2026-12-12)
- TheEmbeddedKit firmware update strategy:
  https://theembeddedkit.io/blog/firmware-update-strategy-mpu-devices/ (fetched 2026-12-12)
- Limpet deployment spec: `docs/deployment-spec.md` §10
- Limpet architecture: `design/wq3806_limpet_architecture.md`
- Limpet atomic_apply: `limpet/atomic_apply.py` (wq#4828)
