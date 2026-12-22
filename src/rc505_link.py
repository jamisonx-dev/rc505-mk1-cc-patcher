"""How the tools reach the RC-505: two interchangeable links with the same four jobs.

  PcLink   the RC-505's USB cable is in THIS Windows PC. MIDI through Windows' own MIDI API (winmm, no extra modules);
           the update drive is found by its volume label RC505_UPD.
  PiLink   the RC-505 is plugged into a Raspberry Pi reached over ssh (set up as in raspberry-pi/README.md). MIDI from a small sender on the
           Pi straight into "RC-505 MIDI 2"; the update drive is handled by ~/rc505_fw/rc505_updater_copy.sh on the Pi.

Jobs:  status() -> text        send_cc(cc, value)        stage(build_dir, say) -> name or ''
       copy_to_unit(build_dir or 'stock', staged_name, say, stock_bytes) -> True / False
Neither link ever starts the firmware write: that is the WRITE button on the unit.
Status: PiLink was used for every real flash and test so far. PcLink's code paths were run on a PC with no RC-505
attached (device listing, drive scan); a real unit on a Windows PC has NOT been tried.
"""
import ctypes
import hashlib
import os
import subprocess
import sys
import threading
import time

import rc505_env as env

UPD_LABEL = 'RC505_UPD'
NO_WINDOW = 0x08000000 if os.name == 'nt' else 0          # CREATE_NO_WINDOW: no console flashes from a windowed program


class LinkError(Exception):
    pass


# ---- this PC -------------------------------------------------------------------------------------------------------------------------
class _MIDIOUTCAPS(ctypes.Structure):
    _fields_ = [('wMid', ctypes.c_ushort), ('wPid', ctypes.c_ushort), ('vDriverVersion', ctypes.c_uint),
                ('szPname', ctypes.c_wchar * 32), ('wTechnology', ctypes.c_ushort), ('wVoices', ctypes.c_ushort),
                ('wNotes', ctypes.c_ushort), ('wChannelMask', ctypes.c_ushort), ('dwSupport', ctypes.c_uint)]


def pc_midi_outs():
    if os.name != 'nt':
        return []
    winmm = ctypes.windll.winmm
    out = []
    for i in range(winmm.midiOutGetNumDevs()):
        caps = _MIDIOUTCAPS()
        if winmm.midiOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            out.append(caps.szPname)
    return out


def pc_find_drive(label=UPD_LABEL):
    """-> 'E:\\\\' of the volume with that label, or ''."""
    if os.name != 'nt':
        return ''
    k32 = ctypes.windll.kernel32
    k32.SetErrorMode(1)                                    # no "insert a disk" boxes for empty card readers
    mask = k32.GetLogicalDrives()
    for i in range(26):
        if not mask >> i & 1:
            continue
        root = '%s:\\' % chr(65 + i)
        if k32.GetDriveTypeW(root) not in (2, 3):          # removable or fixed
            continue
        name = ctypes.create_unicode_buffer(64)
        if k32.GetVolumeInformationW(root, name, 64, None, None, None, None, 0) and name.value.strip().upper() == label:
            return root
    return ''


