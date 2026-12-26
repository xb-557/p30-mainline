# Teclast P30 Mainline Linux — board support, device layer and recipes

Board support for running mainline Linux on the **Teclast P30 (P5Y6 / Unisoc UMS9230 / T606)** tablet, with an **Arch Linux ARM + F2FS + Denial** reference recipe. The device layer is distro-agnostic and can also generate Debian/RPM packages.

This repository complements three sibling repositories:

- `p30-linux-full` — complete kernel source tree, directly buildable.
- `p30-linux-build` — kernel patch series, DTS, config and initramfs for the P30.
- `p30-libva-sprd-vsp` — standalone MIT VA-API driver for the VSP IP20 video decoder.

## Repository layout

```text
device/       Distro-agnostic FHS overlay + manifest (p30-device-support)
distros/      arch-f2fs recipe, PKGBUILDs, p30-libcamera, Denial patches
scripts/      Kernel build helper, packagers, guarded flasher, ACM tools
kernel/       Kernel facts (patch series, DTS, config, initramfs, base.rev)
vsp/          VSP IP20 driver references and decoder verification tools
docs/         Public status and flashing guide
```

`kernel/` mirrors the deliverable files of the `p30-linux-build` repository so the packaging/build helpers work in one checkout. `p30-linux-full` holds the complete kernel source; `p30-linux-build` remains the place for the patch series and review.

See the [Arch recipes](distros/arch-f2fs/README.md) for the control center, camera profiles, Android boot selector and browser playback.

## Quick start

### 1. Kernel

Apply the patch series from the sibling `p30-linux-build` repository to the baseline (`ums9230-mainline` Linux 7.1.0-rc1), or build directly from the sibling `p30-linux-full` tree, or build on a Linux machine using `scripts/build_kernel.py` (requires a configured kernel Git checkout, cross toolchain and your own stock `boot_b` template; see the script header).

Outputs: ARM64 `Image`, `ums9230-teclast-p30.dtb`, `p30.config` and an optional `boot.img`.

### 2. Device support package

```bash
# Arch Linux PKGBUILD + source tarball (outputs in out/pkg/)
python scripts/pack_device.py --format arch

# Universal tarball / Debian .deb / Fedora .spec
python scripts/pack_device.py --all
```

The firmware package (`p30-firmware-nonfree`) is opt-in and expects the vendor firmware files to be supplied locally; they are not included in this repository.

### 3. Cameras (`p30-libcamera`)

```bash
cd distros/arch-f2fs/p30-libcamera
makepkg -s
```

Install the resulting package, then install `snapshot` and `libcamera-tools`. See `distros/arch-f2fs/README.md` for the WirePlumber/Snapshot setup.

### 4. VA-API video decode

Build and install `p30-libva-sprd-vsp` (package `libva-sprd-vsp`) from its sibling repository, then provide your own vendor codec libraries in `/usr/lib/p30/vsp` if you want hardware decoding. The non-free vendor runtime is never distributed here.

### 5. Flash a kernel

**Only `boot_b` may be written. Never write `boot_a`, `vbmeta*`, `super` or bootloader/firmware partitions.**

```bash
# Dry run first
python scripts/p30_flash.py --serial <YOUR_FASTBOOT_SERIAL> --dry-run path/to/boot.img

# Write boot_b
python scripts/p30_flash.py --serial <YOUR_FASTBOOT_SERIAL> path/to/boot.img

# Optionally switch the active slot to B as the final command
python scripts/p30_flash.py --serial <YOUR_FASTBOOT_SERIAL> path/to/boot.img --activate
```

`p30_flash.py` refuses non-LK fastboot (`is-userspace` must be `no`), non-`boot_b` targets and invalid images. Get the serial from `fastboot devices`; do not hardcode it. Full instructions and rescue notes: `docs/flashing.md`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `P30_SERIAL` | none (required) | Fastboot serial for `p30_flash.py` (or pass `--serial`) |
| `P30_PAIRING_KEY` | `~/.config/p30/paired-host.key` | 64-byte pairing key for `p30_control.py` / `p30_sendfile.py` |
| `P30_RUNTIME_DIR` | `out/runtime` | Lock file directory for ACM tools |

## Private assets are not in this repository

Do **not** commit or redistribute:

- per-device `/etc/p30/wifimac.txt`, `/etc/p30/btmac.txt`, SSH host keys, `/opt/p30-net/host.key`
- vendor firmware files (`p5y6.fw`, `bt_config_*.bin`, `regulatory.db*`, etc.)
- Android stock partitions/boot images, full rootfs archives (may contain pacman signing keys), partition backups, serial numbers or personal logs
- non-free VSP libraries (`libp30.so`, `libomx_*dec_hw_sprd.so`) or converted copies

## Documentation

- [docs/status.md](docs/status.md) — hardware support status and known limitations
- [docs/flashing.md](docs/flashing.md) — boot chain, safe flashing and rescue
- [distros/arch-f2fs/README.md](distros/arch-f2fs/README.md) — Arch Linux ARM + F2FS + Denial installation recipe
- [scripts/README.md](scripts/README.md) — helper scripts and environment variables
- [vsp/README.md](vsp/README.md) — VSP reverse-engineering/verification tools

## License

- `device/`, `scripts/`, `docs/`: GPL-2.0-only (see `LICENSE`).
- `vsp/`: GPL-2.0-only and MIT as marked in each file.
- `distros/arch-f2fs/denial-*.patch`: follow the upstream Denial project licenses; libcamera patches/yaml retain their upstream licenses.
- `scripts/vendor/serial-lib`: pySerial, BSD-3-Clause (see its `dist-info/METADATA`).
- Kernel patch series (`kernel/patches/`): GPL-2.0 WITH Linux-syscall-note, matching the Linux kernel.
