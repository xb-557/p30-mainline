#!/usr/bin/env python3
"""Unified mainline kernel builder for Teclast P30 (P5Y6 / UMS9230).

Drives the pure Linux kernel Git repository (`~/kernel/ums9230-mainline-p30`,
branch `p30-7.1`) on the Arch build VM — modeled after `sm8550-mainline-sheng`:
  1. Compiles `arch/arm64/boot/dts/sprd/ums9230-teclast-p30.dtb` via `make dtbs`
  2. Generates `arch/arm64/kernel/p30_board_dtb.h` from that DTB and host-tests
     `p30_handoff` against the stock runtime FDT
  3. Merges `arch/arm64/configs/p30.config` (multi-distro: Debian/Arch/Fedora)
  4. Builds `Image` incrementally with `ccache`
  5. With --qemu, runs the QEMU self-test (`P30_DEB1_SELFTEST_PASS` + `P30_DEB1_REBOOT`)
  6. Outputs both LK `boot.img` (64 MiB for `boot_b`) and a distro-agnostic
     `p30-kernel-<id>.tar.gz` (Image + DTB + config) under `out/kernel/<id>/`
  7. Exports `git format-patch baseline..HEAD` to local `kernel/patches/`
"""
import argparse
import datetime
import gzip
import hashlib
import io
import struct
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOT_TEMPLATE = ROOT / "backup/boot_b-current.bin"
BOOT_TEMPLATE_SHA256 = "b5a0c8244ab46d44ae64a93cc27164e4b0baeb4772991c9f3f8add2abef5c2da"
BOOT_KERNEL_SLOT_SIZE = 47442432


def pack_boot_img(name: str, digest: str, folder: Path) -> Path:
    tmpl = BOOT_TEMPLATE.read_bytes()
    if hashlib.sha256(tmpl).hexdigest() != BOOT_TEMPLATE_SHA256:
        raise RuntimeError(f"stock boot template SHA256 mismatch: {BOOT_TEMPLATE}")
    image = folder / f"Image-{name}"
    b = image.read_bytes()
    if hashlib.sha256(b).hexdigest() != digest or b[56:60] != b"ARM\x64" or b"Linux version 7.1.0-rc1" not in b:
        raise RuntimeError(f"invalid ARM64 kernel image: {image}")
    boot = bytearray(tmpl)
    size = struct.unpack_from("<I", boot, 8)[0]
    if len(b) > size or size != BOOT_KERNEL_SLOT_SIZE:
        raise RuntimeError(f"kernel image size {len(b)} exceeds slot {size}")
    boot[4096:4096 + size] = b.ljust(size, b"\0")
    struct.pack_into("<I", boot, 8, len(b))
    marker = b"ro                         p30test=minimal"
    boot[44:44 + len(marker)] = marker
    out = folder / f"{name}.img"
    out.write_bytes(boot)
    return out

SSH = ["plink", "-batch", "-load", "Arch Linux"]
VM_REPO = "~/kernel/ums9230-mainline-p30"
VM_OUT = "~/kernel/p30-out"