class PcLink:
    kind = 'pc'

    def __init__(self, midi_out=''):
        self.want = midi_out
        self.handle = None
        self.opened = ''
        self.lock = threading.Lock()

    def pick(self):
        outs = pc_midi_outs()
        if self.want in outs:
            return outs.index(self.want), self.want
        hits = [n for n in outs if 'RC-505' in n.upper().replace('RC505', 'RC-505')]
        if not hits:
            raise LinkError('No RC-505 MIDI port on this PC (unit off, not plugged in, in storage / updater mode, or the Roland driver is missing).')
        return outs.index(hits[0]), hits[0]

    def status(self):
        try:
            return 'RC-505 found on this PC: MIDI port "%s"' % self.pick()[1]
        except LinkError as e:
            return str(e)

    def send_cc(self, cc, value):
        with self.lock:
            winmm = ctypes.windll.winmm
            if self.handle is None:
                idx, name = self.pick()
                h = ctypes.c_void_p()
                if winmm.midiOutOpen(ctypes.byref(h), idx, None, None, 0) != 0:
                    raise LinkError('Windows would not open "%s" (is another program holding it?)' % name)
                self.handle, self.opened = h, name
            if winmm.midiOutShortMsg(self.handle, 0xB0 | (cc & 127) << 8 | (value & 127) << 16) != 0:
                self.close()
                raise LinkError('sending to "%s" failed (unit unplugged?)' % self.opened)

    def close(self):
        if self.handle is not None:
            ctypes.windll.winmm.midiOutClose(self.handle)
            self.handle = None

    def stage(self, build_dir, say):
        return 'this PC'

    def copy_to_unit(self, build_dir, staged, say, stock_bytes=None):
        say('Looking for the RC-505 update drive (%s) for up to 3 minutes ...' % UPD_LABEL)
        root = ''
        for _ in range(180):
            root = pc_find_drive()
            if root:
                break
            time.sleep(1)
        if not root:
            say('Not found. Is the unit in UPDATER mode with its USB cable in this PC?')
            return False
        say('found drive %s' % root)
        files = {'ROMINFO.TXT': env.ROMINFO,
                 'RC505PRG.BIN': stock_bytes if build_dir == 'stock' else open(os.path.join(build_dir, 'RC505PRG.BIN'), 'rb').read()}
        for name, data in files.items():
            with open(os.path.join(root, name), 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        ok = True
        for name, data in files.items():
            back = open(os.path.join(root, name), 'rb').read()
            same = back == data
            say('%s  %s  %s' % ('same     ' if same else 'DIFFERENT', hashlib.md5(back).hexdigest(), name))
            ok = ok and same
        if ok:
            say('COPY VERIFIED (read back through Windows).')
            say('Now eject drive %s in Windows ("Safely remove"), then unplug the USB cable from the RC-505.' % root[:2])
        else:
            say('COPY NOT VERIFIED - do not press WRITE.')
        return ok


# ---- a Raspberry Pi over ssh ---------------------------------------------------------------------------------------------------------
# Runs on the Pi: "cc value" lines in -> CCs into the RC-505's second USB MIDI port. No single quotes (it travels inside them).
PI_SENDER = """import sys
import mido
n=[x for x in mido.get_output_names() if "RC-505" in x and "MIDI 2" in x]
if not n:
 print("ERR the RC-505 MIDI port is not there (unit off, or in storage / updater mode)",flush=True)
 sys.exit(1)
o=mido.open_output(n[0])
print("OPEN",n[0],flush=True)
for l in sys.stdin:
 a=l.split()
 if len(a)==2: o.send(mido.Message("control_change",channel=0,control=int(a[0]),value=int(a[1])))
"""
assert "'" not in PI_SENDER


class PiLink:
    kind = 'pi'
    FW = 'rc505_fw'                                        # folder under the Pi user's home

    def __init__(self, host):
        self.host = host
        self.ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', '-o', 'ServerAliveInterval=10',
                    '-o', 'ServerAliveCountMax=3', host]
        self.proc = None
        self.note = ''
        self.lock = threading.Lock()

    def run(self, say, args, timeout):
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
        for line in (p.stdout + p.stderr).strip().splitlines():
            say('  ' + line)
        return p.returncode == 0, p.stdout

    def status(self):
        try:
            p = subprocess.run(self.ssh + ['amidi -l | grep -c RC-505; lsblk -nrpo LABEL | grep -c %s' % UPD_LABEL],
                               capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 'Cannot reach %s: %s' % (self.host, e)
        nums = p.stdout.split()
        if len(nums) < 2:
            return 'Cannot reach %s: %s' % (self.host, (p.stderr.strip().splitlines() or ['no answer'])[-1])
        if nums[1] != '0':
            return 'Pi reached: the RC-505 is in UPDATER mode (update drive present).'
        return 'Pi reached: RC-505 MIDI ports present.' if nums[0] != '0' else 'Pi reached, but no RC-505 on it (unit off or in storage mode).'

    def _watch(self, proc):
        for line in proc.stdout:
            line = line.strip()
            self.note = '' if line.startswith('OPEN') else line[4:] if line.startswith('ERR ') else line

    def send_cc(self, cc, value):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                if self.proc is not None and self.note:
                    note, self.note, self.proc = self.note, '', None
                    raise LinkError(note)
                self.proc = subprocess.Popen(self.ssh + ["python3 -u -c '%s'" % PI_SENDER], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=NO_WINDOW)
                threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()
            try:
                self.proc.stdin.write('%d %d\n' % (cc, value))
                self.proc.stdin.flush()
            except OSError as e:
                self.proc = None
                raise LinkError('lost the connection to the Pi: %s' % e)

    def close(self):
        if self.proc is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            self.proc = None

    def stage(self, build_dir, say):
        md5 = hashlib.md5(open(os.path.join(build_dir, 'RC505PRG.BIN'), 'rb').read()).hexdigest()
        name = 'cclayer_%s_%s' % (time.strftime('%Y%m%d'), md5[:6])
        say('copying to the Pi: ~/%s/%s' % (self.FW, name))
        ok, _ = self.run(say, self.ssh + ['mkdir -p ~/%s/%s' % (self.FW, name)], 30)
        if not ok:
            say('Could not reach the Pi.')
            return ''
        files = [os.path.join(build_dir, f) for f in ('RC505PRG.BIN', 'ROMINFO.TXT', 'manifest.json', 'cc_map.json')]
        ok, _ = self.run(say, ['scp', '-o', 'BatchMode=yes'] + files + ['%s:%s/%s/' % (self.host, self.FW, name)], 120)
        if not ok:
            return ''
        ok, out = self.run(say, self.ssh + ['md5sum ~/%s/%s/RC505PRG.BIN' % (self.FW, name)], 30)
        if not ok or md5 not in out:
            say('The copy on the Pi does not match the file here.')
            return ''
        say('On the Pi and identical (md5 %s).' % md5)
        return name

    def copy_to_unit(self, build_dir, staged, say, stock_bytes=None):
        name = 'stock_v201' if build_dir == 'stock' else staged
        if not name:
            say('Send the build to the Pi first.')
            return False
        self.close()                                       # the MIDI port goes away in updater mode
        say('Waiting up to 3 minutes for the RC-505 in UPDATER mode (drive %s on the Pi) ...' % UPD_LABEL)
        ok, out = self.run(say, self.ssh + ['~/%s/rc505_updater_copy.sh ~/%s/%s' % (self.FW, self.FW, name)], 260)
        return ok and 'COPY VERIFIED' in out


def make(settings):
    if settings.get('link') == 'pi':
        return PiLink(settings.get('pi_host') or 'pi@raspberrypi.local')
    return PcLink(settings.get('midi_out') or '')
