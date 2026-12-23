"""Adapt a private converted P5Y6 VP9 copy to the 48 KiB VSP resource."""
import argparse
import hashlib
from pathlib import Path
import struct


SONAME = "libomx_vp9dec_hw_sprd.so"
INPUT = "bc1892d5821e589e72497a378925ca3d1e63a42d2e00d54b99b18b46e763c1b4"


def adapt(blob):
    if hashlib.sha256(blob).hexdigest() != INPUT:
        raise ValueError("expected the original prepare_decoder.py VP9 output")
    data = bytearray(blob)
    for low, high in ((0x105a8, 0x105b4), (0x11cdc, 0x11ce0)):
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
