# Teclast P30 flashing and rescue guide

Device: **Teclast P30 / P5Y6 (Unisoc UMS9230 / T606)**, dual-slot bootloader with Android on slot A and mainline Linux on slot B.

> **Hard rules**
> - Only ever write **`boot_b`** from Linux/fastboot tooling.
> - Never write `boot_a`, `vbmeta`, `vbmeta_a`/`vbmeta_b`, `dtbo`, `super`, `userdata`, or any bootloader/firmware partition.
> - Keep slot A (Android) untouched as the rescue path.
> - Do not run `set_active b` followed by another fastboot command: the device disconnects/reboots immediately.
> - Make your own offline backup of the stock `boot_b` and partition layout before the first flash (the backup is device-specific; do not publish it).

## 1. Boot modes

| Mode | How to enter | Check |
|---|---|---|
| Android A (slot A) | Boot normally after a failed/five-times-failed boot of slot B, or `fastboot set_active a` | `adb devices` |
| LK fastboot | From Android: `adb -s <SERIAL> reboot bootloader` | `fastboot -s <SERIAL> getvar is-userspace` must return **`no`**; this is the only mode allowed for writing `boot_b` |
| fastbootd (userspace) | `adb -s <SERIAL> reboot fastboot` | `is-userspace: yes`; used only for Android system maintenance, **not** for this Linux kernel |
| BROM download mode | `adb -s <SERIAL> reboot autodloader` (USB `1782:4d00`) | Rescue/backup only; do not write partitions unless you know the exact recovery procedure |

Get `<SERIAL>` from `fastboot devices` / `adb devices`.

> On this board's vendor fastbootd, `getvar` responses can be misaligned for some stock fastboot clients; for `boot_b` always use **LK fastboot** (`is-userspace=no`) and the guarded script.

## 2. Flashing a kernel (recommended path)

1. Build or obtain `boot.img` (Android boot image with `ANDROID!` magic, ≤ 64 MiB for this device's `boot_b` template).
2. Verify the device is in LK fastboot and the serial is explicit:

   ```bash
   fastboot -s <SERIAL> devices
   fastboot -s <SERIAL> getvar is-userspace   # must be: no
   fastboot -s <SERIAL> getvar current-slot
   ```

3. Dry-run with the safety wrapper:

   ```bash
   python scripts/p30_flash.py --serial <SERIAL> --dry-run path/to/boot.img
   ```

   The wrapper checks `ANDROID!` magic, size limit, `--partition boot_b` only, and prints the image SHA256.

4. Flash `boot_b`:

   ```bash
   python scripts/p30_flash.py --serial <SERIAL> path/to/boot.img
   ```

   If you also need to make slot B active, add `--activate` as the final action; the script does not queue any further fastboot command after `set_active b`.

5. Reboot and verify from Linux (once booted) by checking the running kernel version and, if desired, re-reading `boot_b` from the eMMC partition and comparing SHA256.

## 3. First boot and root filesystem

The Linux kernel looks for a GPT partition named `linux` (the reference layout uses `/dev/mmcblk0p76`) and mounts it as root. The built-in initramfs (`linux/initramfs/init`) auto-detects the filesystem magic:

- F2FS (Arch Linux ARM target): safe read `ro,norecovery` check, then `rw,lazytime,compress_algorithm=zstd,compress_chksum,atgc,gc_merge`
- ext4 (Debian/UMS9230 bring-up, QEMU self-test)
- Btrfs

If no valid root filesystem is found, the kernel falls back to its built-in rescue shell/self-test path depending on the config. See `distros/arch-f2fs/README.md` for formatting and installing Arch Linux ARM + Denial.

## 4. Rescue

- A failed boot is normally retried by LK and then falls back to Android slot A. Do not erase slot A.
- If the device is stuck, re-enter LK fastboot from Android slot A (`adb -s <SERIAL> reboot bootloader`) or use the BROM backup/recovery procedure for your own device.
- If a new kernel does not boot, flash back your own saved stock `boot_b` image with the same guarded procedure, or switch to slot A with `fastboot -s <SERIAL> set_active a` from LK fastboot (this immediately disconnects).
- USB ACM serial console scripts (`p30_control.py` / `p30_sendfile.py`) can help capture logs from a partially booted system; they expect `/opt/p30-net/host.key` on the device and a 64-byte pairing key on the host (`P30_PAIRING_KEY`).

## 5. Unlock / Root notes (overview only)

- Bootloader unlock and Magisk root are separate from Linux slot B and wipe/reset device data in the usual way; back up everything first.
- If your device is still locked, follow the standard Teclast/Unisoc unlock flow for your exact model and firmware; do not write other partitions as a shortcut.
- Root (Magisk patched `init_boot` on Android) is only needed for the Android rescue slot if you want to dump partitions or modify Android. Performing Android root is optional for running mainline Linux.
- Never publish partition dumps, device-specific MAC/IMEI/serial data or backup images.
