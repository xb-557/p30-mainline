"""Generate AVC test streams and FFmpeg references for the P5Y6 VSP."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--mp4", type=Path, help="import a trusted 30-frame single-GOP Baseline clip without re-encoding")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--color", action="store_true")
    modes.add_argument("--inter", action="store_true", help="one color IDR and seven P frames")
    modes.add_argument("--hd", action="store_true", help="720p30 IDR and 29 P frames")
    modes.add_argument("--fhd", action="store_true", help="1080p30 IDR and 29 P frames")
    args = parser.parse_args()
    root = args.directory
    root.mkdir(parents=True, exist_ok=True)
    ffmpeg = [args.ffmpeg, "-v", "error"]
    if args.mp4 and not (args.hd or args.fhd):
        parser.error("--mp4 requires --hd or --fhd")
    # Multiple luma levels, neutral chroma. NV12 and NV21 are equivalent here.
    w, h = (1920, 1080) if args.fhd else (1280, 720) if args.hd else (320, 256)
    high_res = args.hd or args.fhd
    y = bytes(32 + 56 * ((x // 64 + j // 64) % 4)
              for j in range(h) for x in range(w))
    raw = y + bytes([128]) * (w * h // 2)
    count = 30 if high_res else 8 if args.color or args.inter else 1
    if args.mp4:
        # Only for locally created fixtures. Never expose the vendor decoder
        # to arbitrary media through a desktop file association.
        p = subprocess.run([args.ffmpeg, "-hide_banner", "-nostdin", "-i", str(args.mp4),
                            "-map", "0:v:0", "-an", "-frames:v", "31", "-c:v", "copy",
                            "-bsf:v", "h264_mp4toannexb,filter_units=pass_types=7|8|5|1",
                            "-f", "h264", "-"], capture_output=True, check=True)
        metadata = p.stderr.decode(errors="replace").split("Output #")[0]
        info = next((s for s in metadata.splitlines() if "Video:" in s), "")
        if not all(s in info for s in ("h264 (Constrained Baseline)", "yuv420p",
                                       f" {w}x{h}", " 30 fps")):
            raise ValueError(f"unsupported clip: {info}")
        encoded = p.stdout
        units = re.split(br"\x00\x00\x00?\x01", encoded)[1:]
        if ([n[0] & 31 for n in units] != [7, 8, 5] + [1] * 29 or
                len(encoded) > 8 << 20 or any(len(n) + 260 > 1 << 20 for n in units)):
            raise ValueError("expected a single 30-frame GOP with one slice per frame")
    elif high_res:
        # Shift color bars by one macroblock per picture, forcing motion
        # compensation while keeping the test small enough for the serial link.
        def plane(values, step, rows, index):
            line = b"".join(bytes([v]) * (step * (w // 128)) for v in values)
            offset = index * step
            line = line[offset:] + line[:offset]
            if args.fhd:
                # Separate the top and bottom bands so a vertical offset
                # into repeated rows cannot silently pass the crop check.
                return line * (rows - step * 2) + line[::-1] * (step * 2)
            return line * rows
        raw = b"".join(
            plane([200, 176, 152, 128, 104, 80, 56, 32], 16, h, i) +
            plane([128, 44, 160, 76, 180, 96, 212, 128], 8, h // 2, i) +
            plane([128, 144, 44, 60, 196, 212, 112, 128], 8, h // 2, i)
            for i in range(count))
    elif count > 1:
        def pattern(i):
            u = bytes(48 + 32 * ((x // 16 + i) % 6)
                      for j in range(h // 2) for x in range(w // 2))
            v = bytes(208 - 32 * ((j // 16 + i) % 6)
                      for j in range(h // 2) for x in range(w // 2))
            shift = 16 * i * w
            return y[shift:] + y[:shift] + u + v
        raw = b"".join(pattern(i) for i in range(count))
    if not args.mp4:
        encoded = subprocess.check_output(ffmpeg + [
            "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", f"{w}x{h}",
            "-framerate", "30" if high_res else "25", "-i", "-",
            "-frames:v", str(count), "-c:v", "libx264", "-profile:v", "baseline",
            "-qp", "18", "-threads", "1", "-x264-params",
            "slices=1:keyint=30:scenecut=0:ref=1:bframes=0" if args.inter or high_res else "slices=1:keyint=1",
            "-bsf:v", "filter_units=pass_types=7|8|5|1", "-f", "h264", "-"], input=raw)
    ref = subprocess.check_output(ffmpeg + [
        "-f", "h264", "-i", "-", "-pix_fmt", "nv12", "-f", "rawvideo", "-"],
        input=encoded)
    if len(ref) != w * h * 3 // 2 * count:
        raise RuntimeError("invalid decoded frame size")
    if count > 1:
        size = w * h * 3 // 2
        refs = []
        for pos in range(0, len(ref), size):
            frame = ref[pos:pos+size]
            luma, uv = frame[:w*h], frame[w*h:]
            vu = bytearray(len(uv))
            vu[0::2], vu[1::2] = uv[1::2], uv[0::2]
            layouts = (frame, luma + vu, luma + uv[::2] + uv[1::2],
                       luma + uv[1::2] + uv[::2])
            refs.append({name: hashlib.sha256(data).hexdigest() for name, data in
                         zip(("nv12", "nv21", "yuv420p", "yv12"), layouts)})
        if len({d for row in refs for d in row.values()}) != 4 * count:
            raise RuntimeError("ambiguous frame or chroma order")
        prefix = "fhd" if args.fhd else "hd" if args.hd else "inter" if args.inter else "color"
        (root / f"{prefix}.h264").write_bytes(encoded)
        (root / f"{prefix}.json").write_text(json.dumps(refs, indent=2), "ascii")
        print(f"Color stream: {len(encoded)} bytes, {count} frames")
        return
    (root / "pattern.h264").write_bytes(encoded)
    (root / "pattern.sha256").write_text(hashlib.sha256(ref).hexdigest(), "ascii")
    print(f"IDR stream: {len(encoded)} bytes, software NV12: {hashlib.sha256(ref).hexdigest()}")


if __name__ == "__main__":
    main()
