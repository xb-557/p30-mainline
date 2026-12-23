"""Adapt a private converted P5Y6 HEVC copy to the 48 KiB VSP resource."""
import argparse
import hashlib
from pathlib import Path
import struct


SONAME = "libomx_hevcdec_hw_sprd.so"
INPUT = "d8d6e39472dc2c64f9351a31f711ac91200c9a6abf5d6b2692cfdc42ebaec9dd"


def adapt(blob):
    if hashlib.sha256(blob).hexdigest() != INPUT:
        raise ValueError("expected the original prepare_decoder.py HEVC output")
    data = bytearray(blob)
    # RX segment has VA == file offset. Patch lengths in VSP_OPEN_Dev
    # and the munmap helper shared by the error and normal close paths.
    for low, high in ((0x1027c, 0x10288), (0x11848, 0x1184c)):
        for offset, expected, replacement in (
                (low, 0x52880001, 0x52980001),  # mov w1, #0xc000
                (high, 0x72a00021, 0xd503201f)):  # nop
            if struct.unpack_from("<I", data, offset)[0] != expected:
                raise ValueError(f"unexpected instruction at {offset:#x}")
            struct.pack_into("<I", data, offset, replacement)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("converted", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    data = adapt((args.converted / SONAME).read_bytes())
    args.output.mkdir(parents=True, exist_ok=True)
    with (args.output / SONAME).open("xb") as stream:
        stream.write(data)
    print(SONAME, hashlib.sha256(data).hexdigest())
