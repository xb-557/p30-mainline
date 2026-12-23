#!/usr/bin/env python3
"""Multi-distro device & firmware packager for Teclast P30 (P5Y6 / UMS9230).

Reads the single distro-agnostic FHS source tree in `device/` and generates:
  - Universal tarball + POSIX install.sh (works on Debian, Arch, Fedora, Alpine/chroot)
  - Debian binary package (.deb) — pure Python, zero external tools needed
  - Arch Linux PKGBUILD + .install + source tarball (ready for `makepkg -si`)
  - Fedora RPM .spec + source tarball (ready for `rpmbuild -ba`)

Optionally packages locally extracted vendor firmware (`--with-firmware`) strictly
separated from the open device package and verified against SHA256 hashes.
"""
import argparse
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEVICE_DIR = ROOT / "device"
OUT_PKG = ROOT / "out/pkg"
EPOCH = 1797724800  # deterministic timestamp for reproducible packages


def collect_device_files(manifest: dict) -> list[tuple[str, bytes, int, bool]]:
    base = DEVICE_DIR / "root"
    exec_prefixes = tuple(manifest.get("executable_prefixes", []))
    conf_prefixes = tuple(manifest.get("conffile_prefixes", []))
    items = []
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(base).as_posix()
        data = p.read_bytes().replace(b"\r\n", b"\n")
        mode = 0o755 if rel.startswith(exec_prefixes) else 0o644
        is_conf = rel.startswith(conf_prefixes)
        items.append((rel, data, mode, is_conf))
    return items


def collect_firmware_files(fw_manifest: dict) -> list[tuple[str, bytes, int, bool]]:
    items = []
    for blob in fw_manifest["blobs"]:
        src = ROOT / blob["source"]
        if not src.is_file():
            raise FileNotFoundError(f"missing firmware blob: {src}")
        data = src.read_bytes()
        if len(data) != blob["size"]:
            raise ValueError(f"{src}: size {len(data)} != expected {blob['size']}")
        sha = hashlib.sha256(data).hexdigest()
        if sha != blob["sha256"]:
            raise ValueError(f"{src}: sha256 {sha} != expected {blob['sha256']}")
        items.append((blob["dest"], data, 0o644, False))
    return items


def _add_tar_file(tf: tarfile.TarFile, arcname: str, data: bytes, mode: int):
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    info.mtime = EPOCH
    tf.addfile(info, io.BytesIO(data))


def _ensure_tar_dirs(tf: tarfile.TarFile, seen: set[str], rel_path: str, prefix: str = ""):
    parts = Path(rel_path).parts[:-1]
    cur = ""
    for part in parts:
        cur = f"{cur}/{part}" if cur else part
        key = f"{prefix}{cur}/"
        if key not in seen:
            seen.add(key)
            info = tarfile.TarInfo(key)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = EPOCH
            tf.addfile(info)


def build_data_tar_gz(items: list[tuple[str, bytes, int, bool]], prefix: str = "./") -> bytes:
    buf = io.BytesIO()
    seen: set[str] = set()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=EPOCH) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
            for rel, data, mode, _ in items:
                _ensure_tar_dirs(tf, seen, rel, prefix)
                _add_tar_file(tf, f"{prefix}{rel}", data, mode)
    return buf.getvalue()


def make_ar(members: list[tuple[str, bytes]]) -> bytes:
    out = bytearray(b"!<arch>\n")
    for name, data in members:
        header = (
            f"{name:<16}"
            f"{EPOCH:<12}"
            f"{'0':<6}"
            f"{'0':<6}"
            f"{'100644':<8}"
            f"{len(data):<10}"
            "`\n"
        ).encode("ascii")
        assert len(header) == 60
        out.extend(header)
        out.extend(data)
        if len(data) % 2:
            out.append(ord("\n"))
    return bytes(out)


def build_tar(meta: dict, items: list[tuple[str, bytes, int, bool]], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    name, ver = meta["name"], meta["version"]
    out_path = out_dir / f"{name}-{ver}.tar.gz"
    top = f"{name}-{ver}/"

    units = " ".join(meta.get("enable_units", []))
    post_setup = meta.get("post_setup", "")
    install_sh = f"""#!/bin/sh
# Universal installer for {name} {ver} (Debian / Arch / Fedora / Alpine / chroot).
set -eu
ROOT=""
if [ "${{1:-}}" = "--root" ]; then
    ROOT="${{2:?missing root path}}"
fi
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
tar -C "$SCRIPT_DIR/root" -cf - . | tar -C "${{ROOT:-/}}" -xpf -
"""
    if post_setup:
        install_sh += f'sh "${{ROOT}}{post_setup}" "$ROOT"\n'
    if units:
        install_sh += f"""if [ -z "$ROOT" ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl daemon-reload
    systemctl enable {units}
elif [ -n "$ROOT" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl --root="$ROOT" enable {units} || true
fi
"""
    install_sh += f'echo "Installed {name} {ver} into ${{ROOT:-/}}"\n'

    seen: set[str] = set()
    with out_path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=EPOCH) as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
                _add_tar_file(tf, f"{top}install.sh", install_sh.encode("utf-8"), 0o755)
                for rel, data, mode, _ in items:
                    _ensure_tar_dirs(tf, seen, rel, f"{top}root/")
                    _add_tar_file(tf, f"{top}root/{rel}", data, mode)
    return out_path