VM_BUILD_SCRIPT = r"""set -euo pipefail
REPO=$HOME/kernel/ums9230-mainline-p30
OUT=$HOME/kernel/p30-out
DEB1=$HOME/kernel/p30-check/deb1
mkdir -p "$OUT"

export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
export KBUILD_BUILD_TIMESTAMP='2026-12-16 00:00:00 +0000'
export KBUILD_BUILD_USER=build KBUILD_BUILD_HOST=kbuild
export KCFLAGS="-ffile-prefix-map=$REPO=/linux -ffile-prefix-map=$OUT=/kbuild"
export KAFLAGS="$KCFLAGS"

# 1. Seed .config from proven #144 baseline if missing, then merge p30.config
if [ ! -f "$OUT/.config" ]; then
    cp "$DEB1/config" "$OUT/.config"
fi
bash "$REPO/scripts/kconfig/merge_config.sh" -m -O "$OUT" "$OUT/.config" "$REPO/arch/arm64/configs/p30.config" >/dev/null

# Ensure initramfs cpio is built for boot + QEMU self-test
if [ ! -s "$DEB1/min.cpio" ]; then
    echo "ERROR: $DEB1/min.cpio missing" >&2
    exit 1
fi
"$REPO/scripts/config" --file "$OUT/.config" \
    --set-str INITRAMFS_SOURCE "$DEB1/min.cpio" \
    -d FB_SIMPLE -e PSTORE -e PSTORE_RAM -e PSTORE_CONSOLE -e INITRAMFS_FORCE \
    -d CFG80211_DEFAULT_PS
make -C "$REPO" O="$OUT" CC='ccache aarch64-linux-gnu-gcc' olddefconfig >/dev/null

# Assert critical multi-distro & P30 symbols are active
for sym in CONFIG_DRM_PANFROST=y CONFIG_DRM_SPRD=y CONFIG_TRUSTY=y CONFIG_SC23XX_SIPC=y \
           CONFIG_SPRD_VSP=y CONFIG_BTRFS_FS=y CONFIG_OVERLAY_FS=y CONFIG_ZRAM=y \
           "# CONFIG_CFG80211_DEFAULT_PS is not set"; do
    grep -qx "$sym" "$OUT/.config" || { echo "CONFIG ASSERT FAILED: $sym" >&2; exit 1; }
done

# 2. Build canonical board DTB with dtc via kbuild
make -C "$REPO" O="$OUT" sprd/ums9230-teclast-p30.dtb
DTB="$OUT/arch/arm64/boot/dts/sprd/ums9230-teclast-p30.dtb"

# 3. Generate arch/arm64/kernel/p30_board_dtb.h from freshly built DTB + host-test p30_handoff
python3 - "$REPO" "$DTB" "$DEB1" <<'PY'
from pathlib import Path
import ctypes, struct, subprocess as sp, sys
import libfdt as f

repo, dtb_path, deb1 = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
blob = dtb_path.read_bytes()
assert len(blob) < 120000, f"DTB too large for p30_work: {len(blob)}"

dt = f.Fdt(blob)
rm = dt.path_offset("/reserved-memory")
parts = []
c = dt.first_subnode(rm, quiet=(f.NOTFOUND,))
while c >= 0:
    addr, size = struct.unpack(">QQ", bytes(dt.getprop(c, "reg")))
    parts.append((addr, addr + size))
    c = dt.next_subnode(c, quiet=(f.NOTFOUND,))

ranges = []
for lo, hi in sorted(parts):
    if ranges and ranges[-1][1] == lo:
        ranges[-1] = (ranges[-1][0], hi)
    else:
        assert not ranges or ranges[-1][1] < lo, ("overlapping reserved-memory", ranges[-1], (lo, hi))
        ranges.append((lo, hi))

hdr_lines = [
    "/* Auto-generated from arch/arm64/boot/dts/sprd/ums9230-teclast-p30.dtb */",
    "static const uint64_t p30_ranges[][2] = {",
]
for lo, hi in ranges:
    hdr_lines.append(f"    {{{lo:#x}ULL, {hi:#x}ULL}},")
hdr_lines.append("};")
hdr_lines.append("static const unsigned char p30_board[] __initconst __aligned(8) = {")
for i in range(0, len(blob), 24):
    hdr_lines.append(",".join(str(b) for b in blob[i:i+24]) + ",")
hdr_lines.append("};")
hdr_text = "\n".join(hdr_lines) + "\n"

out_hdr = repo / "arch/arm64/kernel/p30_board_dtb.h"
if not out_hdr.exists() or out_hdr.read_text() != hdr_text:
    out_hdr.write_text(hdr_text)

# Host unit-test p30_handoff against stock LK runtime FDT
handoff = (deb1 / "p30-handoff.h").read_text()
test_c = Path("/tmp/p30_handoff_test.c")
test_so = Path("/tmp/p30_handoff_test.so")
test_c.write_text(
    "#include <libfdt.h>\n#define __init\n#define __initconst\n#define __aligned(x)\n"
    "#define ARRAY_SIZE(x) (sizeof(x)/sizeof(x[0]))\n"
    + hdr_text + "\n" + handoff
    + "\nint run_test(void *p, int n){"
      "char work[131072] __attribute__((aligned(8)));"
      "return p30_handoff(p, n, p30_board, work, sizeof(work));}\n"
)
lib = repo / "scripts/dtc/libfdt"
sp.run(["gcc", "-Wall", "-Werror", "-fPIC", "-shared", "-I", str(lib),
        str(test_c), *[str(x) for x in lib.glob("*.c")], "-o", str(test_so)], check=True)
fn = ctypes.CDLL(str(test_so)).run_test
fn.argtypes = [ctypes.c_void_p, ctypes.c_int]

raw = (deb1 / "fdt_runtime_root.bin").read_bytes()
buf = ctypes.create_string_buffer(raw)
rc = fn(buf, len(raw))
assert rc == 1, f"p30_handoff failed: rc={rc}"
res = f.Fdt(buf.raw[:-1])
old = f.Fdt(raw)
for p, k in [("/memory@80000000", "reg"), ("/chosen", "bootargs"),
             ("/chosen", "linux,initrd-start"), ("/chosen", "linux,initrd-end"),
             ("/reserved-memory/ramoops@fff80000", "reg")]:
    assert bytes(old.getprop(old.path_offset(p), k)) == bytes(res.getprop(res.path_offset(p), k)), (p, k)
assert bytes(res.getprop(0, "model")) == b"Teclast P30 (P5Y6)\0"
assert "dcdc-gpu" not in [res.get_name(c) for c in iter(lambda s=[res.first_subnode(res.path_offset("/soc/spi@64200000/pmic@0/regulators"))]: s[0] if s[0] >= 0 and not s.__setitem__(0, res.next_subnode(s[0], quiet=(f.NOTFOUND,))) else -1, -1)]
print(f"P30_HANDOFF_HOST_TEST_PASS dtb={len(blob)}B ranges={len(ranges)}")
PY

# 4. Build Image incrementally
make -C "$REPO" O="$OUT" -j8 CC='ccache aarch64-linux-gnu-gcc' Image > "$OUT/build.log" 2>&1 || {
    tail -n 60 "$OUT/build.log" >&2
    exit 1
}

IMG="$OUT/arch/arm64/boot/Image"
sha256sum "$IMG" > "$OUT/image.sha256"
git -C "$REPO" rev-parse --short HEAD > "$OUT/git-rev.txt"
git -C "$REPO" log --oneline baseline..HEAD >> "$OUT/git-rev.txt"

# 5. Optional QEMU self-test
logs=()
if [[ ${P30_QEMU:-0} == 1 ]]; then
logs=(qemu.log)
test -s /tmp/deb1.ext4 || { echo "ERROR: /tmp/deb1.ext4 missing (run build_deb1 or stage ext4)" >&2; exit 1; }
LD_LIBRARY_PATH="$HOME/kernel/p30-check/root/usr/lib" \
    timeout 45 "$HOME/kernel/p30-check/root/usr/bin/qemu-system-aarch64" \
    -M virt,gic-version=3 -cpu cortex-a55 -m 1024 -smp 2 -nodefaults \
    -drive file=/tmp/deb1.ext4,format=raw,readonly=off,if=none,id=deb \
    -device virtio-blk-device,drive=deb \
    -display none -serial stdio -no-reboot \
    -kernel "$IMG" </dev/null > "$OUT/qemu.log" 2>&1 || true

grep -q P30_DEB1_SELFTEST_PASS "$OUT/qemu.log" || { tail -n 50 "$OUT/qemu.log" >&2; exit 1; }
grep -q P30_DEB1_REBOOT "$OUT/qemu.log" || { tail -n 50 "$OUT/qemu.log" >&2; exit 1; }
! grep -q "Kernel panic" "$OUT/qemu.log"
grep -aq "Trusty SGI 13 registered" "$IMG"
echo "QEMU_SELFTEST_OK $(cat "$OUT/image.sha256")"

fi

# 6. Pack transfer bundle
cp "$IMG" "$OUT/Image-deb1"
cp "$DTB" "$OUT/ums9230-teclast-p30.dtb"
cp "$OUT/.config" "$OUT/config"
tar -C "$OUT" -cf "$OUT/p30-transfer.tar" Image-deb1 ums9230-teclast-p30.dtb config "${logs[@]}" image.sha256 git-rev.txt
"""


