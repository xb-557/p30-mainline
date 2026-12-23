#!/usr/bin/env python3
"""Guarded boot_b flasher for Teclast P30 (P5Y6 / UMS9230).

Mechanically enforces the flashing safety rules:
- Targets an explicitly selected device serial (--serial or P30_SERIAL)
- Requires LK bootloader fastboot (is-userspace=no)
- Allows ONLY boot_b (refuses vbmeta*, super, boot_a, init_boot_a, bare names)
- Verifies image existence, Android boot magic, size <= 64 MiB, and prints SHA256
- Never queues another fastboot command after `set_active b`
"""
import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

SERIAL = ""
ALLOWED_PARTITIONS = {"boot_b"}
MAX_BOOT_SIZE = 64 * 1024 * 1024


def run_fb(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["fastboot", "-s", SERIAL, *args]
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


def getvar(name: str) -> str:
    res = run_fb("getvar", name, check=False)
    combined = (res.stdout + "\n" + res.stderr).splitlines()
    prefix = f"{name}:"
    for line in combined:
        if line.lower().startswith(prefix.lower()):
            return line.split(":", 1)[1].strip()
    raise RuntimeError(f"failed to read fastboot getvar {name}: {res.stderr.strip()}")


def main() -> int:
    global SERIAL
    ap = argparse.ArgumentParser(description="Safe LK fastboot flasher for P30 boot_b only.")
    ap.add_argument("image", type=Path, help="Path to Android boot image (<= 64 MiB)")
    ap.add_argument("--serial", default=os.environ.get("P30_SERIAL", ""),
                    help="fastboot serial of the target device (or set P30_SERIAL); e.g. from `fastboot devices`")
    ap.add_argument("--partition", default="boot_b", help="Target partition (ONLY boot_b allowed)")
    ap.add_argument("--activate", action="store_true", help="Run `set_active b` as final command")
    ap.add_argument("--dry-run", action="store_true", help="Validate image and LK state without writing")
    args = ap.parse_args()

    SERIAL = args.serial.strip()
    if not SERIAL:
        sys.exit("ERROR: target serial required; pass --serial or set P30_SERIAL (see `fastboot devices`).")

    if args.partition not in ALLOWED_PARTITIONS:
        sys.exit(f"REFUSED: partition '{args.partition}' is forbidden; only {sorted(ALLOWED_PARTITIONS)} allowed.")

    if not args.image.is_file():
        sys.exit(f"ERROR: image not found: {args.image}")

    data = args.image.read_bytes()
    if len(data) == 0 or len(data) > MAX_BOOT_SIZE:
        sys.exit(f"ERROR: unexpected image size {len(data)} bytes (limit {MAX_BOOT_SIZE}).")
    if data[:8] != b"ANDROID!":
        sys.exit(f"ERROR: {args.image} does not start with ANDROID! boot header magic.")

    sha = hashlib.sha256(data).hexdigest()
    print(f"Image: {args.image} ({len(data)} bytes) SHA256={sha}")

    devs = subprocess.run(["fastboot", "devices"], capture_output=True, text=True, check=True)
    if SERIAL not in devs.stdout:
        sys.exit(f"ERROR: P30 ({SERIAL}) not detected in fastboot devices:\n{devs.stdout}")

    userspace = getvar("is-userspace")
    if userspace.lower() != "no":
        sys.exit(f"REFUSED: expected LK fastboot (is-userspace=no), got '{userspace}'.")

    slot = getvar("current-slot")
    print(f"LK fastboot verified: serial={SERIAL} is-userspace={userspace} current-slot={slot}")

    if args.dry_run:
        print("DRY-RUN PASS: no partition modified.")
        return 0

    res = run_fb("flash", args.partition, str(args.image), check=False)
    sys.stdout.write(res.stdout)
    sys.stderr.write(res.stderr)
    if res.returncode != 0:
        sys.exit(f"ERROR: fastboot flash {args.partition} failed (rc={res.returncode})")

    print(f"FLASH_OK partition={args.partition} sha256={sha}")

    if args.activate:
        # `set_active b` immediately reboots and disconnects; never queue another fastboot command.
        res = run_fb("set_active", "b", check=False)
        sys.stdout.write(res.stdout)
        sys.stderr.write(res.stderr)
        if res.returncode != 0:
            sys.exit(f"ERROR: fastboot set_active b failed (rc={res.returncode})")
        print("SET_ACTIVE_B_OK (device rebooting into slot B)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
