#!/usr/bin/env python3
"""Package the libva-sprd-vsp VA-API driver and the non-free VSP vendor runtime.

Two independent packages are produced so the open driver can ship in a normal
distro repository while the vendor blobs stay in a locally-built non-free
bundle (same split as `scripts/pack_device.py --with-firmware`):

  libva-sprd-vsp   MIT driver `sprd_vsp_drv_video.so` + `sprd`/`panfrost`
                   aliases in the libva driver directory.
  p30-vsp-vendor   Non-free `libp30.so` + the four 0xc000-adapted
                   `libomx_*dec_hw_sprd.so` blobs in /usr/lib/p30/vsp.

Formats: universal tar.gz + install.sh, Debian .deb, Arch PKGBUILD, Fedora .spec.

The driver must be built first (see vaapi/README.md):

    aarch64-linux-gnu-gcc -std=gnu11 -O2 -fPIC -fvisibility=hidden \\
        -Wall -Wextra -Werror -D_GNU_SOURCE -Ivaapi/src \\
        -shared -Wl,--no-undefined \\
        vaapi/src/vsp_drv.c vaapi/src/h264_bitstream.c \\
        vaapi/src/hevc_bitstream.c vaapi/src/vsp_backend.c \\
        -lpthread -ldl -o out/tmp/sprd_vsp_drv_video.so

Example:

    python -B scripts/pack_vaapi.py --all
    python -B scripts/pack_vaapi.py --all --with-vendor-libs
"""
import argparse
import hashlib
import json
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pack_device as pd  # noqa: E402

OUT_PKG = ROOT / "out/pkg"
DRIVER_VERSION = "0.1.0"
VENDOR_VERSION = "0.1.0"

# The vendor runtime is non-free and never enters the repository; these are the
# 0xc000-adapted builds produced by src/vsp/*_prepare.py and pinned by the
# verified smoke tests.
VENDOR_BLOBS = [
    ("libp30.so", "out/tmp/vsp-check/converted/libp30.so",
     "420a603c6c3edb3d847dc332597629b5ffc2604b40a86f765690bbe728343c55"),
    ("libomx_avcdec_hw_sprd.so", "out/tmp/vsp-check/smoke/libomx_avcdec_hw_sprd.so",
     "ff64a08ad1f7cf825cc51c98cd8ecfb1a0425708a118f490ca27afecc9935007"),
    ("libomx_hevcdec_hw_sprd.so", "out/tmp/vsp-check/hevc-p30/libomx_hevcdec_hw_sprd.so",
     "eee8a22311a9f6921c7848ee4d3d7fc6b9bd27d1284effdf66c714dbaedeed2b"),
    ("libomx_vpxdec_hw_sprd.so", "out/tmp/vsp-check/vp8-p30/libomx_vpxdec_hw_sprd.so",
     "c4c90af7e715d3010287eb5adf9c8c490d3fcde61a5c757c15d9317c8d8bb424"),
    ("libomx_vp9dec_hw_sprd.so", "out/tmp/vsp-check/vp9-p30-1/libomx_vp9dec_hw_sprd.so",
     "db0b5c402f6d614934fb5b05e8d3b94eb78e4795df3940a41ff00f5c3ff6fe7e"),
]

DRIVER_DIR_CANDIDATES = [
    "usr/lib/aarch64-linux-gnu/dri",
    "usr/lib64/dri",
    "usr/lib/dri",
]


def _driver_dir_guess() -> str:
    """Best-effort libva driver directory for the packaged triplet."""
    return "usr/lib/aarch64-linux-gnu/dri"


def check_arm64_elf(path: Path) -> None:
    data = path.read_bytes()[:20]
    if data[:4] != b"\x7fELF":
        raise SystemExit(f"{path}: not an ELF file")
    if data[4] != 2:
        raise SystemExit(f"{path}: not a 64-bit ELF")
    if struct.unpack_from("<H", data, 18)[0] != 183:  # EM_AARCH64
        raise SystemExit(f"{path}: not an AArch64 ELF (e_machine != 183)")


def driver_items(driver: Path) -> list[tuple[str, bytes, int, bool]]:
    check_arm64_elf(driver)
    blob = driver.read_bytes()
    dri = _driver_dir_guess()
    items = [(f"{dri}/sprd_vsp_drv_video.so", blob, 0o755, False)]
    return items


def symlink_items() -> list[tuple[str, str, str]]:
    dri = _driver_dir_guess()
    return [
        (f"{dri}/sprd_drv_video.so", "sprd_vsp_drv_video.so", "0755"),
        (f"{dri}/panfrost_drv_video.so", "sprd_vsp_drv_video.so", "0755"),
    ]


