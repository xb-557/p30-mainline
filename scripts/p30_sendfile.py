"""Push a local file to the P30 over the paired ACM console.

Usage: python p30_sendfile.py <local> <remote> [chunk_bytes]

The console accepts keyed commands; `sh` runs a single shell line and needs
the pairing key sent on the following line. Chunks carry device-reported
lengths and final SHA256 verification so a truncated serial line is retried from the last good offset.
The shared serial lock keeps this safe to run alongside p30_control.py.
"""
import base64, hashlib, os, shlex, sys, time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'scripts/vendor/serial-lib'))
import serial  # noqa: E402
from serial.tools.list_ports import comports  # noqa: E402

runtime = Path(os.environ.get('P30_RUNTIME_DIR', str(root / 'out' / 'runtime')))
runtime.mkdir(parents=True, exist_ok=True)
lockfile = runtime / 'p30-serial.lock'
lockf = None
END = b'P30_USB1_END'


def lock():
    global lockf
    deadline = time.time() + 90
    lockf = open(lockfile, 'a+b')
    if lockf.tell() == 0:
        lockf.write(b'\0')
        lockf.flush()
    lockf.seek(0)
    if os.name == 'nt':
        import msvcrt
        while True:
            try:
                lockf.seek(0)
                msvcrt.locking(lockf.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.time() > deadline:
                    sys.exit('serial lock timeout')
                time.sleep(.2)
    else:
        import fcntl
        fcntl.flock(lockf, fcntl.LOCK_EX)


def send(port, cmd, *args, timeout=15):
    with serial.Serial(port, 115200, timeout=.25, write_timeout=5) as s:
        quiet = time.time() + 0.5
        while time.time() < quiet:
            if s.read(8192):
                quiet = time.time() + 0.5
        s.reset_input_buffer()
        s.write(b'\n'.join([cmd.encode(), *args]) + b'\n')
        data = bytearray()
        deadline = time.time() + timeout
        while time.time() < deadline:
            data += s.read(8192)
            if END in data:
                break
        if END not in data:
            raise RuntimeError('missing response')
        return data.decode(errors='replace')


def verify_console(port):
    # Only retry discovery. Never replay a paired command on a stale ACM link.
    try:
        identity = send(port, 'info', timeout=5)
    except (RuntimeError, serial.SerialException):
        with serial.Serial(port, 115200, timeout=.25, write_timeout=5) as link:
            link.dtr = False
            time.sleep(1)
            link.dtr = True
            link.reset_input_buffer()
            link.write(b'\ninfo\ninfo\n')
            until = time.monotonic() + 6
            reply = bytearray()
            while time.monotonic() < until:
                reply += link.read(4096)
                if b'Teclast P30' in reply and reply.rstrip().endswith(END):
                    break
            identity = reply.decode(errors='replace')
    if 'Teclast P30' not in identity or 'P30_USB1_END' not in identity:
        raise RuntimeError('unexpected ACM interface')


def find_port():
    deadline = time.time() + 60
    while time.time() < deadline:
        ps = [p.device for p in comports() if (p.vid, p.pid) == (0x1d6b, 0x0104)]
        if len(ps) == 1:
            return ps[0]
        time.sleep(.3)
    sys.exit('No ACM')


def sh(port, key, line, timeout=30):
    return send(port, 'sh', key, line.encode(), timeout=timeout)


def main():
    local = Path(sys.argv[1])
    target = shlex.quote(sys.argv[2])
    chunk = int(sys.argv[3]) if len(sys.argv) > 3 else 2000
    if chunk <= 0:
        sys.exit('chunk must be positive')
    chunk = min(chunk, 2000)
    data = local.read_bytes()
    total = len(data)
    lock()
    try:
        port = find_port()
        verify_console(port)
        key_path = Path(os.environ.get(
            'P30_PAIRING_KEY', str(Path.home() / '.config' / 'p30' / 'paired-host.key')))
        key = key_path.read_bytes()
        if len(key) != 64:
            raise ValueError('Invalid pairing key')
        print(f'upload {local.name}: {total} bytes, chunk {chunk} -> {target}', flush=True)
        reply = sh(port, key, f'mktemp -- {target}.XXXXXXXX')
        tmp = reply.splitlines()[0]
        if not tmp.startswith(sys.argv[2] + '.') or len(tmp) != len(sys.argv[2]) + 9:
            sys.exit('failed to create staging file')
        remote = shlex.quote(tmp)
        pos = 0
        t0 = time.time()
        chunks = 0
        while pos < total:
            part = data[pos:pos + chunk]
            end = pos + len(part)
            b64 = base64.b64encode(part).decode()
            want = f'ACK {end}'
            line = f'echo {b64} | base64 -d >> {remote} && echo ACK $(wc -c < {remote})'
            ok = False
            for _ in range(3):
                try:
                    out = sh(port, key, line)
                except Exception as exc:  # noqa: BLE001
                    out = f'ERR {exc}'
                if want in out.splitlines():
                    ok = True
                    break
                print(f'  retry at {pos}: {out.strip()[-120:]}', flush=True)
                try:
                    sh(port, key, f'truncate -s {pos} {remote}')
                except Exception:  # noqa: BLE001
                    time.sleep(1)
            if not ok:
                sys.exit(f'chunk failed at offset {pos}')
            pos = end
            chunks += 1
            if chunks % 20 == 0 or pos >= total:
                el = max(time.time() - t0, .001)
                print(f'  {pos}/{total} ({pos * 100 / total:.1f}%) {pos / el:.0f} B/s', flush=True)
        digest = hashlib.sha256(data).hexdigest()
        reply = sh(port, key, f'test "$(sha256sum < {remote} | cut -d " " -f1)" = {digest} && mv -fT -- {remote} {target} && echo VERIFIED', timeout=120)
        if 'VERIFIED' not in reply.splitlines():
            sys.exit(f'upload verification or install failed: {remote}')
        print(f'{digest}  {target}')
    finally:
        if lockf:
            lockf.close()


if __name__ == '__main__':
    main()
