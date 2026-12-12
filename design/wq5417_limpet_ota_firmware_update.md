# wq#5417 — OTA firmware update architecture for Limpet: SWUpdate vs RAUC, A/B partitioning, rollback

Limpet is a dedicated RE appliance (i5-14500T, 32 GB DDR5, NVMe) that ships as a
live-first Debian-derived image (`design/wq4060_limpet_deployment_distro_ux.md`). The
deployment UX ticket specified "apt rolling release with an offline delta bundle" as the
update mechanism. This document designs the OTA update architecture that sits underneath
that — the partition layout, update engine, boot-slot management, rollback, and health
confirmation that make field updates atomic and recoverable.

**Design-only.** Nothing here installs software, partitions a disk, or changes a running
system. The companion build ticket should cite this document for the partition table,
bootloader integration, and update-bundle format.

## 0. Constraints and prior art (read first)

1. **Limpet's existing architecture** (`design/wq3806_limpet_architecture.md`) defines
   tool-registry, plugin lifecycle, workspace isolation, and an agent core. The update
   mechanism must preserve plugin state, workspace data, and registry configuration across
   updates — the `/opt/limpet/plugins.d/` directory tree and workspace volumes survive a
   rootfs swap.

2. **Fleet rule #4**: never use `dd` for USB writes (Etcher only). The update path uses
   the update engine's own tooling, never raw block writes.

3. **Fleet rule #13**: test before deploy; confirm no reboot required (or schedule it).
   The update engine must support "install now, activate on next boot" so the operator
   controls reboot timing.

4. **Prior art searched** (fleet-search web, 2026-12-12):
   - "SWUpdate vs RAUC embedded OTA firmware update comparison" — rugix.org comparison
     (2026-02-28), SWUpdate official docs, RAUC readthedocs
   - "RAUC A/B partition scheme rootfs update rollback" — embedded-sbc.com A/B layout
     guide (2026-08-05), RAUC basics docs
   - "SWUpdate handler pipeline architecture Yocto" — SWUpdate docs, meta-swupdate
   - "RAUC vs SWUpdate rollback watchdog bootloader" — pengutronix RAUC maintenance,
     rugix.org Raspberry Pi OTA guide

## 1. SWUpdate vs RAUC — comparison

### 1.1 Architecture