def sync_local_inputs():
    dts = ROOT / "kernel/dts/ums9230-teclast-p30.dts"
    cfg = ROOT / "kernel/config/p30.config"
    if dts.is_file():
        subprocess.run(
            SSH + [f"cat > {VM_REPO}/arch/arm64/boot/dts/sprd/ums9230-teclast-p30.dts"],
            input=dts.read_bytes().replace(b"\r\n", b"\n"),
            check=True,
        )
    if cfg.is_file():
        subprocess.run(
            SSH + [f"cat > {VM_REPO}/arch/arm64/configs/p30.config"],
            input=cfg.read_bytes().replace(b"\r\n", b"\n"),
            check=True,
        )


def export_patches():
    out_dir = ROOT / "kernel/patches"
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.patch"):
        old.unlink()
    data = subprocess.check_output(
        SSH + [f"cd {VM_REPO} && tmp=$(mktemp -d) && trap 'rm -rf \"$tmp\"' EXIT && "
               "git format-patch -q baseline..HEAD -o \"$tmp\" && "
               "(cd \"$tmp\" && ls -1 *.patch > series && tar -cf - series *.patch)"]
    )
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        for m in tf.getmembers():
            if m.isfile():
                (out_dir / Path(m.name).name).write_bytes(tf.extractfile(m).read())
    base_rev = subprocess.check_output(
        SSH + [f"git -C {VM_REPO} rev-parse baseline && git -C {VM_REPO} rev-parse HEAD"],
        text=True,
    )
    (ROOT / "kernel/base.rev").write_text(base_rev, encoding="utf-8")
    series = (out_dir / "series").read_text(encoding="utf-8").splitlines()
    print(f"Exported {len(series)} git patches to kernel/patches/")


