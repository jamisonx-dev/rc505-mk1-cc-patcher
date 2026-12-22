#!/usr/bin/env python3
"""Varispeed firmware mailbox (src/rc505_varispeed.py), DSP region 1, RQ1 0x13f00 + 8*k.
That memory keeps only the TOP 16 bits of a word, so every value is (v << 16).

  vs_mail.py               status: switch, budget, segments, speed, cycles, trips, fast-RAM copy
  vs_mail.py off           varispeed OFF (stock pitch-holding stretch) until 'on' or the next power-up
  vs_mail.py on [PCT]      varispeed ON; with PCT also set a per-call budget of PCT % of a 128-frame block
                           (else the built-in 15 %). Also how to re-enable after a budget trip.
  vs_mail.py clock         estimate the ARM clock from the cycle snapshot (needs audio running)
  vs_mail.py reset         zero the counters / maxima
Power-up = ON with the built-in budget. Only the switch (w0) and budget (w10) words take non-zero values from here.
"""
import sys
import time

import mido

MB = 0x13F00
SWITCH_OFF = 0x4F460000
DEFAULT_BUDGET_UNITS = 0x1095   # built into the firmware: 4245 x 16 = 67,920 cycles = 15 % of a block
NAMES = ['switch', 'segments', 'speed x4096', 'left stock', 'their flags', 'max cyc/16 varispeed', 'max cyc/16 stock',
         'varispeed calls', 'last cyc/16', 'cyccnt>>16', 'budget cyc/16', 'trips']


def b7(v): return [(v >> 21) & 0x7f, (v >> 14) & 0x7f, (v >> 7) & 0x7f, v & 0x7f]
def cs(bs): return (-sum(bs)) & 0x7f
def find(names, want):
    for n in names:
        if want.lower() in n.lower():
            return n
    sys.exit('no port ' + want)


out = mido.open_output(find(mido.get_output_names(), 'RC-505 MIDI 1'))
inp = mido.open_input(find(mido.get_input_names(), 'RC-505 MIDI 1'))


def read(n=32):
    """the port answers at most 64 nibbles (8 words) per request: read in chunks"""
    w = []
    while len(w) < n:
        w += read_at(MB + 8 * len(w), min(8, n - len(w)))
    return w


def read_at(addr, n):
    body = b7(addr) + b7(8 * n)
    while inp.poll() is not None:
        pass
    out.send(mido.Message('sysex', data=[0x41, 0x10, 0x3C, 0x11] + body + [cs(body)]))
    t0 = time.time()
    while time.time() - t0 < 1.0:
        m = inp.poll()
        if m is None:
            time.sleep(0.001)
            continue
        d = list(m.data) if m.type == 'sysex' else []
        if d[:4] == [0x41, 0x10, 0x3C, 0x12]:
            nib = d[8:-1]
            return [int(''.join('%x' % x for x in nib[i:i + 8]), 16) for i in range(0, len(nib) - 7, 8)]
    sys.exit('no reply from the DSP port (unit off / halted / not the dsp-port firmware?)')


def write(k, v):
    assert k in (0, 10) or v == 0, 'only the switch and budget words take non-zero values'
    body = b7(MB + 8 * k) + [(v >> s) & 0xf for s in range(28, -1, -4)]
    out.send(mido.Message('sysex', data=[0x41, 0x10, 0x3C, 0x12] + body + [cs(body)]))
    time.sleep(0.05)


def clock():
    a = read()[9] >> 16
    t0 = time.time()
    time.sleep(2.0)
    b = read()[9] >> 16
    dt = time.time() - t0
    d = (b - a) & 0xFFFF
    return d * 65536 / dt if d else 0.0


def status():
    w = read()
    v = [x >> 16 for x in w]
    print('switch      : %s' % ('OFF' if w[0] == SWITCH_OFF else 'ON'))
    print('budget      : %d cycles per call%s' % ((v[10] or DEFAULT_BUDGET_UNITS) * 16, '' if v[10] else ' (built-in)'))
    print('segments    : %d varispeed, %d left stock (last flags %#x)' % (v[1], v[3], v[4]))
    print('last speed  : x%.3f (S/L)' % (v[2] / 4096) if v[2] else 'last speed  : -')
    print('cycles/call : varispeed last %d, max %d   stock copier max %d' % (v[8] * 16, v[5] * 16, v[6] * 16))
    print('calls       : %d varispeed   trips (over budget -> OFF): %d' % (v[7], v[11]))
    print('fast RAM    : %s' % ({0: 'not copied yet (first stretched segment copies it)',
                                     1: 'loop copied, runs from fast RAM'}.get(v[13], v[13])))


cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
if cmd == 'off':
    write(0, SWITCH_OFF)
elif cmd == 'reset':
    for k in (1, 3, 4, 5, 6, 7, 8, 11):
        write(k, 0)
elif cmd == 'clock':
    hz = clock()
    print('ARM clock ~ %.1f MHz' % (hz / 1e6) if hz else 'cycle snapshot did not move (no audio running, or no DWT counter)')
elif cmd == 'on':
    if len(sys.argv) > 2:
        pct = float(sys.argv[2])
        hz = clock()
        if not hz:
            sys.exit('cannot measure the clock (snapshot not moving): start some audio first, refusing to guess a budget')
        units = max(1, min(0xFFFF, int(hz * (128 / 44100.0) * pct / 100.0) // 16))
        print('clock ~%.1f MHz -> budget %d cycles per call (%.1f %% of a block)' % (hz / 1e6, units * 16, pct))
        write(10, units << 16)
    write(0, 0)
elif cmd != 'status':
    sys.exit(__doc__)
status()