| Dimension | SWUpdate | RAUC |
|---|---|---|
| **Model** | Pipeline framework: a `.swu` archive enters, the parser reads `sw-description`, handlers install each image to its target | Bundle-based updater: a `.raucb` SquashFS bundle contains images + manifest, RAUC installs to the inactive slot |
| **Extensibility** | Handler-based plugin architecture — ship custom handlers (Lua or C) for any install target (raw partition, UBI, file copy, script) | Slot-based: each slot has a type (raw, ext4, ubifs, …); install handlers are built-in per type; hooks (shell scripts) run at install lifecycle points |
| **Update sources** | Local media (USB/SD), HTTP/HTTPS pull, hawkBit server (via Suricatta daemon), custom backends | Local file, HTTP/HTTPS streaming, D-Bus API for custom triggers; hawkBit integration via separate `rauc-hawkbit-updater` |
| **Signing** | RSA/ECDSA signature verification on the `.swu` archive; CMS (PKCS#7) supported | X.509 certificate chain on `.raucb` bundles; CMS (PKCS#7); keyring-based verification |
| **Delta updates** | Supported via `zchunk` and `rdiff` handlers (SWUpdate 2023+) | Supported via "adaptive updates" — casync and custom delta mechanisms |
| **Yocto integration** | `meta-swupdate` layer; `swupdate.bbclass` generates `.swu` from built images | `meta-rauc` layer; `rauc.bbclass` generates `.raucb` from built images |
| **Bootloader support** | U-Boot (native env), GRUB (via grub-editenv), EFI Boot Guard, Barebox | U-Boot, GRUB, Barebox, EFI (via custom boot selection interface) |
| **Language** | C (core), Lua (scripting/handlers) | C (core), GLib/GIO, D-Bus interface |
| **License** | GPL-2.0 | LGPL-2.1 |
| **Maturity** | Active since 2013; Stefano Babic (Denx); wide industrial adoption | Active since 2017; Pengutronix; strong Yocto/PTXdist ecosystem |

Sources: SWUpdate docs (sbabic.github.io/swupdate, fetched 2026-12-12), RAUC docs
(rauc.readthedocs.io/en/latest/basic.html, fetched 2026-12-12), rugix.org comparison
(rugix.org/blog/2026-02-28-ota-update-engines-compared/, fetched 2026-12-12).

### 1.2 Key differences for Limpet

**SWUpdate** is a framework: it provides maximum flexibility via its handler/pipeline
architecture. An update can touch arbitrary targets — not just partitions, but
individual files, U-Boot environment variables, or custom scripts. This flexibility
comes with integration cost: the developer defines what happens at each step.

**RAUC** is opinionated: it owns the slot-management lifecycle end-to-end. The system
configuration (`system.conf`) declares slots and their relationships; RAUC handles
target selection, installation, verification, and bootloader integration as a cohesive
unit. Less flexible per-step, but the A/B slot management, boot-attempt tracking, and
rollback are built-in rather than assembled.

Where SWUpdate says "here's a pipeline, wire it up," RAUC says "declare your slots, I'll
manage them." (rugix.org comparison, 2026-02-28)

### 1.3 Recommendation: RAUC

**RAUC is the better fit for Limpet.** Rationale:

1. **A/B slot management is the core requirement.** Limpet is a dedicated appliance, not
   a family of boards with heterogeneous flash topologies. RAUC's opinionated
   slot-management model matches: declare the two rootfs slots and the boot slots,
   RAUC handles the rest. SWUpdate would require assembling equivalent slot logic from
   handlers and bootloader scripts.

2. **LGPL-2.1 vs GPL-2.0.** RAUC's LGPL license is less restrictive for a product that
   may ship proprietary agent components alongside the update engine.

3. **D-Bus API.** RAUC exposes a D-Bus interface for install, status, slot info, and
   progress. The Limpet agent core (`design/wq3806_limpet_architecture.md` §6) can
   trigger and monitor updates programmatically via D-Bus without shelling out.

4. **Pengutronix maintenance.** RAUC is backed by Pengutronix, a consultancy whose
   business model depends on long-term embedded Linux support. SWUpdate is primarily
   maintained by one developer (Stefano Babic). Both are healthy, but RAUC's bus factor
   is higher.

5. **Built-in boot-attempt accounting.** RAUC tracks boot attempts natively and
   integrates with the bootloader's slot-priority/remaining-attempts counters. SWUpdate
   delegates this entirely to the bootloader scripts.

Trade-off accepted: SWUpdate's handler extensibility exceeds RAUC's. If Limpet later
needs to update non-slot targets (e.g. FPGA bitstreams, microcontroller firmware on a
connected device), those would need RAUC hooks or a separate side-channel. This is
acceptable for v1 — the appliance updates its own OS, not attached targets.

## 2. A/B partition layout

### 2.1 Partition table (GPT, NVMe)

Limpet ships on NVMe with a GPT partition table. The layout provides symmetric A/B
rootfs slots, a shared boot partition (EFI), shared persistent data, and a recovery
fallback.

```
+--------+------------+-----------+----------------------------------------+
| Part # | Label      | Size      | Purpose                                |
+--------+------------+-----------+----------------------------------------+
|   1    | ESP        | 512 MB    | EFI System Partition (FAT32)           |
|        |            |           | GRUB EFI binary, kernels A+B, initrds  |
|   2    | rootfs-a   | 16 GB     | Slot A root filesystem (ext4, ro)      |
|   3    | rootfs-b   | 16 GB     | Slot B root filesystem (ext4, ro)      |
|   4    | data       | remainder | Persistent data (ext4 or btrfs)        |
|        |            |           | /opt/limpet, workspaces, config, logs  |
+--------+------------+-----------+----------------------------------------+
```

Design notes:

- **ESP holds both kernels.** Each slot's kernel and initramfs are installed to
  `/boot/efi/slotA/` and `/boot/efi/slotB/` within the ESP. GRUB selects which to load
  based on RAUC's boot-selection variables. This avoids duplicating the ESP.
  (embedded-sbc.com A/B layout guide, 2026-08-05: "Some products combine boot and root
  filesystem artifacts.")

- **16 GB per rootfs slot.** The base Debian image with the full RE tool set
  (`limpet/iso-builder/gen_tool_packages.py`) currently targets ~8-10 GB. 16 GB per slot
  provides headroom for tool growth without requiring a repartition. Rootfs is mounted
  read-only at runtime; mutable state lives on the data partition.

- **Data partition is NOT A/B.** Persistent data — plugin manifests, workspaces,
  operator configuration, result stores — is shared between slots. This is the standard
  embedded pattern: rootfs is immutable and swapped atomically; data persists.
  (embedded-sbc.com: "The root filesystems can roll back; the shared data partition may
  already have been changed by the new release.")

- **No separate recovery partition in v1.** RAUC's A/B scheme means the inactive slot
  IS the recovery: if the active slot fails health checks, the bootloader falls back to
  the previous slot. A dedicated recovery partition adds complexity for minimal gain on
  an NVMe appliance where both slots are always present. Can be revisited if field
  experience shows both-slot corruption scenarios.

### 2.2 RAUC system.conf

```ini
[system]
compatible=lumen-limpet-1
bootloader=grub
variant-name=default

[keyring]
path=/etc/rauc/keyring.pem

[slot.rootfs.0]
device=/dev/disk/by-partlabel/rootfs-a
type=ext4
bootname=A

[slot.rootfs.1]
device=/dev/disk/by-partlabel/rootfs-b
type=ext4
bootname=B

[slot.boot.0]
device=/dev/disk/by-partlabel/ESP
type=vfat
parent=rootfs.0
mount-point=/boot/efi/slotA

[slot.boot.1]
device=/dev/disk/by-partlabel/ESP
type=vfat
parent=rootfs.1
mount-point=/boot/efi/slotB
```

The `compatible` string ties bundles to the hardware: a bundle built for
`lumen-limpet-1` will not install on a fleet node that declares a different compatible.
RAUC enforces this at install time.

Using `by-partlabel` paths (not `/dev/nvme0n1p2`) makes the config robust against
device enumeration order changes.

## 3. Boot selection and rollback

### 3.1 Boot flow

```
Power on
  → UEFI loads GRUB from ESP
    → GRUB reads RAUC boot-selection variables (grubenv)
      → Variables encode: slot priority, remaining boot attempts, slot status
      → GRUB loads kernel + initramfs from the selected slot's ESP subdirectory
        → Kernel mounts the matching rootfs (A or B) read-only
          → systemd starts
            → rauc-mark-good.service runs health checks
              → On pass: rauc status mark-good (confirms the slot)
              → On fail: system reboots, GRUB decrements attempts, eventually falls back
```

### 3.2 Boot-attempt accounting (RAUC + GRUB)

RAUC's GRUB integration uses three variables per slot in `grubenv`:

- `<bootname>_OK` — `0` (unconfirmed) or `1` (confirmed good)
- `<bootname>_TRY` — remaining boot attempts before fallback (default: 3)
- `ORDER` — priority-ordered list of slot bootnames (e.g. `A B`)

After a fresh update installs to the inactive slot:
1. RAUC sets `<new>_OK=0`, `<new>_TRY=3`, and moves the new slot to the front of `ORDER`.
2. On next boot, GRUB picks the first slot in `ORDER` whose `_TRY > 0` or `_OK == 1`.
3. Each boot with `_OK=0` decrements `_TRY`.
4. If the system boots successfully, `rauc-mark-good.service` calls `rauc status
   mark-good`, setting `_OK=1` — the slot is confirmed.
5. If `_TRY` reaches 0 without `_OK=1`, GRUB falls back to the other slot on the next
   boot.

This is automatic — no operator intervention required for rollback. The operator sees
the slot status via `rauc status` or the D-Bus API.

### 3.3 Health checks for mark-good

The `rauc-mark-good.service` (a oneshot systemd unit, `After=multi-user.target`) runs a
health-check script before confirming the slot. For Limpet, the health checks are:

1. **Meta-server reachable.** The MCP meta-server (`design/wq3806_limpet_architecture.md`
   §2) responds on its D-Bus or Unix socket. This is Limpet's core service — if the
   meta-server cannot start, the update is bad.

2. **Registry loads.** `rauc-mark-good` calls a lightweight registry-validation command
   that parses `/opt/limpet/registry.lock.json` and confirms the schema version is
   compatible with the new rootfs. A schema-version mismatch (new code, old registry
   format) is a rollback trigger.

3. **Kernel modules present.** The USB, serial, and JTAG kernel modules required for
   hardware-RE tool access (`design/wq3924_hardware_driver_catalog.md`) are loadable.
   A missing module means the new rootfs was mis-built.

If any check fails, the script exits non-zero, `rauc status mark-good` is never called,
and the boot-attempt counter continues to decrement toward rollback.

### 3.4 Manual rollback

An operator (or the agent) can force a rollback without waiting for boot-attempt
exhaustion:

```bash
# Switch the primary slot (takes effect on next boot)
rauc status mark-active rootfs.0  # or rootfs.1
systemctl reboot
```

Via D-Bus (agent-driven):
```python
import dbus
bus = dbus.SystemBus()
rauc = bus.get_object("de.pengutronix.rauc", "/")
installer = dbus.Interface(rauc, "de.pengutronix.rauc.Installer")
installer.Mark("active", "rootfs.0")
```

## 4. Update delivery

### 4.1 Bundle format

RAUC bundles (`.raucb`) are SquashFS images containing:
- Root filesystem image (ext4 image or tar archive)
- Kernel + initramfs for the slot
- Manifest (`manifest.raucm`) — compatible string, image-to-slot mapping, version
- CMS (PKCS#7) signature over the manifest

The bundle is signed at build time with a release key. The target device verifies
against the keyring at `/etc/rauc/keyring.pem` before installing. Unsigned or
mis-signed bundles are rejected.

### 4.2 Delivery channels

1. **Local USB.** Operator plugs in a USB drive containing `limpet-update-<version>.raucb`.
   A udev rule or the agent detects the bundle and triggers `rauc install <path>`.
   Primary channel for air-gapped or field deployments.

2. **Network pull (HTTPS).** The Limpet agent (or a cron job) polls a fleet update
   server for new bundles. RAUC supports HTTP/HTTPS streaming — the bundle is fetched
   and installed in a single pass without requiring local staging space equal to the
   bundle size.

3. **Fleet push via Commander.** The fleet orchestrator (`CLAUDE.md` §3: Commander on
   Lumen/Horus) pushes an update command over the existing Commander relay path. The
   Limpet agent receives the command, fetches the bundle URL, and triggers installation
   via RAUC's D-Bus API.

### 4.3 Delta updates

For bandwidth-constrained updates, RAUC supports adaptive updates — the bundle contains
delta information (casync-based) rather than a full image. The target reconstructs the
new image from the delta + existing slot content. This reduces bundle size from ~8 GB
(full rootfs) to typically 100-500 MB for incremental tool or kernel updates.

Delta bundles use the same signing and verification as full bundles — no security
trade-off.

### 4.4 Offline delta bundle (wq#4060 commitment)

The deployment UX ticket specified "offline delta bundle" as the update path alongside
apt rolling release. The architecture reconciles these:

- **apt rolling release** handles individual package updates for tools and agent
  components on the data partition (`/opt/limpet/`). These are non-destructive and do
  not require a rootfs swap.

- **RAUC bundles** handle base-system updates — new kernel, updated system libraries,
  security patches to the read-only rootfs. These are the "offline delta bundles" the
  deployment UX ticket envisions: a `.raucb` file on a USB stick that atomically
  upgrades the system image.

The two mechanisms are complementary, not competing. Tool updates flow through apt;
platform updates flow through RAUC.

## 5. Data migration across updates

The data partition (`/dev/disk/by-partlabel/data`) persists across rootfs swaps. The
update flow must handle schema/format changes in persistent data:

### 5.1 Forward migration

Each RAUC bundle includes a migration manifest
(`/etc/limpet/migrations/<version>.json`) that declares:
- Registry schema version expected
- Any config-file format changes
- Database migrations for the result store (`limpet/result_store.py`)

A post-install hook (`rauc` supports `post-install` hooks in the bundle manifest) runs
the migration against the data partition before the new slot is marked bootable. If the
migration fails, the install is aborted — the old slot remains active, no data is
corrupted.

### 5.2 Backward compatibility on rollback

A rollback to the previous rootfs must tolerate data that was migrated forward. The
migration manifest includes a `backward_compatible_from` field: the minimum data-schema
version the old rootfs can read. If a rollback would land on a rootfs older than
`backward_compatible_from`, the health check fails and the operator is notified that a
manual data restore from backup is required.

In practice, schema changes should be additive (new fields, new tables) rather than
destructive (renamed columns, dropped tables) so that backward compatibility is the
default.

## 6. Security

### 6.1 Bundle signing

RAUC bundles are signed with CMS (PKCS#7). The release signing key lives in the fleet
Vault (`fleet-intel/security/credentials.md`), never on the appliance. The appliance
carries only the verification keyring (public certificates).

Key rotation: a new keyring is delivered via a bundle signed by the old key — the
standard chain-of-trust rotation. RAUC supports multiple certificates in the keyring
for transition periods.

### 6.2 Verified boot chain (future)

v1 uses UEFI Secure Boot (the i5-14500T supports it) to verify GRUB, and RAUC's bundle
signature to verify the rootfs image. A full verified boot chain (UEFI → shim → GRUB →
kernel → dm-verity on rootfs) is a follow-on item — it requires dm-verity integration
in the rootfs build and GRUB configuration, which is orthogonal to the A/B update
architecture designed here.

### 6.3 Rollback protection (anti-rollback)

To prevent an attacker from forcing a rollback to a known-vulnerable version, the
migration manifest includes a `min_version` field. RAUC's `post-install` hook checks
that the currently-installed version is not newer than `min_version` — if it is, the
"update" is actually a downgrade and is rejected.

This is opt-in per release: a critical security fix sets `min_version` to itself,
preventing rollback past that point.

## 7. Integration with Limpet subsystems

| Subsystem | Integration point |
|---|---|
| Agent core (§6) | D-Bus API to trigger `rauc install`, monitor progress, query slot status |
| Plugin registry (§1) | Lives on data partition; survives rootfs swap; migration hook validates schema compat |
| Workspace isolation (§5) | Workspace volumes on data partition; unaffected by rootfs updates |
| Meta-server (§2) | Health check target in `rauc-mark-good.service` |
| Hardware drivers (wq#3924) | Kernel module presence check in health gate |
| ISO builder | Produces both the initial live image AND the `.raucb` update bundles from the same Yocto/Debian build pipeline |

## 8. Implementation roadmap (out of scope, for the build ticket)

1. Partition the NVMe with the §2.1 layout in the iso-builder.
2. Add `meta-rauc` to the Yocto/Debian build, write `system.conf` per §2.2.
3. GRUB configuration: slot-selection script using RAUC's grubenv variables.
4. `rauc-mark-good.service`: health-check script per §3.3.
5. Bundle-build pipeline: produce signed `.raucb` from the iso-builder output.
6. USB udev rule + agent D-Bus integration for update triggering.
7. Migration framework: `post-install` hook + migration manifests per §5.1.
8. Anti-rollback: `min_version` enforcement in the post-install hook.
9. Test: install a bundle, confirm slot switch, confirm rollback on health-check failure.
