"""Prepare copies of the P5Y6 vendor codecs for glibc 2.36+ and libp30.so.

Run with Python 3 and llvm-readelf in PATH. Only the seven inspected Android
builds are supported. Keep the sources untouched and out of version control.
"""
import argparse
import hashlib
from pathlib import Path
import re
import struct
import subprocess


BUILDS = {
    "e6b588ee2ce78b0350295b29e4ce2752fc0d933431f90e059b6604f388263f9e": 10,
    "786f19e1d97d3140c4bd6eefb164bc44f6c4c1c6be86353b0b64b84d6f8d76ab": 34,
    "1ee579bbf894631a45144fc71896027861630a8b470a05277a52d46ca3680895": 84,
    "1879acb6be8f31a084fe5da4445080cc3a9ac04570490fbdf833ea5b29da3268": 13,
    "e51c3cde613ac58819a06963cac9b83f5d64cc8f3c71f7672d751765f423b28f": 8,
    "3ace231f4ff6862dd31fda172bc87e4d4c3ca9974d5906bdb4a224b06501638e": 30,
    "b7c7895138859172be0b814ba33c97222a2d5d42853b3b0187ecd3bea14a4c86": 12,
}


def glob_dat(path):
    """Use LLVM's APS2 decoder. These builds have only zero-addend GLOB_DAT."""
    output = subprocess.check_output(["llvm-readelf", "-Wr", path], text=True)
    return [(int(a, 16), int(b, 16)) for a, b in re.findall(
        r"^([0-9a-f]+)\s+([0-9a-f]+)\s+R_AARCH64_GLOB_DAT\s+.*? \+ 0\s*$",
        output, re.MULTILINE)]


def convert(path):
    data = bytearray(path.read_bytes())
    count = BUILDS.get(hashlib.sha256(data).hexdigest())
    if not count:
        raise ValueError(f"unrecognized vendor build: {path}")
    # P5Y6 exposes a 0xc000 byte VSP register window.
    windows = {
        13: [(0x15280, 0x1528c), (0x169d0, 0x169d4)],
        84: [(0x12350, 0x1235c), (0x13968, 0x1396c)],
        10: [(0x9600, 0x960c), (0xaa48, 0xaa4c)],
        34: [(0xb4d4, 0xb4e0), (0xc9e0, 0xc9e4)],
    }
    if count in windows:
        sites = windows[count]
        for offset, high in sites:
            if (struct.unpack_from("<I", data, offset)[0] != 0x52880001 or
                    struct.unpack_from("<I", data, high)[0] != 0x72a00021):
                raise ValueError("unexpected VSP mmap length instructions")
            struct.pack_into("<I", data, offset, 0x52980001)  # mov w1, #0xc000
            struct.pack_into("<I", data, high, 0xd503201f)    # nop
    entries = glob_dat(path)
    if len(entries) != count:
        raise ValueError("unexpected llvm-readelf relocation output")
    rela = b"".join(struct.pack("<QQq", a, b, 0) for a, b in entries)

    # The first PT_LOAD has VA == file offset. Expand into the unused
    # alignment gap before .text, preserving the executable mapping.
    phoff, shoff = struct.unpack_from("<QQ", data, 32)
    phnum, _, shnum = struct.unpack_from("<HHH", data, 56)
    ph = [(p, *struct.unpack_from("<II6Q", data, p))
          for p in range(phoff, phoff + phnum * 56, 56)]
    first, second = [p for p in ph if p[1] == 1][:2]
    start = (first[6] + 7) & ~7
    end = start + len(rela)
    if end > second[3] or any(data[start:end]):
        raise ValueError("no space to expand APS2")
    data[start:end] = rela
    struct.pack_into("<QQ", data, first[0] + 32, end, end)

    # Rewrite the runtime table. Keep DT_RELR and the PLT as supplied.
    dyn = next(p for p in ph if p[1] == 2)
    off, size = dyn[3], dyn[6]
    tags = list(struct.iter_unpack("<QQ", data[off:off + size]))
    strtab = dict(tags)[5]
    needed = next(v for t, v in tags if t == 1 and
                  data.startswith(b"libutils.so\0", strtab + v))
    data[strtab + needed:strtab + needed + 10] = b"libp30.so\0"
    runtime = [(1, needed), (7, start), (8, len(rela))]
    discard = {1, 0x60000011, 0x60000012, 0x6ffffff0, 0x6ffffffe, 0x6fffffff}
    runtime.extend((t, v) for t, v in tags if t not in discard)
    data[off:off + size] = b"".join(struct.pack("<QQ", *pair)
                                  for pair in runtime).ljust(size, b"\0")
    for s in range(shoff, shoff + shnum * 64, 64):
        kind, = struct.unpack_from("<I", data, s + 4)
        if kind == 0x60000002:  # SHT_ANDROID_RELA -> SHT_RELA
            struct.pack_into("<I", data, s + 4, 4)
            struct.pack_into("<QQQ", data, s + 16, start, start, len(rela))
            struct.pack_into("<Q", data, s + 56, 24)
        elif kind in (0x6ffffffe, 0x6fffffff):
            data[s:s + 64] = bytes(64)
    return data, entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("sources", nargs="+", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    for source in args.sources:
        data, entries = convert(source)
        target = args.output / source.name
        with target.open("xb") as stream:
            stream.write(data)
        if glob_dat(target) != entries:
            raise ValueError(f"failed relocation roundtrip: {target}")
        print(f"{target}: {len(entries)} GLOB_DAT verified")


if __name__ == "__main__":
    main()
