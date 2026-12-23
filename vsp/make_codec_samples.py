"""Generate and verify P30 decoder fixtures with a local FFmpeg binary.

HEVC is one IDR and seven P pictures. VP8 and VP9 use four independent
key/P pairs: every inter frame can only reference one distinct prior image.
IVF offsets point at the compressed payload, excluding container headers.
HEVC offsets include Annex B start codes, with parameter sets in frame 0.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess

FILES = {"hevc": "hevc.h265", "vp8": "vp8.ivf", "vp9": "vp9.ivf"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def patterns(width, height, count):
    # Shift by a macroblock per picture; asymmetric rows help expose cropping.
    for i in range(count):
        for scale, colors in ((1, (200, 176, 140, 88, 40)),
                              (2, (50, 90, 135, 170, 200)),
                              (2, (180, 200, 70, 125, 55))):
            plane_w, plane_h = width // scale, height // scale
            base = b"".join(bytes([v]) * (64 // scale) for v in colors)
            line = (base * ((plane_w + len(base) - 1) // len(base)))[:plane_w]
            shift = (i * 16 // scale) % len(base)
            line = line[shift:] + line[:shift]
            tail = (32 // scale) % plane_h
            yield line * (plane_h - tail) + line[::-1] * tail


def ff(exe, args, data):
    return subprocess.run([exe, "-nostdin", "-v", "error", "-xerror", *args],
                          input=data, stdout=subprocess.PIPE, check=True).stdout


def encode(exe, codec, raw, width, height, count, fps):
    opts = ["-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{width}x{height}",
            "-framerate", str(fps), "-i", "-", "-frames:v", str(count), "-threads", "1"]
    if codec == "hevc":
        opts += ["-c:v", "libx265", "-profile:v", "main", "-x265-params",
                 "log-level=error:pools=none:frame-threads=1:wpp=0:slices=1:"
                 f"ref=1:bframes=0:keyint={count}:scenecut=0:qp=18:open-gop=0:info=0",
                 "-bsf:v", "filter_units=pass_types=32|33|34|19|20|1", "-f", "hevc"]
    else:
        opts += ["-c:v", "libvpx-vp9" if codec == "vp9" else "libvpx",
                 "-g", "2", "-keyint_min", "2", "-auto-alt-ref", "0",
                 "-lag-in-frames", "0", "-b:v", "1M", "-crf", "12", "-f", "ivf"]
    return ff(exe, opts + ["-"], raw)


def decode(exe, fmt, data):
    return ff(exe, ["-hwaccel", "none", "-threads", "1", "-f", fmt, "-i", "-",
                    "-fps_mode", "passthrough", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"], data)


def ranges(exe, codec, data, raw, width, height, count, fps):
    size = width * height * 3 // 2
    if codec == "hevc":
        units = list(re.finditer(rb"\x00\x00\x00?\x01", data))
        kinds = [(data[u.end()] >> 1) & 63 for u in units]
        if (not units or units[0].start() or
                kinds not in ([32, 33, 34, k] + [1] * (count - 1) for k in (19, 20))):
            raise ValueError(f"unexpected HEVC sequence {kinds}")
        # first_slice_segment_in_pic_flag=1, pps_id=0, slice_type=1 (P).
        if any(data[u.end() + 2] >> 3 != 0b11010 for u in units[4:]):
            raise ValueError("expected single-slice HEVC P pictures")
        offsets = [0] + [u.start() for u in units[4:]] + [len(data)]
        return [(a, b-a, i == 0) for i, (a, b) in enumerate(zip(offsets, offsets[1:]))]
    head = struct.unpack_from("<4sHH4sHHII", data)
    fourcc = b"VP90" if codec == "vp9" else b"VP80"
    if head != (b"DKIF", 0, 32, fourcc, width, height, fps, 1):
        raise ValueError(f"unexpected IVF header {head}")
    pos = 32
    frames = []
    for i in range(count):
        length, timestamp = struct.unpack_from("<IQ", data, pos)
        pos += 12
        if timestamp != i or not length or pos + length > len(data):
            raise ValueError("invalid IVF packet")
        first = data[pos]
        if codec == "vp8":
            key, visible = not (first & 1), bool(first & 16)
        else:
            if first >> 3 != 0b10000:
                raise ValueError("expected VP9 profile 0 without show_existing_frame")
            key, visible = not (first & 4), bool(first & 2)
        if key != (i % 2 == 0) or not visible:
            raise ValueError(f"unexpected {codec} frame {i}: {first:#x}")
        frames.append((pos, length, key))
        pos += length
        if key:
            start = frames[-1][0] - 12
        else:
            pair = data[:24] + struct.pack("<II", 2, 0) + data[start:pos]
            if decode(exe, "ivf", pair) != raw[(i-1)*size:(i+1)*size]:
                raise ValueError(f"{codec} pair depends on a previous GOP")
    if pos != len(data):
        raise ValueError("trailing IVF bytes")
    return frames


def references(raw, width, height, count):
    pixels = width * height
    size = pixels * 3 // 2
    if len(raw) != size * count:
        raise ValueError("unexpected frame count or size")
    result = []
    for i in range(count):
        frame = raw[i*size:(i+1)*size]
        y, u, v = frame[:pixels], frame[pixels:pixels+pixels//4], frame[pixels+pixels//4:]
        uv = bytearray(pixels // 2)
        uv[::2], uv[1::2] = u, v
        vu = bytearray(pixels // 2)
        vu[::2], vu[1::2] = v, u
        result.append(dict(nv12=sha(y+uv), nv21=sha(y+vu), yuv420p=sha(frame), yv12=sha(y+v+u)))
    if len({digest for item in result for digest in item.values()}) != count * 4:
        raise ValueError("ambiguous picture or chroma order")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    local = Path(__file__).resolve().parents[2] / "out/tmp/vsp-check/ffmpeg/imageio_ffmpeg/binaries"
    parser.add_argument("--ffmpeg", default=str(next(local.glob("ffmpeg-win-x86_64-*.exe"), "ffmpeg")))
    parser.add_argument("--width", type=int, default=320)
    parser.add_argument("--height", type=int, default=256)
    parser.add_argument("--frames", type=int, default=8)
    parser.add_argument("--fps", type=int, default=25)
    parser.add_argument("--codec", choices=["all", "hevc", "vp8", "vp9"], default="all")
    parser.add_argument("--verify", action="store_true", help="redecode existing fixtures without writing")
    args = parser.parse_args()
    if args.width < 64 or args.height < 64 or args.width % 2 or args.height % 2:
        parser.error("width and height must be even and at least 64")
    if args.frames < 2:
        parser.error("at least two frames are required")
    root = args.directory
    source = b"".join(patterns(args.width, args.height, args.frames))
    outputs = {}
    info = dict(width=args.width, height=args.height, fps=args.fps,
                count=args.frames, codecs={})
    for codec, name in FILES.items():
        if args.codec != "all" and args.codec != codec:
            continue
        data = (root/name).read_bytes() if args.verify else encode(
            args.ffmpeg, codec, source, args.width, args.height, args.frames, args.fps)
        fmt = "hevc" if codec == "hevc" else "ivf"
        raw = decode(args.ffmpeg, fmt, data)
        refs = references(raw, args.width, args.height, args.frames)
        frames = ranges(args.ffmpeg, codec, data, raw, args.width, args.height,
                        args.frames, args.fps)
        info["codecs"][codec] = dict(file=name, sha256=sha(data), frames=[
            dict(offset=a, length=n, key=k) for a, n, k in frames])
        outputs[name] = data
        outputs[codec+".json"] = (json.dumps(refs, indent=2)+"\n").encode()
        print(codec, len(data), "bytes", len(frames), "pictures", sha(data))
    outputs["matrix.json"] = (json.dumps(info, indent=2)+"\n").encode()
    if args.verify:
        for name, data in outputs.items():
            if (root/name).read_bytes() != data:
                raise ValueError(f"{name}: reference mismatch")
        print("P30_CODEC_MATRIX_PASS")
    else:
        root.mkdir(parents=True, exist_ok=True)
        for name, data in outputs.items():
            (root/name).write_bytes(data)


if __name__ == "__main__":
    main()
