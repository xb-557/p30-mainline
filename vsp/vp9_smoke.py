"""P5Y6 VP9 IP20 probe for locally generated IVF fixtures."""
import argparse
import ctypes as c
import hashlib
import json
import mmap
import os
from pathlib import Path
import struct


LIB = "libomx_vp9dec_hw_sprd.so"
HASHES = {
    LIB: "db0b5c402f6d614934fb5b05e8d3b94eb78e4795df3940a41ff00f5c3ff6fe7e",
    "libp30.so": "420a603c6c3edb3d847dc332597629b5ffc2604b40a86f765690bbe728343c55",
}
LAYOUTS = ("nv12", "nv21", "yuv420p", "yv12")
UNCACHED_HEAP = "/dev/dma_heap/system-uncached"
INTERNAL_REFS = 3


def align(value, multiple):
    return (value + multiple - 1) // multiple * multiple


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def check(path):
    for name, digest in HASHES.items():
        data = (path / name).read_bytes()
        if sha256(data) != digest:
            raise ValueError(f"wrong P5Y6 test input: {name}")
    matrix = json.loads((path / "matrix.json").read_text())
    entry = matrix["codecs"]["vp9"]
    width, height, count = matrix["width"], matrix["height"], matrix["count"]
    if (entry["file"] != "vp9.ivf" or width < 64 or height < 64 or
            width % 2 or height % 2 or count < 2):
        raise ValueError("invalid VP9 fixture metadata")
    stream = (path / entry["file"]).read_bytes()
    if sha256(stream) != entry["sha256"]:
        raise ValueError("VP9 stream does not match matrix.json")
    if struct.unpack_from("<4sHH4sHHII", stream) != (
            b"DKIF", 0, 32, b"VP90", width, height, matrix["fps"], 1):
        raise ValueError("unexpected VP9 IVF header")
    frames = entry["frames"]
    if len(frames) != count:
        raise ValueError("VP9 frame count mismatch")
    payloads = []
    pos = 32
    for index, item in enumerate(frames):
        if pos + 12 > len(stream):
            raise ValueError("truncated IVF packet header")
        length, timestamp = struct.unpack_from("<IQ", stream, pos)
        start = pos + 12
        end = start + length
        if (item["offset"] != start or item["length"] != length or
                timestamp != index or not length or end > len(stream)):
            raise ValueError(f"invalid VP9 IVF packet {index}")
        payload = stream[start:end]
        first = payload[0]
        key = not bool(first & 0x4)
        if (first >> 3 != 0b10000 or not (first & 0x2) or
                key != item["key"] or key != (index % 2 == 0)):
            raise ValueError(f"unexpected VP9 frame tag {index}")
        payloads.append(payload)
        pos = end
    if pos != len(stream):
        raise ValueError("trailing IVF bytes")
    refs = json.loads((path / "vp9.json").read_text())
    if len(refs) != count:
        raise ValueError("VP9 reference count mismatch")
    digests = set()
    for row in refs:
        if set(row) != set(LAYOUTS):
            raise ValueError("unexpected VP9 reference layouts")
        for digest in row.values():
            if (not isinstance(digest, str) or len(digest) != 64 or
                    any(ch not in "0123456789abcdef" for ch in digest) or
                    digest in digests):
                raise ValueError("ambiguous software references")
            digests.add(digest)
    return dict(width=width, height=height, count=count,
                payloads=payloads, refs=refs)


def packed_rows(mem, base, stride, width, rows):
    if base < 0 or width <= 0 or rows <= 0 or stride < width:
        return None
    end = base + (rows - 1) * stride + width
    if end > len(mem):
        return None
    if stride == width:
        return bytes(mem[base:base + width * rows])
    out = bytearray(width * rows)
    for row in range(rows):
        pos = base + row * stride
        out[row * width:(row + 1) * width] = mem[pos:pos + width]
    return bytes(out)


