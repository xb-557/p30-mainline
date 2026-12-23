"""Run on the tablet with python3 check_decoder.py /path/to/converted.

Only use trusted local copies produced by prepare_decoder.py. No VSP ioctls
or video decoding are performed. Test dlopen, API lookup and AVC NAL parsing.
"""
import argparse
import ctypes as c
import os
from pathlib import Path


def check_avc(lib):
    # P5Y6 AVC export at 0xf424 takes an unused handle, data, signed length
    # and two uint32_t outputs. Use a complete 4-byte Annex B prefix.
    get_type = lib.H264DecGetNALType
    out = c.POINTER(c.c_uint32)
    get_type.argtypes = [c.c_void_p, c.c_char_p, c.c_int, out, out]
    get_type.restype = c.c_int
    for header, expected in [(0x67, (7, 3)), (0x65, (5, 3)), (0x06, (6, 0))]:
        packet = bytes([0, 0, 0, 1, header, 0x80])
        kind, ref = c.c_uint32(99), c.c_uint32(99)
        rc = get_type(None, packet, len(packet), c.byref(kind), c.byref(ref))
        if rc or (kind.value, ref.value) != expected:
            raise RuntimeError(f"NAL {header:#x}: {rc}, {kind.value}, {ref.value}")
    print("AVC NAL header tests passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    root = parser.parse_args().directory.resolve()
    mode = os.RTLD_NOW | os.RTLD_LOCAL
    # Preload by full path. The shim's SONAME satisfies the vendor DT_NEEDED.
    shim = c.CDLL(str(root / "libp30.so"), mode=mode)
    shim.__errno.restype = c.POINTER(c.c_int)
    if not shim.__errno():
        raise RuntimeError("missing glibc errno pointer")
    for codec, prefix in [("avc", "H264"), ("hevc", "H265"),
                          ("vp9", "VP9"), ("vpx", "VP8")]:
        lib = c.CDLL(str(root / f"libomx_{codec}dec_hw_sprd.so"), mode=mode)
        for fn in ("Init", "MemInit", "Decode", "Release"):
            getattr(lib, prefix + "Dec" + fn)
        print(f"{prefix} loaded and exports resolved", flush=True)
        if codec == "avc":
            check_avc(lib)


if __name__ == "__main__":
    main()
