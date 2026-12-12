# wq#5416 — ESP32-P4 BSP build chain: U-Boot + musl + BusyBox + LVGL + SDL

Date: 2026-12-12 (Pacific). Lane: research. Related: wq#5358 (board eval, picks
Waveshare ESP32-P4-ETH), wq#5378 (P4 USB host), wq#5417 (OTA architecture).

## Verdict

The stack as titled does not exist for the ESP32-P4 and two of its five parts are
the wrong choice. The working chain, proven on hardware by a public project, is:

| Asked for | Use instead | Why (evidence below) |
|---|---|---|
| U-Boot | ESP-IDF 2nd-stage bootloader + an ESP-IDF "boot shim" app that jumps to Linux | Upstream U-Boot has no Espressif board or DTS (E3) |
| musl | uClibc-ng | Buildroot's musl requires an MMU; the P4 has none (E4) |
| BusyBox | BusyBox (kept) | Builds fine as FLAT on nommu; Tab5 port ships it (E2) |
| LVGL | LVGL 9.x on `/dev/fb0` + evdev (Linux), or `esp_lvgl_port` (bare ESP-IDF) | In-tree `fb` and `evdev` drivers (E6) |
| SDL | SDL3 only on bare ESP-IDF (`georgik/sdl`); not on P4 Linux | FLAT is static-only, Buildroot SDL2 needs shared libs (E5) |

Two build tracks, pick per role:

- **Track L — NOMMU Linux** (Buildroot): bootloader → boot shim → Linux 7.2 →
  uClibc-ng + BusyBox userland, LVGL on fbdev. Reference: `tsuyoshi-otake/m5stack-tab5-linux`.
- **Track R — bare ESP-IDF** (FreeRTOS): `idf.py` with `esp_lvgl_port` and/or SDL3
  component. No Linux, full use of P4 hardware (PPA, 2D-DMA, H.264, FPU).

For the wq#5358 board (ESP32-P4-ETH, Ethernet acquisition, no panel), the GUI
parts (LVGL/SDL) are moot; Track R is the lower-risk default, Track L only if the
role needs a Linux userland (ssh, scripts, standard sockets tooling).

## Evidence

E1. Prior art (fleet-search, 2026-12-12):
- `github.com/tsuyoshi-otake/m5stack-tab5-linux` — native RISC-V NOMMU Linux 7.2.11,
  SMP on both P4 cores, Buildroot userland, hardware-validated per release
  (`linux/tests/v0.8.2-hardware-validation-2026-12-09.md`). Ported from
  `m5stamp-p4-c6-linux`; credits `mrbreaker/why2025-linux` for first P4 bring-up.
- `github.com/ValentinStars/esp32p4-linux` — Linux 6.9 NOMMU but run inside an
  RV32IMA interpreter/JIT ("hypervisor") on the P4 (README partition table:
  `factory` = "Emulator hypervisor"). Not native; useful only as a display/USB demo.
- NuttX has an ESP32-P4 port (chip rev v3.0+ only) — a POSIX-ish RTOS alternative
  to Track L if Linux proves too heavy.

E2. Tab5 build chain, read from the repo (HEAD on 2026-12-12):
- `versions.lock.json`: Linux `v7.2.11` (commit a2de78ee…), Buildroot `2025.02.15`
  (commit c49ae721…), ESP-IDF `v5.5.3` (commit 2c211b23…), ESP-Hosted-NG 1.0.6
  for the C6 Wi-Fi over SDIO, esptool pinned to 4.8.1 (5.3.1 broke P4 readback).
- `linux/buildroot-external/configs/tab5_defconfig`: `BR2_RISCV_32`, custom ISA
  `RVI RVM RVA RVC` (F/D off), `BR2_RISCV_ABI_ILP32`, `# BR2_RISCV_USE_MMU is not set`,
  `BR2_BINFMT_FLAT=y`, `BR2_INIT_BUSYBOX=y`, `BR2_TARGET_ROOTFS_SQUASHFS4_LZ4=y`.
- Cross prefix in `linux/build-m1.sh`: `riscv32-buildroot-linux-uclibc-`; it also
  carries uClibc-ng patches (`m2/uclibc-patches/`, time64 `struct rusage` fix).
- Kernel delta: 83 patches in `linux/kernel-patches/` + 25 in `linux/tab5/`
  (e.g. `0001-riscv-esp32p4-baseline`, `0010-mm-nommu-userspace-pool`,
  dw_mmc fixes, gpio/watchdog drivers). P4 is not upstream in Linux.
- Flash map (README): `0x2000` ESP-IDF bootloader, `0x10000` boot shim (PSRAM, SDIO,
  display, C6 reset, CPU1 release, jump to Linux), `0x90000` kernel `Image`,
  `0x810000` SquashFS rootfs, `0xf10000` DTB, A/B FAT `/boot` slots at `0xf40000`/`0xf80000`.
- Known nommu userland gaps it documents: no `aplay` (alsa-utils), no BlueZ
  (`bluez5_utils` depends on MMU), no V4L2 (kernel memory cost).