def extract_digest(mem, width, height, geom):
    y = packed_rows(mem, 0, geom["y_stride"], width, height)
    if y is None:
        return None
    if geom["kind"] == "semi":
        uv = packed_rows(mem, geom["uv_offset"], geom["uv_stride"],
                         width, height // 2)
        if uv is None:
            return None
        return sha256(y + uv)
    chroma_width = width // 2
    chroma_rows = height // 2
    c1 = packed_rows(mem, geom["plane1"], geom["c_stride"],
                     chroma_width, chroma_rows)
    c2 = packed_rows(mem, geom["plane2"], geom["c_stride"],
                     chroma_width, chroma_rows)
    if c1 is None or c2 is None:
        return None
    return sha256(y + c1 + c2)


def unique(values):
    result = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def candidate_geometries(width, height):
    luma_strides = unique([
        width, align(width, 16), align(width, 32), align(width, 64),
        align(width, 128), align(width, 256), align(width, 512),
    ])
    luma_lines = unique([
        height, align(height, 16), align(height, 32), align(height, 64),
        align(height, 128),
    ])
    uv_strides = unique(luma_strides + [
        width, align(width, 16), align(width, 32), align(width, 64),
        align(width, 128), align(width, 256),
    ])
    chroma_width = width // 2
    chroma_strides = unique([
        chroma_width, align(chroma_width, 16), align(chroma_width, 32),
        align(chroma_width, 64), align(chroma_width, 128),
    ] + luma_strides)
    chroma_lines = unique([
        height // 2, align(height // 2, 16), align(height // 2, 32),
        align(height // 2, 64), align(height // 2, 128),
    ])
    result = []
    for y_stride in luma_strides:
        for y_lines in luma_lines:
            y_size = y_stride * y_lines
            semi_offsets = unique([
                y_size, align(y_size, 64), align(y_size, 256),
                align(y_size, 4096),
            ])
            for uv_offset in semi_offsets:
                for uv_stride in uv_strides:
                    result.append(dict(kind="semi", y_stride=y_stride,
                                       y_lines=y_lines, uv_offset=uv_offset,
                                       uv_stride=uv_stride))
            plane1_offsets = unique([
                y_size, align(y_size, 64), align(y_size, 256),
                align(y_size, 4096),
            ])
            for plane1 in plane1_offsets:
                for c_stride in chroma_strides:
                    for c_lines in chroma_lines:
                        plane2_base = plane1 + c_stride * c_lines
                        plane2_offsets = unique([
                            plane2_base, align(plane2_base, 64),
                            align(plane2_base, 256),
                            align(plane2_base, 4096),
                        ])
                        for plane2 in plane2_offsets:
                            result.append(dict(
                                kind="planar", y_stride=y_stride,
                                y_lines=y_lines, plane1=plane1,
                                plane2=plane2, c_stride=c_stride,
                                c_lines=c_lines))
    return result


def find_layout(mem, width, height, refs):
    matches = []
    tried = 0
    for geom in candidate_geometries(width, height):
        digest = extract_digest(mem, width, height, geom)
        if digest is None:
            continue
        tried += 1
        for name in LAYOUTS:
            if refs[name] == digest:
                matches.append((geom, name, digest))
    return matches, tried


def describe_geometry(geom):
    if geom["kind"] == "semi":
        return (f"stride={geom['y_stride']} lines={geom['y_lines']} "
                f"uv_offset={geom['uv_offset']} uv_stride={geom['uv_stride']}")
    return (f"stride={geom['y_stride']} lines={geom['y_lines']} "
            f"plane1={geom['plane1']} plane2={geom['plane2']} "
            f"c_stride={geom['c_stride']} c_lines={geom['c_lines']}")


def open_fds(target):
    result = []
    for name in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{name}") == target:
                result.append(int(name))
        except OSError:
            pass
    return sorted(result)


def hardware(path, fixtures, count):
    import fcntl
    from vsp_io import Buffer, irq_count

    width, height = fixtures["width"], fixtures["height"]
    refs = fixtures["refs"]
    payloads = fixtures["payloads"]

    if os.uname().machine != "aarch64" or mmap.PAGESIZE != 4096:
        raise RuntimeError("requires ARM64 Linux with 4 KiB pages")
    if count is not None and not Path(UNCACHED_HEAP).exists():
        raise RuntimeError(f"VP9 requires {UNCACHED_HEAP}")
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
    lib.VP9DecInit.argtypes = [ptr] * 4
    lib.VP9DecInit.restype = c.c_int
    lib.VP9DecMemInit.argtypes = [ptr, ptr]
    lib.VP9DecMemInit.restype = c.c_int
    lib.VP9DecSetCurRecPic.argtypes = [ptr, ptr, ptr, ptr, u32, u32]
    lib.VP9DecSetCurRecPic.restype = None
    lib.VP9DecDecode.argtypes = [ptr] * 3
    lib.VP9DecDecode.restype = c.c_int
    lib.VP9DecRelease.argtypes = [ptr]
    lib.VP9DecRelease.restype = c.c_int

    backing = mmap.mmap(-1, 4 << 20)
    address = c.addressof(c.c_char.from_buffer(backing))
    internal = (c.c_uint64 * 5)(address, 0, len(backing))
    handle = (ptr * 16)()
    config = (u32 * 16)()
    options = (u32 * 16)()
    handle_address = c.addressof(handle)
    handle[1] = handle_address

    buffers = []
    errors = []
    holds = {}
    known_tokens = set()
    alloc_requests = []
    counts = {"bind": 0, "unbind": 0}
    arena = None

    @c.CFUNCTYPE(c.c_int, ptr, ptr, u32)
    def bind(opaque, token, reserved):
        if (opaque or 0) != handle_address or reserved:
            errors.append("invalid VP9 bind callback arguments")
            return -1
        token = token or 0
        if token not in known_tokens:
            errors.append(f"unknown VP9 bind token {token:#x}")
        holds[token] = holds.get(token, 0) + 1
        counts["bind"] += 1
        print(f"bind token={token:#x} refs={holds[token]}")
        return 0

    @c.CFUNCTYPE(c.c_int, ptr, ptr, u32)
    def unbind(opaque, token, reserved):
        if (opaque or 0) != handle_address or reserved:
            errors.append("invalid VP9 unbind callback arguments")
            return -1
        token = token or 0
        if holds.get(token, 0) <= 0:
            errors.append(f"unbalanced VP9 unbind token {token:#x}")
            return -1
        holds[token] -= 1
        counts["unbind"] += 1
        print(f"unbind token={token:#x} refs={holds[token]}")
        return 0

    @c.CFUNCTYPE(c.c_int, ptr, u32)
    def alloc_extra(opaque, size):
        if (opaque or 0) != handle_address:
            errors.append("invalid VP9 alloc_extra callback arguments")
            return -1
        print(f"VP9 external={size}")
        alloc_requests.append(size)
        if arena is None or not 0 < size <= len(arena.mem):
            errors.append(f"invalid VP9 external request {size}")
            return -1
        desc = (c.c_uint64 * 10)()
        desc[5:8] = (arena.ptr, arena.dev, size)
        arena.sync(3)
        try:
            rc = lib.VP9DecMemInit(handle, desc)
        finally:
            arena.sync(7)
        if rc:
            errors.append(f"VP9DecMemInit callback={rc}")
            return -1
        used, capacity, host, iova = struct.unpack_from(
            "<IIQQ", backing, 0x78a8)
        if (used or capacity != size or host != arena.ptr or
                iova != arena.dev):
            errors.append("invalid VP9 external arena after callback")
            return -1
        return 0

    for index, callback in enumerate((bind, unbind, alloc_extra), 2):
        handle[index] = c.cast(callback, ptr).value

    release_rc = None
    fd = -1
    initialized = False
    try:
        print("VP9DecInit")
        rc = lib.VP9DecInit(handle, internal, config, options)
        base, fd, ip = struct.unpack_from("<Qi8xi", backing)
        print(f"init={rc} fd={fd} ip={ip} base={base:#x}")
        if (rc or handle[0] != address or fd < 1 or ip != 20 or not base or
                struct.unpack_from("<Q", backing, 0x78)[0] != handle_address or
                os.readlink(f"/proc/self/fd/{fd}") != "/dev/sprd_vsp"):
            raise RuntimeError("invalid VP9 decoder context")
        initialized = True
        used, size, host, iova = struct.unpack_from("<IIQQ", backing, 0x7890)
        expected_size = len(backing) - 0x7928
        if (used < 0x2800 or used > size or size != expected_size or
                host != address + 0x7928 or iova != 0x7928 or
                internal[0] != address + 0x7928 or internal[1] != 0x7928 or
                internal[2] != expected_size):
            raise RuntimeError(
                f"invalid VP9 internal arena: used={used} size={size} "
                f"host={host:#x} iova={iova:#x}")

        if count is not None:
            with open(UNCACHED_HEAP, "r+b", buffering=0) as uheap:
                arena = Buffer(uheap.fileno(), 16 << 20)
                buffers.append(arena)
            with open("/dev/dma_heap/system", "r+b", buffering=0) as heap:
                stream = Buffer(heap.fileno(), 64 << 10)
                buffers.append(stream)
                pictures = []
                for _ in range(count):
                    picture = Buffer(heap.fileno(), 1 << 20)
                    buffers.append(picture)
                    pictures.append(picture)
            for buf in buffers:
                buf.map_vsp(fd)
            known_tokens.update(picture.ptr for picture in pictures)
            desc = (c.c_uint64 * 10)()
            desc[5:8] = (arena.ptr, arena.dev, len(arena.mem))
            arena.sync(3)
            try:
                rc = lib.VP9DecMemInit(handle, desc)
            finally:
                arena.sync(7)
            print(f"mem_init={rc}")
            if rc:
                raise RuntimeError(f"VP9DecMemInit={rc}")
            used, capacity, host, iova = struct.unpack_from(
                "<IIQQ", backing, 0x78a8)
            if (used or capacity != len(arena.mem) or host != arena.ptr or
                    iova != arena.dev):
                raise RuntimeError("invalid VP9 external arena state")

        if count is None:
            layout = None
        else:
            layout = None
            geometry = None
            for index in range(count):
                picture = pictures[index]
                payload = payloads[index]
                picture.sync(2)
                c.memset(picture.ptr, 0xa5, len(picture.mem))
                picture.sync(6)
                stream.sync(2)
                stream.mem[:] = bytes(len(stream.mem))
                stream.mem[:len(payload)] = payload
                stream.sync(6)
                lib.VP9DecSetCurRecPic(handle, picture.ptr, picture.dev,
                                       picture.ptr, index + 1, 0)

                def decode_once():
                    inp = c.create_string_buffer(256)
                    out = c.create_string_buffer(256)
                    struct.pack_into("<QQI", inp, 0, stream.ptr, stream.dev,
                                     len(payload))
                    struct.pack_into("<I", inp, 0x18, 0)
                    struct.pack_into("<BBB", inp, 0xa8,
                                     INTERNAL_REFS, 0, 0)
                    struct.pack_into("<I", inp, 0xac, len(stream.mem))
                    before = irq_count()
                    rc = lib.VP9DecDecode(handle, inp, out)
                    after = irq_count()
                    return rc, inp, out, before, after

                rc, inp, out, before, after = decode_once()
                if rc == -10:
                    new_w, new_h = struct.unpack_from("<II", backing, 0x91c)
                    print(f"decode=-10 size={new_w}x{new_h}; "
                          "retry same frame once")
                    if ((new_w, new_h) != (width, height) or
                            before is None or after != before):
                        raise RuntimeError(
                            "unexpected VP9 resolution-change state")
                    rc, inp, out, before, after = decode_once()
                show, = struct.unpack_from("<I", out, 0x30)
                out_w, out_h = struct.unpack_from("<II", out, 0x18)
                token, = struct.unpack_from("<Q", out, 0x38)
                out_id, = struct.unpack_from("<I", out, 0x44)
                out_host, out_second = struct.unpack_from("<QQ", out, 0)
                out_show = struct.unpack_from("<B", out, 0x48)[0]
                used, = struct.unpack_from("<I", inp, 0x10)
                print(f"frame={index} key={index % 2 == 0} "
                      f"len={len(payload)}")
                print(f"decode={rc} used={used} irq={before}->{after} "
                      f"show={show} size={out_w}x{out_h} id={out_id} "
                      f"token={token:#x} host={out_host:#x} "
                      f"second={out_second:#x} show_frame={out_show}")
                if (rc or errors or not show or out_show != 1 or
                        (out_w, out_h) != (align(width, 64),
                                           align(height, 64)) or
                        token != picture.ptr or out_host != picture.ptr or
                        not (out_host <= out_second <
                             picture.ptr + len(picture.mem)) or
                        out_id != index + 1 or used != len(payload) or
                        before is None or after is None or after <= before):
                    raise RuntimeError("VP9 decode or descriptor mismatch")
                picture.sync(1)
                try:
                    if geometry is None:
                        matches, tried = find_layout(
                            picture.mem, width, height, refs[index])
                        layouts = {name for _, name, _ in matches}
                        if len(layouts) != 1:
                            raise RuntimeError(
                                f"no unique VP9 layout match "
                                f"({sorted(layouts)} in {tried} tries)")
                        layout = layouts.pop()
                        preferred = ("semi" if layout in ("nv12", "nv21")
                                     else "planar")
                        geometry, _, digest = next(
                            (match for match in matches
                             if match[0]["kind"] == preferred), matches[0])
                        print(f"{layout} {describe_geometry(geometry)}")
                    else:
                        digest = extract_digest(
                            picture.mem, width, height, geometry)
                        hits = [name for name in LAYOUTS
                                if refs[index][name] == digest]
                        if hits != [layout]:
                            raise RuntimeError(
                                f"VP9 frame {index} layout mismatch: {hits}")
                finally:
                    picture.sync(5)
                print(f"picture={index + 1} digest={digest} layout=[{layout}]")
            if alloc_requests:
                print(f"external_requests={alloc_requests}")
            else:
                errors.append("VP9 alloc_extra callback was not called")
    finally:
        if initialized:
            release_rc = lib.VP9DecRelease(handle)
            fd_closed = not os.path.exists(f"/proc/self/fd/{fd}")
            print(f"release={release_rc} held={sum(holds.values())} "
                  f"bind={counts['bind']} unbind={counts['unbind']}")
        else:
            fd_closed = True
        for buf in buffers:
            buf.mem.close()
            os.close(buf.fd)
        backing.close()
    leftovers = open_fds("/dev/sprd_vsp") + open_fds(UNCACHED_HEAP)
    if (errors or any(holds.values()) or release_rc or not fd_closed or
            leftovers):
        raise RuntimeError(
            f"VP9 cleanup failed: {errors} leftovers={leftovers}")
    if count is not None:
        if (counts["bind"] < count or
                counts["bind"] != counts["unbind"]):
            raise RuntimeError("VP9 callback accounting mismatch")
    if count is None:
        print("P30_VP9_INIT_PASS")
    else:
        print(f"P30_VP9_FRAME_PASS frames={count} layout={layout}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--init-only", action="store_true")
    mode.add_argument("--frames", type=int)
    args = parser.parse_args()
    path = args.directory.resolve()
    fixtures = check(path)
    if args.offline:
        print("P30_VP9_INPUTS_PASS")
    else:
        if args.frames is not None and not 1 <= args.frames <= fixtures["count"]:
            parser.error(f"--frames must be between 1 and {fixtures['count']}")
        hardware(path, fixtures, None if args.init_only else args.frames)