def vendor_items() -> list[tuple[str, bytes, int, bool]]:
    items = []
    for name, rel, expected in VENDOR_BLOBS:
        src = ROOT / rel
        if not src.is_file():
            raise SystemExit(
                f"missing vendor blob {name}: {src}\n"
                "Run the src/vsp preparation steps first (see src/vsp/decoder-test.md).")
        data = src.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected:
            raise SystemExit(f"{src}: sha256 {digest} != pinned {expected}")
        items.append((f"usr/lib/p30/vsp/{name}", data, 0o755, False))
    return items


def driver_meta() -> dict:
    return {
        "name": "libva-sprd-vsp",
        "version": DRIVER_VERSION,
        "release": "3",
        "summary": "VA-API hardware video decode and H.264 encode driver for UNISOC UMS9230 (VSP IP20)",
        "description": (
            "Open-source VA-API driver for the UNISOC UMS9230 / T606 VSP IP20 "
            "decoder on mainline Linux (/dev/sprd_vsp). Decodes H.264, HEVC, "
            "VP8 and VP9 to linear NV12 DMA-BUFs exported through "
            "VA_SURFACE_ATTRIB_MEM_TYPE_DRM_PRIME_2 for zero-copy Panfrost / "
            "Wayland presentation. Requires the non-free p30-vsp-vendor "
            "runtime in /usr/lib/p30/vsp. H.264 encoding also needs the prepared AVC encoder."),
        "license": "MIT",
        "maintainer": "Codex <codex@localhost>",
        "url": "https://github.com/teclast-p30-mainline",
        "arch": {"deb": "arm64", "arch": "aarch64", "rpm": "aarch64"},
        "enable_units": [],
        "post_setup": "",
    }


def vendor_meta() -> dict:
    return {
        "name": "p30-vsp-vendor",
        "version": VENDOR_VERSION,
        "release": "1",
        "summary": "Teclast P30 VSP IP20 vendor decode runtime (non-free)",
        "description": (
            "Locally extracted UNISOC VSP IP20 decode libraries for the "
            "libva-sprd-vsp VA-API driver: libp30.so (glibc compatibility "
            "bridge) and the H.264 / HEVC / VP8 / VP9 hardware decoders, each "
            "adapted to the 0xc000 VSP aperture this device exposes. "
            "Proprietary; not redistributable."),
        "license": "LicenseRef-Proprietary",
        "maintainer": "Codex <codex@localhost>",
        "url": "https://github.com/teclast-p30-mainline",
        "arch": {"deb": "arm64", "arch": "aarch64", "rpm": "aarch64"},
        "enable_units": [],
        "post_setup": "",
    }


def build_all(meta: dict, items: list, links: list, formats: set[str]) -> list[Path]:
    """Build the requested formats.

    The tar.gz uses the same `{name}-{ver}/root/...` layout as
    `scripts/pack_device.py`, so the generated Arch PKGBUILD and Fedora spec
    consume it unchanged. `install.sh` sits beside `root/` for plain tarball
    installs.
    """
    import io
    import tarfile

    OUT_PKG.mkdir(parents=True, exist_ok=True)
    name, ver, rel = meta["name"], meta["version"], meta.get("release", "1")
    produced: list[Path] = []
    tarball: Path | None = None

    if "tar" in formats:
        tarball = OUT_PKG / f"{name}-{ver}-{rel}.tar.gz"
        top = f"{name}-{ver}"
        with tarfile.open(tarball, mode="w:gz", format=tarfile.GNU_FORMAT) as tf:
            seen: set[str] = set()
            pd._ensure_tar_dirs(tf, seen, "root/placeholder", prefix=f"{top}/")
            for relpath, data, mode, _ in items:
                pd._ensure_tar_dirs(tf, seen, f"root/{relpath}", prefix=f"{top}/")
                pd._add_tar_file(tf, f"{top}/root/{relpath}", data, mode)
            for relpath, target, mode in links:
                pd._ensure_tar_dirs(tf, seen, f"root/{relpath}", prefix=f"{top}/")
                info = tarfile.TarInfo(f"{top}/root/{relpath}")
                info.type = tarfile.SYMTYPE
                info.linkname = target
                info.mode = int(mode, 8)
                info.uid = info.gid = 0
                info.uname = info.gname = "root"
                info.mtime = pd.EPOCH
                tf.addfile(info)

            script = (
                "#!/bin/sh\nset -eu\n"
                "test \"$(id -u)\" = 0 || { echo 'run as root' >&2; exit 1; }\n"
                "here=$(cd \"$(dirname \"$0\")\" && pwd)\n"
                "cp -a \"$here/root/.\" /\n"
                "command -v ldconfig >/dev/null && ldconfig || true\n"
                "echo 'installed; verify with: vainfo --display drm --device /dev/dri/renderD128'\n"
            )
            info = tarfile.TarInfo(f"{top}/install.sh")
            info.size = len(script)
            info.mode = 0o755
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = pd.EPOCH
            tf.addfile(info, io.BytesIO(script.encode()))
        produced.append(tarball)

    if "deb" in formats:
        produced.append(_build_deb_with_links(meta, items, links, OUT_PKG))

    if "arch" in formats:
        if tarball is None:
            raise SystemExit("arch/rpm output needs the tar format; add --format tar")
        produced.append(pd.build_arch(meta, items, tarball, OUT_PKG))

    if "rpm" in formats:
        if tarball is None:
            raise SystemExit("arch/rpm output needs the tar format; add --format tar")
        produced.append(pd.build_rpm(meta, items, tarball, OUT_PKG))

    return produced


