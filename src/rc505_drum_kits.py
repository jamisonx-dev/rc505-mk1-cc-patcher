"""RC-505 Drum Kits: put your own sounds on the unit's rhythm section.   "RC-505 Drum Kits.exe"  or  py rc505_drum_kits.py

Needs the drum kit firmware on the unit (RC-505 CC Config, Build tab, "Drum kits"). A small local server
(http://127.0.0.1:5506, this computer only) plus its page (kit_tool.html), opened in its own window.
Kits live in the "drum kits" folder next to the program: one folder per kit, the sounds stored ALREADY CONVERTED (mono
16-bit 44.1 kHz, trimmed) as <role>.wav; the file you dropped is kept in <kit>/originals/. kits.json holds the kit order
(= the kit CC's value) and which memory uses which kit. Build writes "drum kits/KITS.BIN" (the format in rc505_kits.py);
it goes onto the unit's card as ROLAND/KITS.BIN over USB storage mode. The unit loads it when it leaves storage mode and at
power-on. The program ends by itself a little after its window is closed.
"""
import json
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rc505_env as env
import rc505_kits as bk
import rc505_repack as rp

PORT = 5506
URL = 'http://127.0.0.1:%d' % PORT
KITS = (sys.argv[sys.argv.index('--kits') + 1] if '--kits' in sys.argv     # --kits DIR: a different kits folder
        else os.path.join(env.DATA, 'drum kits'))
ORDER = os.path.join(KITS, 'kits.json')
OUT = os.path.join(KITS, 'KITS.BIN')
CARD = 'BOSS_RC-505'                                    # the volume label of the unit's card in storage mode
IDLE_EXIT = 40
ROOM = bk.POOL - bk.KR                                  # bytes of RAM the card file may fill
last_ping = [time.time()]
lock = threading.Lock()

# the slots shown, in order: (role file name, label, stock waves it fills, GM note the patterns use)
SLOTS = [
    ('kick', 'Kick', (0, 1, 2), 36), ('snare_hard', 'Snare (hard)', (3, 4), 38), ('snare_soft', 'Snare (soft)', (5,), 38),
    ('side_stick', 'Side stick', (6,), 37), ('clap', 'Clap', (7, 8), 39), ('closed_hat', 'Closed hi-hat', (9,), 42),
    ('open_hat', 'Open hi-hat', (10,), 46), ('pedal_hat', 'Pedal hi-hat', (11,), 44),
    ('open_hi_conga', 'Open hi conga', (12,), 63), ('low_conga', 'Low conga', (13,), 64),
    ('mute_hi_conga_hard', 'Mute hi conga (hard)', (14,), 62), ('mute_hi_conga_soft', 'Mute hi conga (soft)', (15,), 62),
    ('maracas', 'Maracas', (16,), 70), ('claves', 'Claves', (17,), 75), ('sticks', 'Sticks', (18,), 31),
    ('cowbell', 'Cowbell', (19,), 56), ('metronome_bell', 'Metronome bell', (20,), 34),
    ('metronome_click', 'Metronome click', (21,), 33),
]
ROLE = {s[0]: s for s in SLOTS}
# file-name words -> role, for "drop a folder" (first match wins; checked in this order)
GUESS = [
    ('metronome_click', r'metro\w*.*click|click'), ('metronome_bell', r'metro\w*.*bell|metro'),
    ('mute_hi_conga_soft', r'mute.*conga.*soft|conga.*mute.*soft'), ('mute_hi_conga_hard', r'mute.*conga|conga.*mute'),
    ('low_conga', r'lo\w*.*conga|conga.*lo|tumba'), ('open_hi_conga', r'conga'),
    ('open_hat', r'open.*h\w*h\w*t|o\.?hh?|ohh|open.*hat|hat.*open'),
    ('pedal_hat', r'pedal|foot.*hat|phh'), ('closed_hat', r'closed|c\.?hh?|chh|hi\W?hat|hihat|\bhh\b|\bhat'),
    ('snare_soft', r'snare.*(soft|ghost|lo\w*)|(soft|ghost).*snare|\bsd\b.*soft'),
    ('snare_hard', r'snare|\bsd\b|\bsn\b'), ('side_stick', r'side|rim|cross'), ('clap', r'clap|\bcp\b|\bhc\b'),
    ('kick', r'kick|\bbd\b|bass\W?drum|\bkik\b|\bkck\b'), ('maracas', r'marac|shak|\bma\b'), ('claves', r'clave|\bcl\b'),
    ('sticks', r'stick'), ('cowbell', r'cow\W?bell|\bcb\b|bell'),
]


