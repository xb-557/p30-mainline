"""P5Y6 VP8 IP20 probe for locally generated IVF fixtures."""
import argparse
import ctypes as c
import hashlib
import json
import mmap
import os
from pathlib import Path
import struct


LIB = "libomx_vpxdec_hw_sprd.so"
HASHES = {
    LIB: "c4c90af7e715d3010287eb5adf9c8c490d3fcde61a5c757c15d9317c8d8bb424",
    "libp30.so": "420a603c6c3edb3d847dc332597629b5ffc2604b40a86f765690bbe728343c55",
}
LAYOUTS = ("nv12", "nv21", "yuv420p", "yv12")
EXTRA_SIZE = 0xa8740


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
    entry = matrix["codecs"]["vp8"]
    width, height, count = matrix["width"], matrix["height"], matrix["count"]
    if (entry["file"] != "vp8.ivf" or width < 64 or height < 64 or
            width % 2 or height % 2 or count < 2):
        raise ValueError("invalid VP8 fixture metadata")
    stream = (path / entry["file"]).read_bytes()
    if len(stream) < 32 or sha256(stream) != entry["sha256"]:
        raise ValueError("VP8 stream does not match matrix.json")
    if struct.unpack_from("<4sHH4sHHII", stream) != (
            b"DKIF", 0, 32, b"VP80", width, height, matrix["fps"], 1):
        raise ValueError("unexpected VP8 IVF header")
    frames = entry["frames"]
    if len(frames) != count:
        raise ValueError("VP8 frame count mismatch")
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
            raise ValueError(f"invalid VP8 IVF packet {index}")
        payload = stream[start:end]
        first = payload[0]
        if (bool(first & 1) == bool(item["key"]) or
                not bool(first & 0x10) or bool(item["key"]) != (index % 2 == 0)):
            raise ValueError(f"unexpected VP8 frame tag {index}")
        payloads.append(payload)
        pos = end
    if pos != len(stream):
        raise ValueError("trailing IVF bytes")
    refs = json.loads((path / "vp8.json").read_text())
    if len(refs) != count:
        raise ValueError("VP8 reference count mismatch")
    digests = set()
    for row in refs:
        if set(row) != set(LAYOUTS):
            raise ValueError("unexpected VP8 reference layouts")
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