def _build_deb_with_links(meta: dict, items: list, links: list, out_dir: Path) -> Path:
    """Same layout as pack_device.build_deb, plus relative symlinks."""
    import gzip
    import io
    import tarfile

    name, ver, rel_num = meta["name"], meta["version"], meta.get("release", "1")
    arch = meta.get("arch", {}).get("deb", "arm64")
    out_path = out_dir / f"{name}_{ver}-{rel_num}_{arch}.deb"

    installed_kb = max(1, (sum(len(d) for _, d, _, _ in items) + 1023) // 1024)
    control_txt = (
        f"Package: {name}\n"
        f"Version: {ver}-{rel_num}\n"
        f"Section: video\n"
        f"Priority: optional\n"
        f"Architecture: {arch}\n"
        f"Installed-Size: {installed_kb}\n"
        f"Maintainer: {meta.get('maintainer', 'Codex <codex@localhost>')}\n"
        f"Description: {meta['summary']}\n"
        f" {meta.get('description', meta['summary'])}\n"
    ).encode("utf-8")
    md5sums = "".join(
        f"{hashlib.md5(d).hexdigest()}  {r}\n" for r, d, _, _ in items
    ).encode("utf-8")

    ctrl_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=ctrl_buf, mtime=pd.EPOCH) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
            pd._add_tar_file(tf, "./control", control_txt, 0o644)
            pd._add_tar_file(tf, "./md5sums", md5sums, 0o644)

    data_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=data_buf, mtime=pd.EPOCH) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
            seen: set[str] = set()
            for relpath, data, mode, _ in items:
                pd._ensure_tar_dirs(tf, seen, relpath, prefix="./")
                pd._add_tar_file(tf, f"./{relpath}", data, mode)
            for relpath, target, mode in links:
                pd._ensure_tar_dirs(tf, seen, relpath, prefix="./")
                info = tarfile.TarInfo(f"./{relpath}")
                info.type = tarfile.SYMTYPE
                info.linkname = target
                info.mode = int(mode, 8)
                info.mtime = pd.EPOCH
                tf.addfile(info)

    out_path.write_bytes(pd.make_ar([
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", ctrl_buf.getvalue()),
        ("data.tar.gz", data_buf.getvalue()),
    ]))
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--driver", type=Path,
                    default=ROOT / "out/tmp/sprd_vsp_drv_video.so",
                    help="prebuilt AArch64 sprd_vsp_drv_video.so")
    ap.add_argument("--format", action="append", choices=["tar", "deb", "arch", "rpm"],
                    help="output format (repeatable); default is all four")
    ap.add_argument("--all", action="store_true", help="build every format")
    ap.add_argument("--with-vendor-libs", action="store_true",
                    help="also package the non-free VSP vendor runtime")
    args = ap.parse_args()

    formats = set(args.format or [])
    if args.all or not formats:
        formats = {"tar", "deb", "arch", "rpm"}

    driver = args.driver if args.driver.is_absolute() else (ROOT / args.driver)
    if not driver.is_file():
        raise SystemExit(
            f"driver not found: {driver}\n"
            "Build it first; see the module docstring or vaapi/README.md.")

    produced = build_all(driver_meta(), driver_items(driver), symlink_items(), formats)

    if args.with_vendor_libs:
        produced += build_all(vendor_meta(), vendor_items(), [], formats)

    manifest = {
        "driver": str(driver),
        "driver_sha256": hashlib.sha256(driver.read_bytes()).hexdigest(),
        "formats": sorted(formats),
        "outputs": [p.name for p in produced],
    }
    (OUT_PKG / "vaapi-packages.json").write_text(json.dumps(manifest, indent=2) + "\n")

    for p in produced:
        print(p.relative_to(ROOT).as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
