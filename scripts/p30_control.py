"""Paired P30 serial controls. Example: python p30_control.py join 12 net."""
import os,sys,time,hashlib,getpass
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'scripts/vendor/serial-lib'))
import serial
from serial.tools.list_ports import comports
runtime=Path(os.environ.get('P30_RUNTIME_DIR',str(root/'out'/'runtime')))
runtime.mkdir(parents=True,exist_ok=True)
lockfile=runtime/'p30-serial.lock'
lockf=None
timeouts={'net':25,'status':15,'prev':15,'audio':15,'bt':20,'cpu':15,'batt':15,
          'log':15,'desk':10,'gfx':10,'gpu':10,'input':10,'time':10,'pstore':10}
def lock():
    global lockf
    deadline=time.time()+90
    lockf=open(lockfile,'a+b')
    if lockf.tell()==0:
        lockf.write(b'\0');lockf.flush()
    lockf.seek(0)
    if os.name=='nt':
        import msvcrt
        while True:
            try:
                lockf.seek(0)
                msvcrt.locking(lockf.fileno(),msvcrt.LK_NBLCK,1)
                return
            except OSError:
                if time.time()>deadline:sys.exit('serial lock timeout')
                time.sleep(.2)
    else:
        import fcntl
        fcntl.flock(lockf,fcntl.LOCK_EX)
def send(cmd,*args,timeout=10):
    with serial.Serial(port,115200,timeout=.25,write_timeout=5) as s:
        # Drop stale replies and wait for the console to go quiet before sending.
        quiet=time.time()+0.5
        while time.time()<quiet:
            if s.read(8192):quiet=time.time()+0.5
        s.reset_input_buffer()
        s.write(b'\n'.join([cmd.encode(),*args])+b'\n')
        data=bytearray()
        until=time.time()+timeout
        while time.time()<until:
            data+=s.read(8192)
            if b'P30_USB1_END' in data:break
        if b'P30_USB1_END' not in data:raise RuntimeError('missing response')
        return data.decode(errors='replace')
lock()
try:
    deadline=time.time()+60
    while time.time()<deadline:
        ps=[p.device for p in comports() if (p.vid,p.pid)==(0x1d6b,0x0104)]
        if len(ps)==1:break
        time.sleep(.3)
    else:sys.exit('No ACM')
    port=ps[0]
    from p30_sendfile import verify_console
    verify_console(port)
    key_path=Path(os.environ.get('P30_PAIRING_KEY',str(Path.home()/'.config'/'p30'/'paired-host.key')))
    key=key_path.read_bytes()
    if len(key)!=64:raise ValueError('Invalid pairing key')
    for c in sys.argv[1:]:
        if c=='join':
            if 'Teclast P30' not in send('info'):raise RuntimeError('wrong device')
            ssid=input('SSID: ').encode('utf8')
            secret=getpass.getpass('WPA2 passphrase: ').encode('utf8')
            if not 1<=len(ssid)<=32 or not 8<=len(secret)<=63:raise ValueError('invalid length')
            psk=hashlib.pbkdf2_hmac('sha1',secret,ssid,4096,32).hex().encode()
            print('started', 'JOIN_STARTED' in send(c,key,ssid.hex().encode(),psk))
        elif c in ('keep','finish'):print('accepted','ACCEPTED' in send(c,key))
        elif c.isdecimal():time.sleep(int(c))
        elif c.startswith('sh '):
            if len(c.splitlines()) != 1 or c != c.splitlines()[0]:raise ValueError('single line only')
            print(send('sh',key,c[3:].encode(),timeout=180))
        elif c=='audiotest':print(send('quiettest',key,timeout=12))
        elif c in ('shot','bench','gputest','vulkan'):sys.stdout.write(send(c,timeout=120))
        elif c in ('gfx','gpu','net','info','status','input','desk','log','time','batt','portal','pstore','prev','ime','delconn','audio','cpu','bt','gnss','display','blankoff','blankon','blmax','blmid'):
            print(send(c,timeout=timeouts.get(c,10)))
        else:sys.exit('unknown command: '+c)
finally:
    if lockf:lockf.close()