def hardware(path, fixtures, count):
    import fcntl
    from vsp_io import Buffer, irq_count

    width, height = fixtures["width"], fixtures["height"]
    refs = fixtures["refs"]
    payloads = fixtures["payloads"]

    if os.uname().machine != "aarch64" or mmap.PAGESIZE != 4096:
        raise RuntimeError("requires ARM64 Linux with 4 KiB pages")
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
    lib.VP8DecInit.argtypes = [ptr] * 5
    lib.VP8DecInit.restype = c.c_int
    lib.VP8DecMemInit.argtypes = [ptr, ptr]
    lib.VP8DecMemInit.restype = c.c_int
    lib.VP8DecSetCurRecPic.argtypes = [ptr, ptr, ptr, ptr, u32]
    lib.VP8DecSetCurRecPic.restype = None
    lib.VP8DecDecode.argtypes = [ptr] * 3
    lib.VP8DecDecode.restype = c.c_int
    lib.VP8DecReleaseRefBuffers.argtypes = [ptr]
    lib.VP8DecReleaseRefBuffers.restype = None
    lib.VP8DecRelease.argtypes = [ptr]
    lib.VP8DecRelease.restype = c.c_int

    backing = mmap.mmap(-1, 1 << 20)
    address = c.addressof(c.c_char.from_buffer(backing))
    internal = (c.c_uint64 * 5)(address, 0, len(backing))
    handle = (ptr * 16)()
    config = (u32 * 16)()
    options = (u32 * 16)()
    extra_options = (u32 * 16)()
    handle_address = c.addressof(handle)
    handle[1] = handle_address

    buffers = []
    errors = []
    holds = {}
    known_tokens = set()
    alloc_requests = []
    counts = {"bind": 0, "unbind": 0}

    @c.CFUNCTYPE(c.c_int, ptr, ptr, u32)
    def bind(opaque, token, reserved):
        if (opaque or 0) != handle_address or reserved:
            errors.append("invalid VP8 bind callback arguments")
            return -1
        token = token or 0
        if token not in known_tokens:
            errors.append(f"unknown VP8 bind token {token:#x}")
        holds[token] = holds.get(token, 0) + 1
        counts["bind"] += 1
        print(f"bind token={token:#x} refs={holds[token]}")
        return 0

    @c.CFUNCTYPE(c.c_int, ptr, ptr, u32)
    def unbind(opaque, token, reserved):
        if (opaque or 0) != handle_address or reserved:
            errors.append("invalid VP8 unbind callback arguments")
            return -1
        token = token or 0
        if holds.get(token, 0) <= 0:
            errors.append(f"unbalanced VP8 unbind token {token:#x}")
            return -1
        holds[token] -= 1
        counts["unbind"] += 1
        print(f"unbind token={token:#x} refs={holds[token]}")
        return 0

    @c.CFUNCTYPE(c.c_int, ptr, u32)
    def alloc_extra(opaque, size):
        if (opaque or 0) != handle_address:
            errors.append("invalid VP8 alloc_extra callback arguments")
            return -1
        print(f"VP8 extra={size}")
        alloc_requests.append(size)
        if size != EXTRA_SIZE or not 0 < size <= allocated_arena[0]:
            errors.append(f"invalid VP8 extra request {size}")
            return -1
        return 0

    allocated_arena = [0]
    for index, callback in enumerate((bind, unbind, alloc_extra), 2):
        handle[index] = c.cast(callback, ptr).value

    release_rc = None
    fd = -1
    initialized = False
    try:
        print("VP8DecInit")
        rc = lib.VP8DecInit(handle, internal, config, options, extra_options)
        base, fd, ip = struct.unpack_from("<Qi8xi", backing)
        print(f"init={rc} fd={fd} ip={ip} base={base:#x}")
        if (rc or handle[0] != address or fd < 1 or ip != 20 or not base or
                struct.unpack_from("<Q", backing, 0x78)[0] != handle_address or
                os.readlink(f"/proc/self/fd/{fd}") != "/dev/sprd_vsp"):
            raise RuntimeError("invalid VP8 decoder context")
        initialized = True
        arena0_host, arena0_iova = struct.unpack_from("<QQ", backing, 0x4188)
        arena0_used, arena0_size = struct.unpack_from("<II", backing, 0x4180)
        arena0_buffer = struct.unpack_from("<Q", backing, 0x41b0)[0]
        expected_size = len(backing) - 0x41d0
        if (arena0_host != address + 0x41d0 or arena0_iova != 0x41d0 or
                arena0_size != expected_size or arena0_used < 12 or
                not arena0_host <= arena0_buffer < arena0_host + arena0_size):
            raise RuntimeError(
                f"invalid VP8 internal host arena: host={arena0_host:#x} "
                f"iova={arena0_iova:#x} used={arena0_used} "
                f"size={arena0_size} buffer={arena0_buffer:#x}")
        with open("/dev/dma_heap/system", "r+b", buffering=0) as heap:
            arena = Buffer(heap.fileno(), 4 << 20)
            buffers.append(arena)
            arena.map_vsp(fd)
            allocated_arena[0] = len(arena.mem)
            arena.sync(3)
            desc = (c.c_uint64 * 10)()
            desc[5:8] = (arena.ptr, arena.dev, len(arena.mem))
            try:
                rc = lib.VP8DecMemInit(handle, desc)
            finally:
                arena.sync(7)
            print(f"mem_init={rc}")
            if rc:
                raise RuntimeError(f"VP8DecMemInit={rc}")
            used, size, host, iova = struct.unpack_from(
                "<IIQQ", backing, 0x4198)
            if (used or size != len(arena.mem) or host != arena.ptr or
                    iova != arena.dev):
                raise RuntimeError("invalid VP8 external arena state")
            if count is not None:
                stream = Buffer(heap.fileno(), 64 << 10)
                buffers.append(stream)
                stream.map_vsp(fd)
                pictures = []
                for _ in range(count):
                    picture = Buffer(heap.fileno(), 1 << 20)
                    buffers.append(picture)
                    picture.map_vsp(fd)
                    pictures.append(picture)
                known_tokens.update(picture.ptr for picture in pictures)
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
                lib.VP8DecSetCurRecPic(handle, picture.ptr, picture.dev,
                                       picture.ptr, index + 1)
                inp = c.create_string_buffer(256)
                out = c.create_string_buffer(256)
                struct.pack_into("<QQI", inp, 0, stream.ptr, stream.dev,
                                 len(payload))
                before = irq_count()
                rc = lib.VP8DecDecode(handle, inp, out)
                if rc == -10:
                    new_w, new_h = struct.unpack_from("<II", backing, 0x30b0)
                    ready, = struct.unpack_from("<I", backing, 0x40e8)
                    print(f"decode=-10 size={new_w}x{new_h} "
                          f"ready={ready}; retry same frame once")
                    if (new_w, new_h) != (width, height) or ready:
                        raise RuntimeError(
                            "unexpected VP8 resolution-change state")
                    rc = lib.VP8DecDecode(handle, inp, out)
                after = irq_count()
                show, = struct.unpack_from("<I", out, 0x28)
                out_w, out_h = struct.unpack_from("<II", out, 0x18)
                out_flags = out[0x3c]
                token, = struct.unpack_from("<Q", out, 0x30)
                out_y, out_uv = struct.unpack_from("<QQ", out, 0)
                out_id, = struct.unpack_from("<I", out, 0x40)
                status, = struct.unpack_from("<I", backing, 0x10)
                print(f"frame={index} key={index % 2 == 0} len={len(payload)}")
                print(f"decode={rc} irq={before}->{after} show={show} "
                      f"size={out_w}x{out_h} flags={out_flags} id={out_id} "
                      f"token={token:#x} y={out_y:#x} uv={out_uv:#x} "
                      f"status={status:#x}")
                if (rc or errors or not show or
                        (out_w, out_h) != (align(width, 16),
                                           align(height, 16)) or
                        token != picture.ptr or out_y != picture.ptr or
                        not (picture.ptr <= out_uv <
                             picture.ptr + len(picture.mem)) or
                        out_id != index + 1 or
                        before is None or after is None or after <= before):
                    raise RuntimeError("VP8 decode or descriptor mismatch")
                if index == 0:
                    frame_buf, = struct.unpack_from("<Q", backing, 0x30c8)
                    if not (arena.ptr <= frame_buf < arena.ptr + len(arena.mem)):
                        raise RuntimeError("VP8 work buffer is outside arena1")
                    print(f"work_buffer={frame_buf:#x} arena={arena.dev:#x}")
                picture.sync(1)
                try:
                    if geometry is None:
                        matches, tried = find_layout(
                            picture.mem, width, height, refs[index])
                        layouts = {name for _, name, _ in matches}
                        if len(layouts) != 1:
                            raise RuntimeError(
                                f"no unique VP8 layout match "
                                f"({sorted(layouts)} in {tried} tries)")
                        layout = layouts.pop()
                        preferred = "semi" if layout in ("nv12", "nv21") else "planar"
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
                                f"VP8 frame {index} layout mismatch: {hits}")
                finally:
                    picture.sync(5)
                print(f"picture={index + 1} digest={digest} layout=[{layout}]")
            lib.VP8DecReleaseRefBuffers(handle)
            print(f"refs bind={counts['bind']} unbind={counts['unbind']} "
                  f"held={sum(holds.values())}")
            if (alloc_requests != [EXTRA_SIZE] or
                    sum(holds.values()) or
                    counts["bind"] != counts["unbind"]):
                errors.append("VP8 callback accounting mismatch")
    finally:
        if initialized:
            release_rc = lib.VP8DecRelease(handle)
            fd_closed = not os.path.exists(f"/proc/self/fd/{fd}")
            print(f"release={release_rc} held={sum(holds.values())} "
                  f"bind={counts['bind']} unbind={counts['unbind']}")
        else:
            fd_closed = True
        for buf in buffers:
            buf.mem.close()
            os.close(buf.fd)
        backing.close()
    if errors or any(holds.values()) or release_rc or not fd_closed:
        raise RuntimeError(f"VP8 cleanup failed: {errors}")
    if count is None:
        print("P30_VP8_INIT_PASS")
    else:
        print(f"P30_VP8_FRAME_PASS frames={count} layout={layout}")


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
        print("P30_VP8_INPUTS_PASS")
    else:
        if args.frames is not None and not 1 <= args.frames <= fixtures["count"]:
            parser.error(f"--frames must be between 1 and {fixtures['count']}")
        hardware(path, fixtures, None if args.init_only else args.frames)