# ---------------------------------------------------------------- sound conversion
def resample(x, up, down):
    """Polyphase resampling by up / down with a Kaiser-windowed low-pass (the same filter as scipy.signal.resample_poly)."""
    g = math.gcd(up, down)
    up, down = up // g, down // g
    if up == down:
        return x.copy()
    top = max(up, down)
    half = 10 * top
    m = np.arange(-half, half + 1)
    h = np.sinc(m / top) / top * np.kaiser(2 * half + 1, 5.0)
    h *= up / h.sum()
    n = -(-len(x) * up // down)
    taps = 2 * half // up + 1
    hp = np.concatenate([h, np.zeros(up * (taps + 1) - len(h))])
    xp = np.concatenate([np.zeros(taps), x, np.zeros(half // up + 2)])
    t = np.arange(n) * down + half
    phase, base = t % up, t // up + taps
    y = np.zeros(n)
    for k in range(taps + 1):
        i = base - k
        good = (i >= 0) & (i < len(xp))
        y[good] += hp[phase[good] + k * up] * xp[i[good]]
    return y


def convert(path):
    """Any sound file -> mono 44.1 kHz float, silence trimmed (-60 dB) at both ends, 3 ms fade on the end."""
    x, sr = sf.read(path, always_2d=True, dtype='float64')
    x = x.mean(axis=1)
    if sr != bk.RATE:
        f = Fraction(bk.RATE, sr).limit_denominator(1000)
        x = resample(x, f.numerator, f.denominator)
    loud = np.nonzero(np.abs(x) > 10 ** (-60 / 20))[0]
    if not len(loud):
        raise ValueError('silent (nothing above -60 dB)')
    x = x[loud[0]:loud[-1] + 1]
    n = min(len(x), int(0.003 * bk.RATE))
    x[len(x) - n:] *= np.linspace(1, 0, n)
    return x


def pcm16(x):
    return np.clip(np.round(x * 32767), -32767, 32767).astype('<i2').tobytes()


_stock = []


def stock_wavs():
    """Roland's own 22 sounds, out of the user's copy of the update file (shared with RC-505 CC Config), or None."""
    if not _stock and env.have_stock():
        _, _, _, usz, comp = rp.read_block(env.load_stock(), rp.APPLI)
        _stock.append(bk.stock_sounds(rp.model_decode(comp, usz)[0]))
    return _stock[0] if _stock else None


def kit_cc():
    """The CC that picks the kit: from cc_map.json next to the program (RC-505 CC Config), else the default."""
    try:
        v = json.load(open(os.path.join(env.DATA, 'cc_map.json'), encoding='utf-8')).get('drum_kits_cc')
    except (OSError, ValueError, AttributeError):
        v = None
    return v if isinstance(v, int) and not isinstance(v, bool) else bk.KIT_CC_DEFAULT


# ---------------------------------------------------------------- kits on disk
def kit_dirs():
    if os.path.exists(ORDER):
        order = json.load(open(ORDER, encoding='utf-8')).get('order', [])
    else:
        order = []
    have = sorted(d for d in os.listdir(KITS) if os.path.isdir(os.path.join(KITS, d)) and not d.startswith('_'))
    order = [d for d in order if d in have]
    return order + [d for d in have if d not in order]


def load_cfg():
    return json.load(open(ORDER, encoding='utf-8')) if os.path.exists(ORDER) else {}


def save_order(order):
    c = load_cfg()
    c['order'] = order
    json.dump(c, open(ORDER, 'w', encoding='utf-8'), indent=1)


def memories():
    """{'1'..'99': kit folder or 'stock'}; a memory not listed keeps whatever kit is playing."""
    return {k: v for k, v in load_cfg().get('memories', {}).items() if v == 'stock' or v in kit_dirs()}


def set_memory(mem, value):
    if not (1 <= int(mem) <= 99):
        raise ValueError('memories are 1-99')
    if value not in ('', 'stock') and value not in kit_dirs():
        raise ValueError('no such kit')
    c = load_cfg()
    m = c.setdefault('memories', {})
    if value:
        m[str(int(mem))] = value
    else:
        m.pop(str(int(mem)), None)
    json.dump(c, open(ORDER, 'w', encoding='utf-8'), indent=1)


def memtab():
    """The firmware's 99-byte table (KEEP / 0 stock / kit number), or None when no memory has a kit."""
    order, mem = kit_dirs(), memories()
    if not mem:
        return None
    t = [bk.KEEP] * 99
    for k, v in mem.items():
        t[int(k) - 1] = 0 if v == 'stock' else order.index(v) + 1
    return t


def kit_meta(d):
    p = os.path.join(KITS, d, 'kit.json')
    m = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else {}
    m.setdefault('name', re.sub(r'^\d+_', '', d).replace('_', ' '))
    m.setdefault('sources', {})
    return m


def save_meta(d, m):
    json.dump(m, open(os.path.join(KITS, d, 'kit.json'), 'w', encoding='utf-8'), indent=1)


def slot_file(d, role):
    """The file that fills this role in kit d: <role>.wav, or the NN_ file of its first wave (older test folders)."""
    p = os.path.join(KITS, d, role + '.wav')
    if os.path.exists(p):
        return p
    w = ROLE[role][2][0]
    for n in sorted(os.listdir(os.path.join(KITS, d))):
        if n.lower().endswith('.wav') and n[:2] == '%02d' % w:
            return os.path.join(KITS, d, n)
    return None


_conv = {}


def converted(path):
    """-> 44.1 kHz WAV bytes of a stored sound (cached by path + mtime)."""
    key = (path, os.path.getmtime(path))
    if key not in _conv:
        _conv[key] = bk.wav_pcm(pcm16(convert(path)))
    return _conv[key]


RATES = (1, 2, 4)                                       # full, half (22050), quarter (11025)


def slot_opts(d, role):
    m = kit_meta(d)
    f = m.get('rates', {}).get(role, 1)
    return (f if f in RATES else 1), m.get('modes', {}).get(role) == 'interp'


def stored(path, f, interp):
    """-> the WAV bytes that go on the card: at 44100 / f Hz; the byte-rate field + 1 = interpolate (the firmware
    reads both at note-on). f = 1 is the plain 44.1 kHz file."""
    key = (path, os.path.getmtime(path), f, interp)
    if key not in _conv:
        if f == 1:
            _conv[key] = converted(path)
        else:
            _conv[key] = bk.wav_pcm(pcm16(resample(convert(path), 1, f)), bk.RATE // f, interp)
    return _conv[key]


def heard(path, f, interp):
    """-> a 44.1 kHz WAV of what the RC will PLAY: the stored samples stepped exactly like the firmware's fast reader
    (step = rate * 48696 >> 16 in Q15, frac from 0; hold = the sample, interpolate = linear to the next one)."""
    w = stored(path, f, interp)
    if f == 1:
        return w
    n = struct.unpack_from('<I', w, 40)[0] // 2
    x = list(struct.unpack_from('<%dh' % n, w, 44))
    step = ((bk.RATE // f) * 48696 & 0xFFFFFFFF) >> 16
    out, pos, frac = [], 0, 0
    while pos < len(x):
        s0 = x[pos]
        if interp and pos + 1 < len(x):
            s0 = s0 + (((x[pos + 1] - s0) * frac) >> 15)
        out.append(s0)
        frac += step
        pos += frac >> 15
        frac &= 0x7FFF
    return bk.wav_pcm(np.array(out, dtype='<i2').tobytes())


def state():
    kits, used_set = [], {}
    for i, d in enumerate(kit_dirs()):
        m = kit_meta(d)
        slots = {}
        for role, label, waves, note in SLOTS:
            p = slot_file(d, role)
            if p:
                try:
                    rf, ri = slot_opts(d, role)
                    w = stored(p, rf, ri)
                    slots[role] = {'src': m['sources'].get(role, os.path.basename(p)), 'bytes': len(w),
                                   'sec': (len(w) - 44) / 2 / bk.RATE * rf, 'rate': rf, 'interp': ri}
                    used_set[w] = len(w)
                except Exception as e:
                    slots[role] = {'error': 'cannot read: %s' % e}
        kits.append({'dir': d, 'name': m['name'], 'cc': i + 1, 'slots': slots})
    used = bk.HDR + len(kits) * bk.NWAVES * 4 + sum(used_set.values())
    built = None
    if os.path.exists(OUT):
        built = {'bytes': os.path.getsize(OUT), 'when': time.strftime('%d %b %H:%M', time.localtime(os.path.getmtime(OUT)))}
    return {'kits': kits, 'slots': [{'role': r, 'label': l, 'waves': w, 'note': n} for r, l, w, n in SLOTS],
            'room': ROOM, 'used': used + (bk.MEMTAB if memories() else 0), 'rate': bk.RATE, 'built': built, 'cc': kit_cc(),
            'rc_drive': rc_drive(), 'memories': memories(), 'have_stock': env.have_stock(), 'card': CARD}


def new_dir(name):
    base = re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_')[:30] or 'kit'
    d, n = base, 2
    while os.path.exists(os.path.join(KITS, d)):
        d, n = '%s_%d' % (base, n), n + 1
    return d


def put_sound(d, role, name, raw):
    """Store a dropped file: original kept, converted <role>.wav written; raises ValueError with a readable reason."""
    kd = os.path.join(KITS, d)
    os.makedirs(os.path.join(kd, 'originals'), exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|]+', '_', os.path.basename(name))[:80] or 'sound'
    orig = os.path.join(kd, 'originals', role + '__' + safe)
    open(orig, 'wb').write(raw)
    try:
        x = convert(orig)
    except ValueError as e:
        os.remove(orig)
        raise ValueError('%s: %s' % (name, e))
    except Exception:
        os.remove(orig)
        raise ValueError('%s: not a sound file I can read (WAV, AIFF or FLAC)' % name)
    for n in os.listdir(kd):                             # an old NN_ file for the same waves would compete: move it away
        if n.lower().endswith('.wav') and n[:2].isdigit() and int(n[:2]) in ROLE[role][2]:
            os.replace(os.path.join(kd, n), os.path.join(kd, 'originals', 'replaced__' + n))
    out = os.path.join(kd, role + '.wav')
    open(out, 'wb').write(bk.wav_pcm(pcm16(x)))
    m = kit_meta(d)
    m['sources'][role] = name
    save_meta(d, m)
    return {'role': role, 'sec': len(x) / bk.RATE, 'clipped': float(np.abs(x).max()) > 1.0}


def guess_role(name):
    s = os.path.splitext(os.path.basename(name))[0].lower().replace('-', ' ').replace('_', ' ')
    if s[:2].isdigit() and (len(s) == 2 or not s[2].isdigit()):
        w = int(s[:2])
        for r, _, waves, _ in SLOTS:
            if waves[0] == w:
                return r
    for r in ROLE:
        if s.replace(' ', '_') == r:
            return r
    for r, pat in GUESS:
        if re.search(pat, s):
            return r
    return None


def build():
    kits = []
    for d in kit_dirs():
        k = {}
        for role, _, waves, _ in SLOTS:
            p = slot_file(d, role)
            if p:
                w = stored(p, *slot_opts(d, role))
                for i in waves:
                    k[i] = (w, role)
        kits.append(k)
    if not kits:
        raise ValueError('no kits yet')
    if len(kits) > 127:
        raise ValueError('at most 127 kits (CC values 1-127)')
    blob, rows = bk.pack(kits, memtab())
    open(OUT, 'wb').write(blob)
    return len(blob)


# ---------------------------------------------------------------- getting it onto the RC
def rc_drive():
    """Where the unit's card is when it is plugged into THIS computer in storage mode, or None."""
    if os.name != 'nt':
        user = os.environ.get('USER', '')
        for p in ('/Volumes/' + CARD, '/media/%s/%s' % (user, CARD), '/run/media/%s/%s' % (user, CARD)):
            if os.path.isdir(p):
                return p
        return None
    import rc505_link
    return rc505_link.pc_find_drive(CARD) or None


def copy_card():
    root = rc_drive()
    if not root:
        raise ValueError('No RC-505 card found. Put the unit in USB storage mode with its cable in this computer.')
    if not os.path.isdir(os.path.join(root, 'ROLAND')):
        raise ValueError('%s has no ROLAND folder: is that really the RC-505?' % root)
    dst = os.path.join(root, 'ROLAND', 'KITS.BIN')
    data = open(OUT, 'rb').read()
    try:
        with open(dst, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        same = open(dst, 'rb').read() == data
    except OSError as e:
        raise ValueError('writing to the card failed: %s' % e)
    if not same:
        raise ValueError('the copy on the card does not match: try again')
    return 'Copied to %s and read back OK. Eject the drive, then leave storage mode: the unit loads the kits.' % dst


# ---------------------------------------------------------------- web
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200, ctype='application/json'):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def q(self):
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}

    def kit_arg(self, q):
        d = q.get('kit', '')
        if d not in kit_dirs():
            raise ValueError('no such kit')
        return d

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == '/':
                return self.reply(open(os.path.join(env.RES, 'kit_tool.html'), 'rb').read(), ctype='text/html; charset=utf-8')
            if path == '/api/state':
                last_ping[0] = time.time()
                with lock:
                    return self.reply(state())
            if path == '/api/ping':
                last_ping[0] = time.time()
                return self.reply({'ok': True, 'rc_drive': rc_drive()})
            if path == '/api/audio':
                q = self.q()
                d, role = self.kit_arg(q), q.get('role')
                p = slot_file(d, role) if role in ROLE else None
                if not p:
                    return self.reply({'error': 'empty slot'}, 404)
                return self.reply(heard(p, *slot_opts(d, role)), ctype='audio/wav')
            if path == '/api/stock':
                role = self.q().get('role')
                wavs = stock_wavs()
                if role in ROLE and wavs:
                    return self.reply(wavs[ROLE[role][2][0]], ctype='audio/wav')
                return self.reply({'error': 'needs the Roland update file'}, 404)
        except ValueError as e:
            return self.reply({'error': str(e)}, 400)
        self.reply({'error': 'not found'}, 404)

    def do_POST(self):
        if self.headers.get('Origin') not in (None, URL, 'http://localhost:%d' % PORT):
            return self.reply({'error': 'wrong origin'}, 403)
        raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        path = urllib.parse.urlparse(self.path).path
        q = self.q()
        try:
            with lock:
                if path == '/api/stock_file':             # the user's own copy of Roland's update (.zip or .BIN)
                    env.save_stock(env.stock_from_bytes(raw))
                    return self.reply({'ok': True})
                if path == '/api/upload':                 # one file onto one slot
                    d, role = self.kit_arg(q), q.get('role')
                    if role not in ROLE:
                        raise ValueError('no such slot')
                    return self.reply({'ok': True, 'put': put_sound(d, role, q.get('name', 'sound'), raw)})
                if path == '/api/auto':                   # one file of a dropped batch: the tool picks the slot
                    d, name = self.kit_arg(q), q.get('name', 'sound')
                    role = guess_role(name)
                    if not role:
                        return self.reply({'ok': False, 'name': name, 'why': 'no slot matches this name'})
                    return self.reply({'ok': True, 'put': put_sound(d, role, name, raw)})
                body = json.loads(raw or b'{}')
                if path == '/api/kit':
                    order, a = kit_dirs(), body.get('action')
                    if a == 'add':
                        name = (body.get('name') or 'New kit').strip()[:40]
                        d = new_dir(name)
                        os.makedirs(os.path.join(KITS, d))
                        save_meta(d, {'name': name, 'sources': {}})
                        save_order(order + [d])
                        return self.reply({'ok': True, 'dir': d})
                    d = body.get('dir')
                    if d not in order:
                        raise ValueError('no such kit')
                    i = order.index(d)
                    if a == 'rename':
                        m = kit_meta(d)
                        m['name'] = (body.get('name') or m['name']).strip()[:40]
                        save_meta(d, m)
                    elif a in ('up', 'down'):
                        j = i - 1 if a == 'up' else i + 1
                        if 0 <= j < len(order):
                            order[i], order[j] = order[j], order[i]
                            save_order(order)
                    elif a == 'delete':                   # never really deleted: moved to _deleted/
                        os.makedirs(os.path.join(KITS, '_deleted'), exist_ok=True)
                        os.replace(os.path.join(KITS, d), os.path.join(KITS, '_deleted', '%s_%s' % (d, time.strftime('%Y%m%d_%H%M%S'))))
                        order.remove(d)
                        save_order(order)
                    else:
                        raise ValueError('unknown action')
                    return self.reply({'ok': True})
                if path == '/api/slotopt':                # one slot's storage rate (1 / 2 / 4) and hold / interpolate
                    d, role = self.kit_arg(body), body.get('role')
                    if role not in ROLE or body.get('rate') not in RATES or body.get('mode') not in ('hold', 'interp'):
                        raise ValueError('bad slot option')
                    m = kit_meta(d)
                    m.setdefault('rates', {})[role] = body['rate']
                    m.setdefault('modes', {})[role] = body['mode']
                    save_meta(d, m)
                    return self.reply({'ok': True})
                if path == '/api/memory':                 # memory -> kit ('' = keep the kit, 'stock', or a kit folder)
                    set_memory(body.get('mem', 0), body.get('value', ''))
                    return self.reply({'ok': True})
                if path == '/api/clear':                  # empty one slot (the sound goes back to stock)
                    d, role = self.kit_arg(body), body.get('role')
                    p = slot_file(d, role) if role in ROLE else None
                    if p:
                        os.makedirs(os.path.join(KITS, d, 'originals'), exist_ok=True)
                        os.replace(p, os.path.join(KITS, d, 'originals', 'cleared_%s__%s' % (time.strftime('%H%M%S'), os.path.basename(p))))
                        m = kit_meta(d)
                        m['sources'].pop(role, None)
                        save_meta(d, m)
                    return self.reply({'ok': True})
                if path == '/api/build':
                    n = build()
                    return self.reply({'ok': True, 'bytes': n})
                if path == '/api/copy':                   # always builds first: never sends a stale file
                    n = build()
                    return self.reply({'ok': True, 'text': 'Built (%d KB). %s' % (n // 1024, copy_card())})
                if path == '/api/open_folder':
                    if os.name == 'nt':
                        os.startfile(os.path.join(KITS, body['kit']) if body.get('kit') in kit_dirs() else KITS)
                    return self.reply({'ok': True})
        except (ValueError, AssertionError, env.StockError) as e:
            return self.reply({'error': str(e) or 'too big for the unit\'s memory'}, 400)
        self.reply({'error': 'not found'}, 404)


def open_window():
    for base in (os.environ.get('ProgramFiles(x86)', ''), os.environ.get('ProgramFiles', ''), os.environ.get('LOCALAPPDATA', '')):
        for rel in (r'Microsoft\Edge\Application\msedge.exe', r'Google\Chrome\Application\chrome.exe'):
            exe = os.path.join(base, rel)
            if base and os.path.exists(exe):
                subprocess.Popen([exe, '--app=' + URL, '--window-size=1200,900'])
                return
    webbrowser.open(URL)


def idle_watch(srv):
    while True:
        time.sleep(5)
        if time.time() - last_ping[0] > IDLE_EXIT:
            srv.shutdown()
            return


def main():
    os.makedirs(KITS, exist_ok=True)
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    except OSError:                                    # already running: show its window again
        try:
            urllib.request.urlopen(URL + '/api/ping', timeout=3)
            open_window()
        except OSError:
            pass
        return
    if '--no-browser' not in sys.argv:
        threading.Timer(0.4, open_window).start()
        threading.Thread(target=idle_watch, args=(srv,), daemon=True).start()
    srv.serve_forever()


if __name__ == '__main__':
    main()