def ensure_qemu_ext4():
    chk = subprocess.run(SSH + ["test -s /tmp/deb1.ext4"], check=False)
    if chk.returncode == 0:
        return
    archive = ROOT / "inputs/debian-trixie-arm64-rootfs.tar.gz"
    if not archive.exists():
        archive = ROOT / "inputs/debian-trixie-slim-arm64.tar.gz"
    with archive.open("rb") as stream:
        subprocess.run(SSH + ["""set -eu
work=$(mktemp -d /tmp/p30-deb1.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/root"
tar xzf - -C "$work/root"
truncate -s 400M "$work/test.ext4"
mkfs.ext4 -q -d "$work/root" "$work/test.ext4"
mv -T "$work/test.ext4" /tmp/deb1.ext4
"""], stdin=stream, check=True)


def pack_outputs(folder: Path):
    folder.mkdir(parents=True, exist_ok=False)
    raw = subprocess.check_output(SSH + [f"cat {VM_OUT}/p30-transfer.tar"])
    with tarfile.open(fileobj=io.BytesIO(raw)) as tf:
        for name in ("Image-deb1", "ums9230-teclast-p30.dtb", "config", "qemu.log", "image.sha256", "git-rev.txt"):
            if name == "qemu.log" and name not in tf.getnames():
                continue
            (folder / name).write_bytes(tf.extractfile(name).read())

    digest = (folder / "image.sha256").read_text().split()[0]
    boot_img = pack_boot_img("deb1", digest, folder)
    boot_sha = hashlib.sha256(boot_img.read_bytes()).hexdigest()

    # Also produce distro-agnostic kernel bundle (Debian / Arch / Fedora)
    kbundle = folder / f"p30-kernel-{folder.name}.tar.gz"
    with kbundle.open("wb") as fobj:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fobj, mtime=1797724800) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
                for src_name, dst_name in [
                    ("Image-deb1", "boot/Image"),
                    ("ums9230-teclast-p30.dtb", "boot/dtbs/sprd/ums9230-teclast-p30.dtb"),
                    ("config", "boot/config-p30"),
                    ("git-rev.txt", "boot/p30-kernel-rev.txt"),
                ]:
                    b = (folder / src_name).read_bytes()
                    ti = tarfile.TarInfo(dst_name)
                    ti.size = len(b)
                    ti.mode = 0o644
                    tf.addfile(ti, io.BytesIO(b))

    print(f"OUT_DIR   : {folder}")
    print(f"BOOT_IMG  : {boot_img} SHA256={boot_sha}")
    print(f"KERNEL_TAR: {kbundle} ({kbundle.stat().st_size} B)")
    return boot_img


def main() -> int:
    ap = argparse.ArgumentParser(description="Build P30 mainline kernel from pure Git repo.")
    ap.add_argument("--no-sync", action="store_true", help="Do not overwrite VM DTS/config from local kernel/")
    ap.add_argument("--no-export", action="store_true", help="Do not export git patches back to local kernel/patches/")
    ap.add_argument("--qemu", action="store_true", help="Run the optional QEMU boot test")
    args = ap.parse_args()

    if args.qemu:
        ensure_qemu_ext4()
    if not args.no_sync:
        sync_local_inputs()

    subprocess.run(SSH + ["bash -s"], input=(f"P30_QEMU={int(args.qemu)}\n" + VM_BUILD_SCRIPT).encode("utf-8"), check=True)
    if not args.no_export:
        export_patches()

    folder = ROOT / "out/kernel" / datetime.datetime.now().strftime("p30-%Y%m%d-%H%M%S")
    pack_outputs(folder)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
