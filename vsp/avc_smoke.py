"""P5Y6 AVC test. Run as python3 -u avc_smoke.py /tmp/smoke [--hd 30 | --fhd 30]."""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import ctypes as c
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import struct
import sys
import time


from vsp_io import Buffer, irq_count


def crop_fhd(mem, stride, lines):
    """Return visible 1920x1080 semiplanar data, skipping coded padding."""
    if stride == 1920:
        with memoryview(mem) as view:
            return b"".join((view[:1920 * 1080], view[stride * lines:stride * (lines + 540)]))
    def rows(base, height):
        return b"".join(mem[pos:pos + 1920]
                        for pos in range(base, base + stride * height, stride))
    return rows(0, 1080) + rows(stride * lines, 540)


def verify_and_write(video, frame, reference, number):
    begin = time.perf_counter_ns()
    if hashlib.sha256(frame).hexdigest() != reference:
        raise RuntimeError(f"NV12 mismatch on picture {number}")
    checked = time.perf_counter_ns()
    remaining = memoryview(frame)
    while remaining:
        sent = video.write(remaining)
        if not sent:
            raise RuntimeError("short video write")
        remaining = remaining[sent:]
    return checked - begin, time.perf_counter_ns() - checked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--init-only", action="store_true")
    parser.add_argument("--nv12-stdout", action="store_true",
                        help="pipe verified 720p or 1080p NV12 frames to a raw video player")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--color", type=int, choices=range(1, 9),
                       help="decode the first N color IDRs in one session")
    modes.add_argument("--inter", type=int, choices=range(2, 9),
                       help="decode one IDR followed by N-1 P frames")
    modes.add_argument("--hd", type=int, choices=range(1, 31),
                       help="decode the first N pictures of the 720p30 stream")
    modes.add_argument("--fhd", type=int, choices=range(1, 31),
                       help="decode the first N pictures of the 1080p30 stream")
    parser.add_argument("--trace", action="store_true", help="read MMIO during vendor polling")
    parser.add_argument("--cycles", type=int, choices=range(1, 31), default=1,
                        help="repeat a complete HD GOP in the same decoder with three picture slots")
    root = parser.parse_args()
    high_res = root.hd or root.fhd
    if root.cycles > 1 and high_res != 30:
        parser.error("--cycles requires --hd 30 or --fhd 30")
    video = None
    if root.nv12_stdout:
        if not high_res or root.init_only or root.trace or sys.stdout.isatty():
            parser.error("--nv12-stdout requires --hd or --fhd and a pipe or file, without tracing")
        # Keep native library diagnostics off the raw video pipe too.
        video = os.fdopen(os.dup(1), "wb", buffering=0)
        os.dup2(2, 1)
        # Let the kernel buffer a larger chunk between writer/reader wakeups.
        # Pipes can be capped by the caller's quota. Regular files need no tuning.
        try:
            if fcntl.fcntl(video, fcntl.F_GETPIPE_SZ) < 1 << 20:
                fcntl.fcntl(video, fcntl.F_SETPIPE_SZ, 1 << 20)
        except OSError:
            pass
        try:
            print(f"video_pipe_bytes={fcntl.fcntl(video, fcntl.F_GETPIPE_SZ)}")
        except OSError:
            print("video_pipe_bytes=unavailable")
    path = root.directory.resolve()
    so = path / "libomx_avcdec_hw_sprd.so"
    if hashlib.sha256(so.read_bytes()).hexdigest() != (
            "ff64a08ad1f7cf825cc51c98cd8ecfb1a0425708a118f490ca27afecc9935007"):
        raise ValueError("need P5Y6 AVC copy with 0xc000 mapping")
    prefix = next((name for name in ("hd", "fhd", "inter", "color") if getattr(root, name)), "pattern")
    stream = (path / f"{prefix}.h264").read_bytes()
    nals = re.split(b"\x00\x00\x00?\x01", stream)[1:]
    count = high_res or root.inter or root.color or 1
    width, height = (1920, 1080) if root.fhd else (1280, 720) if root.hd else (320, 256)
    pixels = width * height
    types = [7, 8, 5] * (8 if root.color else 1)
    if high_res or root.inter:
        types += [1] * (29 if high_res else 7)
    if (len(stream) > 8 << 20 or any(not n or len(n) + 260 > 1 << 20 for n in nals)
            or [n[0] & 31 for n in nals] != types):
        raise ValueError("unexpected NAL size or sequence")
    refs = (json.loads((path / f"{prefix}.json").read_text()) if prefix != "pattern" else
            [{"gray": (path / "pattern.sha256").read_text().strip()}])
    if high_res and len(refs) != 30:
        raise ValueError("expected 30 frame references")
    if root.cycles > 1:
        # Keep SPS/PPS and the decoder alive across IDR boundaries.
        nals += nals[2:] * (root.cycles - 1)
        types += types[2:] * (root.cycles - 1)
        refs *= root.cycles
        count *= root.cycles
    shim = c.CDLL(str(path / "libp30.so"))
    if root.trace:
        trace = c.CDLL(str(path / "libp30trace.so"), mode=os.RTLD_GLOBAL)
    lib = c.CDLL(str(so))
    if root.trace:
        if c.cast(lib.vsp_read_reg_poll, c.c_void_p).value == c.cast(
                trace.vsp_read_reg_poll, c.c_void_p).value:
            raise RuntimeError("trace could not resolve original vendor poller")
        trace.set_vendor_poll.argtypes = [c.c_void_p]
        trace.set_vendor_poll.restype = None
        trace.set_vendor_poll(lib.vsp_read_reg_poll)
    # H264DecInit consumes a 0x16a80-byte state and the remaining host memory.
    backing = mmap.mmap(-1, 2 << 20)
    internal = (c.c_uint64 * 5)(c.addressof(c.c_char.from_buffer(backing)), 0, len(backing))
    handle = (c.c_void_p * 16)()
    fmt, opts = (c.c_uint32 * 32)(), (c.c_uint32 * 32)()
    heap = os.open("/dev/dma_heap/system", os.O_RDWR | os.O_CLOEXEC)
    # FHD uses 61 MiB including the three reusable picture slots.
    # 4 MiB fits even a 2048-byte stride with 1088 coded lines.
    sizes = (1, 16, 32) if root.fhd else (1, 8, 16) if root.hd else (1, 2, count)
    bitstream, extra, mv = [Buffer(heap, n << 20) for n in sizes]
    frame_mib = 4 if root.fhd else 2 if root.hd else 1
    slots = min(count, 3) if high_res else count
    frames = [Buffer(heap, frame_mib << 20) for _ in range(slots)]
    buffers = [bitstream, *frames, extra, mv]
    mv_used = 0
    os.close(heap)

    holds = {frame.ptr: 0 for frame in frames}
    errors = []
    binds = 0

    @c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p)
    def bind(_, picture):
        nonlocal binds
        if picture not in holds:
            errors.append("unknown picture bind")
            return -1
        holds[picture] += 1
        binds += 1
        return 0

    @c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p)
    def unbind(_, picture):
        if not holds.get(picture):
            errors.append("unbalanced picture release")
            return -1
        holds[picture] -= 1
        return 0

    @c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_uint32)
    def alloc_extra(_, size):
        print(f"external memory request={size}")
        if not 0 < size <= len(extra.mem) or not extra.dev:
            return -1
        # H264DecMemInit selects the second 40-byte memory descriptor.
        desc = (c.c_uint64 * 10)()
        desc[5:8] = (extra.ptr, extra.dev, size)
        try:
            extra.sync(3)
            rc = lib.H264DecMemInit(handle, desc)
            extra.sync(7)
            return rc
        except Exception as exc:
            print(exc)
            return -1

    @c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_uint32, c.POINTER(c.c_uint64))
    def alloc_mv(_, size, out):
        nonlocal mv_used
        print(f"motion vector request={size}")
        if not 0 < size <= len(mv.mem) - mv_used or not mv.dev:
            return -1
        out[0] = mv.dev + mv_used
        mv_used += (size + 4095) & ~4095
        return 0

    handle[1] = c.addressof(handle)
    for i, fn in enumerate((bind, unbind, alloc_extra, alloc_mv), 2):
        handle[i] = c.cast(fn, c.c_void_p).value
    print("H264DecInit")
    rc = lib.H264DecInit(handle, internal, fmt, opts)
    if rc:
        raise RuntimeError(f"H264DecInit={rc}")
    writer = ThreadPoolExecutor(max_workers=1) if video else None
    pending = deque()
    hash_ns = pipe_ns = wait_ns = copy_ns = 0
    write_times = []

    def send_picture(data, reference, picture):
        if picture != send_picture.next_number:
            raise RuntimeError("earlier NV12 write failed")
        result = verify_and_write(video, data, reference, picture)
        send_picture.next_number += 1
        return result

    send_picture.next_number = 1

    def drain_one():
        nonlocal hash_ns, pipe_ns, wait_ns
        t = time.perf_counter_ns()
        checked, written = pending.popleft().result()
        wait_ns += time.perf_counter_ns() - t
        hash_ns += checked
        pipe_ns += written
        write_times.append(written)
    try:
        fd, ip = struct.unpack_from("<i8xi", backing, 8)
        print(f"VSP fd={fd} IP={ip}")
        if ip != 20 or os.readlink(f"/proc/self/fd/{fd}") != "/dev/sprd_vsp":
            raise RuntimeError("unexpected vendor context")
        if root.init_only:
            return
        # Map on the decoder's file description. Its release drops all IOVAs.
        for buf in buffers:
            buf.map_vsp(fd)
        layout = None
        geometry = None
        number = 0
        decode_ns = 0
        start = time.perf_counter_ns()
        for index, nal in enumerate(nals):
            frame = frames[number % slots]
            if errors or holds[frame.ptr] or (number >= slots and binds < number):
                raise RuntimeError(f"unsafe picture reuse at {number}: {errors}, binds={binds}")
            if types[index] in (7, 1) or (types[index] == 5 and types[index-1] != 8):
                # Poison each new slot once. Every reuse has a different
                # reference digest and must independently increment the IRQ.
                if number < slots:
                    frame.sync(2)
                    c.memset(frame.ptr, 0xa5, len(frame.mem))
                    frame.sync(6)
                before = irq_count()
            packet = b"\x00\x00\x00\x01" + nal
            bitstream.sync(2)
            # H264Dec_get_startcode_len appends this sentinel immediately
            # before DMA. Prepopulate it *before* cleaning cached memory.
            bitstream.mem[:len(packet)+256] = packet + b"\0\0\0\1" + bytes(252)
            bitstream.sync(6)
            inp, out = c.create_string_buffer(256), c.create_string_buffer(256)
            struct.pack_into("<QQI", inp, 0, bitstream.ptr, bitstream.dev, len(packet))
            # H264DecDecode copies +0xc4 to ctx+0x16a78. H264Dec_cfg_bsm
            # writes that bound minus consumed bytes to BSM_CFG0 at +0x8000.
            # Keep the capacity separate from +0x10 (logical NAL length).
            struct.pack_into("<I", inp, 0xc4, len(bitstream.mem))
            lib.H264Dec_SetCurRecPic(handle, c.c_void_p(frame.ptr), c.c_void_p(frame.dev),
                                     c.c_void_p(frame.ptr), number + 1, frame.fd)
            if not video:
                print(f"NAL={nal[0] & 31} length={len(packet)}")
            t0 = time.perf_counter_ns()
            rc = lib.H264DecDecode(handle, inp, out)
            decode_ns += time.perf_counter_ns() - t0
            used, = struct.unpack_from("<I", inp, 16)
            if not video or rc or used != len(packet):
                print(f"decode={rc} used={used} flags={out.raw[0x48:0x4b].hex()}")
            if rc or used != len(packet):
                raise RuntimeError("incomplete NAL decode")
            if types[index] not in (5, 1):
                continue
            after = irq_count()
            t0 = time.perf_counter_ns()
            frame.sync(1)
            try:
                if root.fhd:
                    # Lock the first verified stride and UV offset for the run.
                    if geometry is None:
                        for shape in ((1920, 1088), (1920, 1080), (2048, 1088), (2048, 1080)):
                            actual = crop_fhd(frame.mem, *shape)
                            if hashlib.sha256(actual).hexdigest() == refs[number]["nv12"]:
                                geometry = shape
                                print(f"NV12 stride={shape[0]} uv_offset={shape[0]*shape[1]}")
                                break
                        else:
                            raise RuntimeError("no 1080p NV12 stride/crop matches the reference")
                    else:
                        actual = crop_fhd(frame.mem, *geometry)
                else:
                    actual = frame.mem[:pixels*3//2]
            finally:
                frame.sync(5)
            copy_ns += time.perf_counter_ns() - t0
            if before is None or after is None or after <= before:
                raise RuntimeError("missing VSP IRQ")
            if video:
                layout = "nv12"
                # 'actual' owns a copy, independent of the DMA buffer.
                # Keep one write active and at most one verified-in-order task
                # queued. A single worker keeps the NV12 stream in picture order.
                if len(pending) == 2:
                    drain_one()
                pending.append(writer.submit(send_picture, actual, refs[number][layout], number+1))
            else:
                digest = hashlib.sha256(actual).hexdigest()
                matches = [name for name, sha in refs[number].items() if digest == sha]
                print(f"picture={number+1} irq={before}->{after} frame={digest} layout={matches}")
                if len(matches) != 1 or (layout and matches[0] != layout):
                    print("luma:", actual[:width:width//16].hex(), "chroma:", actual[pixels:pixels+16].hex())
                    raise RuntimeError("frame or format mismatch")
                layout = matches[0]
            number += 1
            if number == count:
                break
        while pending:
            drain_one()
        elapsed_ns = time.perf_counter_ns() - start
        print(f"pictures={number} decode_calls_ms={decode_ns/1e6:.2f} "
              f"verification_loop_ms={elapsed_ns/1e6:.2f} mv_bytes={mv_used}")
        if video:
            # The writer and decoder overlap. These durations are not additive.
            p95 = sorted(write_times)[(95 * number - 1) // 100]
            print(f"P30_WRITER frames={number} producer_fps={number*1e9/elapsed_ns:.2f} "
                  f"copy_sync_ms={copy_ns/1e6:.2f} hash_ms={hash_ns/1e6:.2f} "
                  f"pipe_ms={pipe_ns/1e6:.2f} write_p95_ms={p95/1e6:.2f} "
                  f"queue_wait_ms={wait_ns/1e6:.2f}")
    finally:
        rc = lib.H264DecRelease(handle)
        print("release", rc)
        for buf in buffers:
            buf.mem.close()
            os.close(buf.fd)
        if writer:
            writer.shutdown()
            video.close()
    if errors or any(holds.values()):
        raise RuntimeError(f"picture release mismatch: {errors}, {list(holds.values())}")
    print(f"slots={slots} binds={binds} held=0")
    if number != count:
        raise RuntimeError("incomplete picture sequence")
    if rc:
        raise RuntimeError(f"H264DecRelease={rc}")
    print(f"P30_AVC_{prefix.upper()}_PASS frames={count} layout={layout}" if prefix != "pattern" else
          "P30_AVC_FRAME_PASS")


if __name__ == "__main__":
    main()