def build_deb(meta: dict, items: list[tuple[str, bytes, int, bool]], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    name, ver, rel_num = meta["name"], meta["version"], meta.get("release", "1")
    arch = meta.get("arch", {}).get("deb", "all")
    out_path = out_dir / f"{name}_{ver}-{rel_num}_{arch}.deb"

    installed_kb = max(1, (sum(len(d) for _, d, _, _ in items) + 1023) // 1024)
    control_txt = (
        f"Package: {name}\n"
        f"Version: {ver}-{rel_num}\n"
        f"Section: admin\n"
        f"Priority: optional\n"
        f"Architecture: {arch}\n"
        f"Installed-Size: {installed_kb}\n"
        f"Maintainer: {meta.get('maintainer', 'P30 Mainline Port <p30@localhost>')}\n"
        f"Description: {meta['summary']}\n"
        f" {meta.get('description', meta['summary'])}\n"
    ).encode("utf-8")

    conffiles = "".join(f"/{r}\n" for r, _, _, is_conf in items if is_conf).encode("utf-8")
    md5sums = "".join(
        f"{hashlib.md5(d).hexdigest()}  {r}\n" for r, d, _, _ in items
    ).encode("utf-8")

    units = " ".join(meta.get("enable_units", []))
    post_setup = meta.get("post_setup", "")
    postinst = "#!/bin/sh\nset -e\n"
    if post_setup:
        postinst += f'if [ "$1" = "configure" ]; then sh "{post_setup}"; fi\n'
    if units:
        postinst += (
            'if [ "$1" = "configure" ] && [ -d /run/systemd/system ]; then\n'
            "    systemctl daemon-reload || true\n"
            f"    systemctl enable {units} || true\n"
            "fi\n"
        )

    ctrl_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=ctrl_buf, mtime=EPOCH) as gz:
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as tf:
            _add_tar_file(tf, "./control", control_txt, 0o644)
            _add_tar_file(tf, "./md5sums", md5sums, 0o644)
            if conffiles:
                _add_tar_file(tf, "./conffiles", conffiles, 0o644)
            if post_setup or units:
                _add_tar_file(tf, "./postinst", postinst.encode("utf-8"), 0o755)

    data_gz = build_data_tar_gz(items, prefix="./")
    deb_bytes = make_ar([
        ("debian-binary", b"2.0\n"),
        ("control.tar.gz", ctrl_buf.getvalue()),
        ("data.tar.gz", data_gz),
    ])
    out_path.write_bytes(deb_bytes)
    return out_path


def build_arch(meta: dict, items: list[tuple[str, bytes, int, bool]], tar_path: Path, out_dir: Path) -> Path:
    pkg_dir = out_dir / meta["name"]
    pkg_dir.mkdir(parents=True, exist_ok=True)
    name, ver, rel_num = meta["name"], meta["version"], meta.get("release", "1")
    tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    (pkg_dir / tar_path.name).write_bytes(tar_path.read_bytes())

    backups = " ".join(f"'{r}'" for r, _, _, is_conf in items if is_conf)
    units = " ".join(meta.get("enable_units", []))
    post_setup = meta.get("post_setup", "")
    install_script = f"{name}.install"
    has_install = bool(units or post_setup)

    pkgbuild = f"""# Maintainer: {meta.get('maintainer', 'P30 Mainline Port <p30@localhost>')}
pkgname={name}
pkgver={ver}
pkgrel={rel_num}
pkgdesc="{meta['summary']}"
arch=('{meta.get('arch', {}).get('arch', 'any')}')
url="{meta.get('url', 'https://github.com/teclast-p30-mainline')}"
license=('{meta['license']}')
backup=({backups})
source=("{tar_path.name}")
sha256sums=('{tar_sha}')
"""
    if has_install:
        pkgbuild += f'install="{install_script}"\n'
    pkgbuild += f"""
package() {{
    cd "$srcdir/{name}-{ver}/root"
    cp -a . "$pkgdir/"
}}
"""
    (pkg_dir / "PKGBUILD").write_bytes(pkgbuild.encode("utf-8"))

    if has_install:
        inst = "post_install() {\n"
        if post_setup:
            inst += f'    sh "{post_setup}"\n'
        if units:
            inst += "    if [ -d /run/systemd/system ]; then\n"
            inst += "        systemctl daemon-reload || true\n"
            inst += f"        systemctl enable {units} || true\n"
            inst += "    fi\n"
        inst += "}\n\npost_upgrade() {\n    post_install\n}\n"
        (pkg_dir / install_script).write_bytes(inst.encode("utf-8"))

    return pkg_dir / "PKGBUILD"


def build_rpm(meta: dict, items: list[tuple[str, bytes, int, bool]], tar_path: Path, out_dir: Path) -> Path:
    pkg_dir = out_dir / meta["name"]
    pkg_dir.mkdir(parents=True, exist_ok=True)
    name, ver, rel_num = meta["name"], meta["version"], meta.get("release", "1")
    (pkg_dir / tar_path.name).write_bytes(tar_path.read_bytes())

    units = " ".join(meta.get("enable_units", []))
    post_setup = meta.get("post_setup", "")
    file_lines = []
    for rel, _, _, is_conf in items:
        prefix = "%config(noreplace) " if is_conf else ""
        file_lines.append(f"{prefix}/{rel}")

    spec = f"""Name:           {name}
Version:        {ver}
Release:        {rel_num}%{{?dist}}
Summary:        {meta['summary']}
License:        {meta['license']}
URL:            {meta.get('url', 'https://github.com/teclast-p30-mainline')}
BuildArch:      {meta.get('arch', {}).get('rpm', 'noarch')}
Source0:        {tar_path.name}

%description
{meta.get('description', meta['summary'])}

%prep
%autosetup -n {name}-{ver}

%build
# No compilation required

%install
cp -a root/* %{{buildroot}}/

%post
"""
    if post_setup:
        spec += f'sh "{post_setup}" || :\n'
    if units:
        spec += (
            "if [ -d /run/systemd/system ]; then\n"
            "    systemctl daemon-reload || :\n"
            f"    systemctl enable {units} || :\n"
            "fi\n"
        )
    spec += "\n%files\n" + "\n".join(file_lines) + "\n"
    spec_path = pkg_dir / f"{name}.spec"
    spec_path.write_bytes(spec.encode("utf-8"))
    return spec_path


def package_bundle(meta: dict, items: list[tuple[str, bytes, int, bool]], formats: set[str]):
    tar_path = build_tar(meta, items, OUT_PKG / "tar")
    if "tar" in formats:
        print(f"TAR : {tar_path} ({tar_path.stat().st_size} B, sha256={hashlib.sha256(tar_path.read_bytes()).hexdigest()[:16]}...)")
    if "deb" in formats:
        p = build_deb(meta, items, OUT_PKG / "deb")
        print(f"DEB : {p} ({p.stat().st_size} B, sha256={hashlib.sha256(p.read_bytes()).hexdigest()[:16]}...)")
    if "arch" in formats:
        p = build_arch(meta, items, tar_path, OUT_PKG / "arch")
        print(f"ARCH: {p}")
    if "rpm" in formats:
        p = build_rpm(meta, items, tar_path, OUT_PKG / "fedora")
        print(f"RPM : {p}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Build P30 multi-distro device support packages.")
    ap.add_argument("--all", action="store_true", help="Build tar, deb, arch, and rpm outputs")
    ap.add_argument("--format", action="append", choices=["tar", "deb", "arch", "rpm"],
                    help="Select specific format(s)")
    ap.add_argument("--with-firmware", action="store_true",
                    help="Also package locally extracted non-free firmware separately")
    args = ap.parse_args()

    formats = {"tar", "deb", "arch", "rpm"} if (args.all or not args.format) else set(args.format)

    manifest = json.loads((DEVICE_DIR / "manifest.json").read_text(encoding="utf-8"))
    items = collect_device_files(manifest)
    print(f"Packaging {manifest['name']} {manifest['version']} ({len(items)} files)...")
    package_bundle(manifest, items, formats)

    if args.with_firmware:
        fw_meta = json.loads((DEVICE_DIR / "firmware-manifest.json").read_text(encoding="utf-8"))
        fw_items = collect_firmware_files(fw_meta)
        print(f"Packaging {fw_meta['name']} {fw_meta['version']} ({len(fw_items)} blobs)...")
        package_bundle(fw_meta, fw_items, formats)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
