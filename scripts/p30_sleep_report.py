"""Read a full monotonic dmesg capture. Flag stalls even on PM success."""
import argparse
from pathlib import Path
import re


def report(lines):
    start = None
    count = bad = 0
    for line in lines:
        match = re.search(r'\[\s*(\d+\.\d+)\]\s*(.*)', line)
        if not match:
            continue
        when, msg = float(match[1]), match[2]
        entry = re.search(r'PM: suspend entry \(([^)]+)\)', msg)
        if entry:
            if start is not None:
                print(f'{start:.3f} missing suspend exit')
                bad += 1
            start = when
            mode = entry[1]
            stopped, pending = set(), set()
            stalls = warnings = 0
            reload_seen = False
            continue
        if start is None:
            continue
        # The P30 guard manages CPU7 outside the kernel suspend interval.
        # Only check CPUs actually reported offline inside this interval.
        offline = re.search(r'psci: CPU(\d+) killed', msg)
        online = re.search(r'CPU(\d+): Booted secondary processor', msg)
        if offline:
            cpu = int(offline[1])
            stopped.add(cpu)
            pending.add(cpu)
        if online:
            pending.discard(int(online[1]))
        stalls += bool(re.search(r'rcu: .*detected (?:self-)?stalls?', msg))
        warnings += bool(re.search(r'WARNING:|BUG:|Oops:|PM: .*failed|EXT4-fs error|mmc0: .*error', msg, re.I))
        reload_seen |= 'PMIC watchdog resumed' in msg and 'reloaded' in msg
        if 'PM: suspend exit' in msg:
            count += 1
            missing = sorted(pending)
            bad += bool(stalls or warnings or not reload_seen or missing)
            print(f'{start:.3f} kernel_clock_delta={when-start:.3f}s stalls={stalls} '
                  f'warnings={warnings} watchdog_reload={reload_seen} mode={mode} '
                  f'cpu_offline={len(stopped)} missing_resume={missing}')
            start = None
    if start is not None:
        print(f'{start:.3f} missing suspend exit')
        bad += 1
    if not count:
        print('No complete suspend interval in capture')
    return int(not count or bad > 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    args = parser.parse_args()
    with args.log.open(encoding='utf-8', errors='replace') as stream:
        raise SystemExit(report(stream))
