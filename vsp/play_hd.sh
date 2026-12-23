#!/bin/bash
# Run on P30 as root from the prepared sample directory. Only mpv uses Wayland.
set -euo pipefail
user_id=$(id -u p30)
runtime=/run/user/$user_id
test -S "$runtime/wayland-0"
test "$(cat /proc/sys/kernel/tainted)" = 0
repeats=${1:-3}
[[ $repeats =~ ^([1-9]|[12][0-9]|30)$ ]] || exit 2
case ${2:-hd} in
    hd) mode=--hd; w=1280; h=720 ;;
    fhd) mode=--fhd; w=1920; h=1080 ;;
    *) exit 2 ;;
esac
frames=$((repeats * 30))
read -r start _ </proc/uptime
timeout -k 2 75 python3 -u avc_smoke.py . "$mode" 30 --cycles "$repeats" --nv12-stdout |
    runuser -u p30 -- env LC_ALL=C XDG_RUNTIME_DIR="$runtime" WAYLAND_DISPLAY=wayland-0 \
    timeout -k 2 75 mpv --no-config --no-audio --no-input-terminal \
    --framedrop=no --no-osc --no-border --geometry=640x360 --profile=fast --vo=gpu \
    --gpu-context=wayland --gpu-api=opengl --demuxer=rawvideo \
    --cache=no --cache-pause=no --demuxer-readahead-secs=0.15 \
    --demuxer-max-bytes=16MiB --demuxer-max-back-bytes=0 --msg-time \
    --demuxer-rawvideo-mp-format=nv12 --demuxer-rawvideo-fps=30 \
    --demuxer-rawvideo-w="$w" --demuxer-rawvideo-h="$h" \
    --term-status-msg='P30PTS ${=time-pos} ${frame-drop-count} ${decoder-frame-drop-count} ${speed}' - 2>&1 |
    python3 -c '
import os, re, sys, time
expected = int(sys.argv[1])
rows = []
pending = b""
while True:
    chunk = os.read(0, 16384)
    now = time.monotonic()
    parts = re.split(rb"[\r\n]", pending + chunk)
    pending = parts.pop() if chunk else b""
    for line in parts:
        if not line:
            continue
        if b"P30PTS " not in line:
            print(line.decode(errors="replace"), flush=True)
            continue
        m = re.search(rb"P30PTS ([\d.]+) (\d+) (\d+) ([\d.]+)", line)
        if m:
            stamp = re.search(rb"\[\s*([\d.]+)\]", line)
            pts, vo, dec, speed = map(float, m.groups())
            rows.append((float(stamp[1]) if stamp else None, now, pts, vo, dec, speed))
    if not chunk:
        break
if len(rows) < 2:
    raise SystemExit("mpv playback timing unavailable")
# Use the media clock, not the terminal estimated-frame-number counter.
# A status line can be skipped even when no video frame was dropped.
clock = 0 if all(r[0] is not None for r in rows) else 1
first, last = rows[0], rows[-1]
elapsed = last[clock] - first[clock]
media = last[2] - first[2]
if elapsed <= 0 or media <= 0 or first[2] > 0.2 or last[2] < expected / 30 - 0.2:
    raise SystemExit(f"mpv timing incomplete: first={first} last={last}")
vo = int(max(r[3] for r in rows))
dec = int(max(r[4] for r in rows))
print(f"P30_MPV clock={clock} samples={len(rows)} first_pts={first[2]:.3f} "
      f"last_pts={last[2]:.3f} measured_s={elapsed:.3f} media_s={media:.3f} "
      f"media_fps={30*media/elapsed:.3f} speed={last[5]} dropped={vo} decoder_dropped={dec}")
if vo or dec or any(r[5] != 1 for r in rows):
    raise SystemExit("mpv reported dropped frames or a speed override")
if not 0.97 <= media / elapsed <= 1.03:
    raise SystemExit("playback clock differs from real time by more than 3%")
' "$frames"
read -r end _ </proc/uptime
test "$(cat /proc/sys/kernel/tainted)" = 0
LC_ALL=C awk -v n="$frames" -v t0="$start" -v t1="$end" 'BEGIN {
    if (t1 <= t0) exit 1
    printf "P30_AVC_PIPE_PASS submitted=%d elapsed_ms=%.0f end_to_end_fps=%.3f\n", n, 1000*(t1-t0), n/(t1-t0)
}'
