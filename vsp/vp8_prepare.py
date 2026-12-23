"""Adapt a private converted P5Y6 VP8 copy to the 48 KiB VSP resource."""
import argparse
import hashlib
from pathlib import Path
import struct


SONAME = "libomx_vpxdec_hw_sprd.so"
INPUT = "dff82608437b930754fb7f06c6e0df285abbe1d74aec90e43024218ee1e28f89"


def adapt(blob):
    if hashlib.sha256(blob).hexdigest() != INPUT:
        raise ValueError("expected the original prepare_decoder.py VP8 output")
    data = bytearray(blob)
    for low, high in ((0x8d98, 0x8da4), (0xa268, 0xa26c)):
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
