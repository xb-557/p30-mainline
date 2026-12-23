"""P5Y6 HEVC IP20 probe for locally generated Main-profile fixtures."""
import argparse
import ctypes as c
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import struct


LIB = "libomx_hevcdec_hw_sprd.so"
HASHES = {
    LIB: "eee8a22311a9f6921c7848ee4d3d7fc6b9bd27d1284effdf66c714dbaedeed2b",
    "libp30.so": "420a603c6c3edb3d847dc332597629b5ffc2604b40a86f765690bbe728343c55",
}


def align(value, multiple):
    return (value + multiple - 1) // multiple * multiple


def visible_nv12(mem, width, height, stride, lines):
    def rows(start, count):
        if stride == width:
            return bytes(mem[start:start + width * count])
        out = bytearray(width * count)
        pos = start
        for row in range(count):
            out[row * width:(row + 1) * width] = mem[pos:pos + width]
            pos += stride
        return bytes(out)

    return rows(0, height) + rows(stride * lines, height // 2)


def check(path):
    for name, digest in HASHES.items():
        data = (path / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"wrong P5Y6 test input: {name}")
    matrix = json.loads((path / "matrix.json").read_text())
    entry = matrix["codecs"]["hevc"]
    width, height, count = matrix["width"], matrix["height"], matrix["count"]
    if entry["file"] != "hevc.h265" or width < 64 or height < 64 or count < 1:
        raise ValueError("invalid HEVC fixture metadata")
    stream = (path / entry["file"]).read_bytes()
    if hashlib.sha256(stream).hexdigest() != entry["sha256"]:
        raise ValueError("HEVC stream does not match matrix.json")
    nals = re.split(b"\0\0\0?\1", stream)[1:]
    kinds = [n[0] >> 1 & 63 for n in nals]
    if kinds not in ([32, 33, 34, k] + [1] * (count - 1) for k in (19, 20)):
        raise ValueError("unexpected HEVC NAL sequence")
    refs = json.loads((path / "hevc.json").read_text())
    if len(refs) != count or len({d for row in refs for d in row.values()}) != count * 4:
        raise ValueError("ambiguous software references")
    return dict(width=width, height=height, count=count, nals=nals, refs=refs)


def hardware(path, fixtures, count):
    import fcntl
    from vsp_io import Buffer, irq_count

    nals = fixtures["nals"]
    refs = fixtures["refs"]
    width, height = fixtures["width"], fixtures["height"]
    high_res = width * height > 320 * 256

    if os.uname().machine != "aarch64" or mmap.PAGESIZE != 4096:
        raise RuntimeError("requires ARM64 Linux with 4 KiB pages")
    # The vendor OPEN path does not reject MAP_FAILED before touching MMIO.
    # Verify the driver interface without accessing any register.
    with open("/dev/sprd_vsp", "r+b", buffering=0) as probe:
        version = bytearray(4)
        fcntl.ioctl(probe, 0x6d0a, version)
        if struct.unpack("<I", version)[0] != 20:
            raise RuntimeError("wrong VSP IP")
        with mmap.mmap(probe.fileno(), 0xc000, flags=mmap.MAP_SHARED):
            pass
    shim = c.CDLL(str(path / "libp30.so"))
    lib = c.CDLL(str(path / LIB))
    ptr, u32 = c.c_void_p, c.c_uint32
    lib.H265DecInit.argtypes = [ptr] * 4
    lib.H265DecRelease.argtypes = [ptr]
    lib.H265DecMemInit.argtypes = [ptr, ptr]
    lib.H265DecDecode.argtypes = [ptr] * 3
    lib.H265Dec_SetCurRecPic.argtypes = [ptr] * 5 + [u32, u32]
    lib.H265Dec_SetCurRecPic.restype = None
    lib.H265Dec_ReleaseRefBuffers.argtypes = [ptr]
    lib.H265Dec_ReleaseRefBuffers.restype = None
    backing = mmap.mmap(-1, 4 << 20)
    address = c.addressof(c.c_char.from_buffer(backing))
    internal = (c.c_uint64 * 5)(address, 0, len(backing))
    handle = (ptr * 16)()
    fmt, opts = (u32 * 16)(), (u32 * 16)()
    handle[1] = c.addressof(handle)
    buffers, errors = [], []
    holds = {}
    mv_used = 0

    @c.CFUNCTYPE(c.c_int, ptr, ptr)
    def bind(_, pic):
        if pic not in holds:
            errors.append("unknown picture")
            return -1
        holds[pic] += 1
        return 0

    @c.CFUNCTYPE(c.c_int, ptr, ptr)
    def unbind(_, pic):
        if not holds.get(pic):
            errors.append("unbalanced release")
            return -1
        holds[pic] -= 1
        return 0

    @c.CFUNCTYPE(c.c_int, ptr, u32)
    def alloc_extra(_, size):
        print(f"HEVC external={size}")
        try:
            if not 0 < size <= len(extra.mem) or not extra.dev:
                raise ValueError("invalid external allocation")
            desc = (c.c_uint64 * 10)()
            desc[5:8] = (extra.ptr, extra.dev, size)
            extra.sync(3)
            try:
                rc = lib.H265DecMemInit(handle, desc)
            finally:
                extra.sync(7)
            if rc:
                raise RuntimeError(f"H265DecMemInit={rc}")
            return 0
        except Exception as exc:
            errors.append(str(exc))
            return -1

    @c.CFUNCTYPE(c.c_int, ptr, u32, c.POINTER(c.c_uint64))
    def alloc_mv(_, size, out):
        nonlocal mv_used
        print(f"HEVC mv={size}")
        aligned = (size + 4095) & ~4095
        if not out or not 0 < aligned <= len(mv.mem) - mv_used or not mv.dev:
            errors.append("invalid MV allocation")
            return -1
        out[0] = mv.dev + mv_used
        mv_used += aligned
        return 0

    for i, fn in enumerate((bind, unbind, alloc_extra, alloc_mv), 2):
        handle[i] = c.cast(fn, ptr).value
    print("H265DecInit")
    rc = lib.H265DecInit(handle, internal, fmt, opts)
    base, fd, ip = struct.unpack_from("<Qi8xi", backing)
    print(f"init={rc} fd={fd} ip={ip}")
    if (rc or handle[0] != address or fd < 1 or ip != 20 or errors or
            os.readlink(f"/proc/self/fd/{fd}") != "/dev/sprd_vsp"):
        raise RuntimeError("invalid HEVC decoder context")
    try:
        mmio = (base + 0x61200000) & ((1 << 64) - 1)
        if not mmio or mmio % mmap.PAGESIZE or internal[0] != address + 0x6dc0:
            raise RuntimeError("unexpected VSP mapping or host state size")
        if count is not None:
            with open("/dev/dma_heap/system", "r+b", buffering=0) as heap:
                sizes = [1, 64 if high_res else 4, 16 if high_res else 2]
                sizes += [4 if high_res else 1] * max(1, count)
                for size in sizes:
                    buffers.append(Buffer(heap.fileno(), size << 20))
            stream, extra, mv, *pictures = buffers
            for buf in buffers:
                buf.map_vsp(fd)
            holds.update((pic.ptr, 0) for pic in pictures)
            layout = None
            geometry = None
            for index, nal in enumerate(nals[:3+count]):
                pic = pictures[max(index-3, 0)]
                kind = nal[0] >> 1 & 63
                if index >= 3:
                    pic.sync(2)
                    c.memset(pic.ptr, 0xa5, len(pic.mem))
                    pic.sync(6)
                packet = b"\0\0\0\1" + nal
                stream.sync(2)
                stream.mem[:len(packet)+256] = packet + b"\0\0\0\1" + bytes(252)
                stream.sync(6)
                attempts = 0
                while True:
                    inp = c.create_string_buffer(256)
                    out = c.create_string_buffer(256)
                    struct.pack_into("<QQI", inp, 0, stream.ptr, stream.dev, len(packet))
                    # H265DecDecode copies +0xbc (buffer capacity) and reads
                    # +0xa0 as the caller's slice type. 3 is the IDR value;
                    # +0xa1 must stay zero or slice parsing is skipped.
                    struct.pack_into("<I", inp, 0xbc, len(stream.mem))
                    struct.pack_into("<BBB", inp, 0xa0, 3 if kind in (19, 20) else 0, 0, 0)
                    # x3 is optional SEI storage. x4 is the opaque picture token.
                    lib.H265Dec_SetCurRecPic(handle, pic.ptr, pic.dev, None, pic.ptr,
                                             max(1, index-2), 0)
                    before = irq_count()
                    rc = lib.H265DecDecode(handle, inp, out)
                    after = irq_count()
                    used, = struct.unpack_from("<I", inp, 16)
                    attempts += 1
                    if rc or errors:
                        raise RuntimeError(f"decode failure: rc={rc} errors={errors}")
                    if used == len(packet):
                        break
                    # The first slice after new SPS data initializes the decoder
                    # and returns used=0. Retry the same packet once.
                    if used == 0 and attempts < 2 and after == before:
                        continue
                    raise RuntimeError(f"incomplete NAL: used={used}/{len(packet)}")
                print(f"HEVC NAL={kind} length={len(packet)} attempts={attempts}")
                print(f"decode={rc} used={used} irq={before}->{after}")
                if index < 3:
                    continue
                pic.sync(1)
                try:
                    if geometry is None:
                        strides = []
                        for multiple in (1, 64, 128, 256, 512):
                            value = width if multiple == 1 else align(width, multiple)
                            if value not in strides:
                                strides.append(value)
                        lines_list = []
                        for multiple in (1, 8, 16, 32, 64):
                            value = height if multiple == 1 else align(height, multiple)
                            if value not in lines_list:
                                lines_list.append(value)
                        for stride in strides:
                            for lines in lines_list:
                                if stride * lines + stride * (height // 2) > len(pic.mem):
                                    continue
                                actual = visible_nv12(pic.mem, width, height, stride, lines)
                                if hashlib.sha256(actual).hexdigest() == refs[index-3]["nv12"]:
                                    geometry = (stride, lines)
                                    print(f"NV12 stride={stride} uv_offset={stride*lines}")
                                    break
                            if geometry is not None:
                                break
                        else:
                            raise RuntimeError("no HEVC NV12 stride/crop matches the reference")
                        digest = hashlib.sha256(actual).hexdigest()
                    else:
                        actual = visible_nv12(pic.mem, width, height, *geometry)
                        digest = hashlib.sha256(actual).hexdigest()
                finally:
                    pic.sync(5)
                matches = [k for k, v in refs[index-3].items() if v == digest]
                print(f"picture={index-2} digest={digest} layout={matches}")
                if (before is None or after is None or after <= before or
                        len(matches) != 1 or layout and layout != matches[0]):
                    raise RuntimeError("HEVC IRQ, format or frame mismatch")
                layout = matches[0]
            if count:
                lib.H265Dec_ReleaseRefBuffers(handle)
    finally:
        rc = lib.H265DecRelease(handle)
        print(f"release={rc} held={sum(holds.values())}")
        for buf in buffers:
            buf.mem.close()
            os.close(buf.fd)
        backing.close()
    if errors or any(holds.values()) or rc or os.path.exists(f"/proc/self/fd/{fd}"):
        raise RuntimeError(f"HEVC cleanup failed: {errors}")
    if count is None:
        print("P30_HEVC_INIT_PASS")
    elif not count:
        print("P30_HEVC_HEADERS_PASS")
    else:
        print(f"P30_HEVC_FRAME_PASS frames={count} layout={layout}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--init-only", action="store_true")
    mode.add_argument("--headers", action="store_true")
    mode.add_argument("--frames", type=int)
    args = parser.parse_args()
    path = args.directory.resolve()
    fixtures = check(path)
    if args.offline:
        print("P30_HEVC_INPUTS_PASS")
    else:
        if args.frames is not None and not 1 <= args.frames <= fixtures["count"]:
            parser.error(f"--frames must be between 1 and {fixtures['count']}")
        hardware(path, fixtures, 0 if args.headers else args.frames)