E3. U-Boot: `api.github.com/repos/u-boot/u-boot/contents/board` (213 entries) and
`arch/riscv/dts` (41 entries) contain no Espressif/esp entry. The esp32.com thread
"U-Boot, maybe Linux on ESP32P4?" (t=45499) is a wish, not a port. The ROM loads
only ESP-IDF image format, so any second stage is an ESP-IDF app (the boot shim).
A U-Boot port would be new work with no payoff over the shim (no MMC/net boot need
that the shim + A/B FAT slots don't already cover; see wq#5417 for OTA).

E4. musl: Buildroot 2025.02.15 `package/musl/Config.in` — `BR2_PACKAGE_MUSL_ARCH_SUPPORTS`
lists `BR2_riscv` but `depends on BR2_USE_MMU` (comment: "sh2 nommu is supported by
musl, but we don't have support for it in Buildroot"). With `BR2_RISCV_USE_MMU`
off, the only Buildroot libc choice is uClibc-ng. Off-Buildroot musl + elf2flt for
RV32 nommu has no known working P4 example; not worth the risk.

E5. SDL on P4 Linux: Buildroot `arch/Config.in` — `BR2_BINFMT_ELF depends on
BR2_USE_MMU` and is the only format selecting `BR2_BINFMT_SUPPORTS_SHARED`;
`BR2_BINFMT_FLAT` doesn't, and RISC-V has no FDPIC (`BR2_ARCH_HAS_FDPIC_SUPPORT`
not selected in `Config.in.riscv`). So nommu RV32 is static-only, and
`package/sdl2/Config.in` has `depends on !BR2_STATIC_LIBS` → SDL2 unavailable.
SDL 1.2 (`package/sdl`, fbcon driver, no MMU dep) is the only Buildroot SDL that
could build; it is EOL and untested here. On bare ESP-IDF, `georgik/sdl` (SDL 3.3.x
component, ESP Component Registry, lists ESP32-P4) works with a BSP layer
(`georgik/esp-idf-component-SDL_bsp`).

E6. LVGL: latest release `v9.6.0`. In-tree `src/drivers/display/` has `fb` (Linux
fbdev) and `drm`; `src/drivers/` has `evdev`, `sdl`, `nuttx`. On Track L, use
`fb` + `evdev` linked statically into the app (Tab5 shows `/dev/fb0` mmap works and
touch is `/dev/input/event0`). On Track R, use Espressif's `esp_lvgl_port`.

## Build recipe — Track L (Linux), from the Tab5 reference

Host: Set or Maksoor (CLAUDE.md rule 8), not Lumen.

```bash
git clone --recursive https://github.com/tsuyoshi-otake/m5stack-tab5-linux.git /home/lumen/src/m5stack-tab5-linux
cd /home/lumen/src/m5stack-tab5-linux/vendor/esp-idf && ./install.sh esp32p4
export IDF_PATH=/home/lumen/src/m5stack-tab5-linux/vendor/esp-idf
. "$IDF_PATH/export.sh"
cd /home/lumen/src/m5stack-tab5-linux
ES_BOARD=tab5 bash linux/release-build.sh --vendor /home/lumen/src/p4-out --profile m3-lab
```

For a non-Tab5 board (P4-ETH, P4 Module DEV KIT) the work is: a new
`buildroot-external/configs/<board>_defconfig` copied from `stamp_p4_defconfig`,
a board DTS (EMAC/RMII for P4-ETH instead of SDIO C6), and boot-shim board init.
Ethernet on P4 is a Synopsys GMAC — check whether the Tab5/Stamp patch set
already has a `stmmac`/dwmac glue for the P4 before writing one (not verified).

Defconfig core to keep (from `tab5_defconfig`):

```
BR2_riscv=y
BR2_RISCV_32=y
BR2_riscv_custom=y
BR2_RISCV_ISA_RVI=y
BR2_RISCV_ISA_RVM=y
BR2_RISCV_ISA_RVA=y
BR2_RISCV_ISA_RVC=y
BR2_RISCV_ABI_ILP32=y
# BR2_RISCV_USE_MMU is not set
BR2_BINFMT_FLAT=y
BR2_INIT_BUSYBOX=y
BR2_TARGET_ROOTFS_SQUASHFS=y
BR2_TARGET_ROOTFS_SQUASHFS4_LZ4=y
```

LVGL app on Track L: add an external Buildroot package that builds LVGL v9.6 with
`LV_USE_LINUX_FBDEV=1`, `LV_USE_EVDEV=1`, static, and link the app against it; FLAT
conversion is done by the toolchain's elf2flt like any other package.

## Build recipe — Track R (bare ESP-IDF)

```bash
idf.py set-target esp32p4
idf.py add-dependency "espressif/esp_lvgl_port"
idf.py add-dependency "georgik/sdl"
idf.py build
```

## Risks and open items

- P4 silicon revision: NuttX supports rev v3.0+ only; the Tab5 Linux port was
  validated on rev v1.3. Check the actual board's revision (wq#5358 covers this)
  before picking a stack.
- Soft-float ABI on Track L (F/D off in the reference). `BR2_RISCV_ABI_ILP32F` is
  allowed by Buildroot without an MMU, but whether the P4 kernel saves FPU state
  under the reference patches is unverified — keep ilp32 unless FP throughput matters.
- Track L carries ~108 out-of-tree kernel patches against a single maintainer's
  tree; budget for rebase work on every kernel bump.
- Memory: the reference had to add a nommu user-pool allocator patch and documents
  fragmentation limits (1 MiB camera buffer only at probe time).

## Sources (fetched 2026-12-12)

- https://github.com/tsuyoshi-otake/m5stack-tab5-linux (README, versions.lock.json,
  linux/build-c68.sh, linux/build-m1.sh, linux/buildroot-external/configs/tab5_defconfig)
- https://github.com/ValentinStars/esp32p4-linux (README)
- https://gitlab.com/buildroot.org/buildroot/-/tree/2025.02.15 (package/musl/Config.in,
  package/sdl2/Config.in, package/sdl/Config.in, arch/Config.in, arch/Config.in.riscv)
- https://api.github.com/repos/u-boot/u-boot/contents/board, .../arch/riscv/dts
- https://api.github.com/repos/lvgl/lvgl/contents/src/drivers{,/display}, releases/latest
- https://github.com/georgik/esp-idf-component-SDL (README)
- https://nuttx.apache.org/docs/latest/platforms/risc-v/esp32p4/index.html (search snippet)
