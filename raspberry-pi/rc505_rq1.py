#!/usr/bin/env python3
"""RC-505 mk1 parameter READ over USB SysEx (RQ1), from the v2.01 firmware decode.

Firmware facts (app image @0x60000000, ud_midi parser 0x60002b5c, RQ1 0x6000556a):
  request : F0 41 10 3C 11 a3 a2 a1 a0 s3 s2 s1 s0 cs F7   (addr, size = 4x7-bit, MSB first)
  reply   : F0 41 10 3C 12 a3 a2 a1 a0 <nibbles...> cs F7  (each 32-bit word -> 8 nibble bytes, MSB nibble first)
  addr must be a multiple of 8; size = nibble count, 8..64 (smaller is silently dropped, larger clamped to 64).
  checksum = Roland: (-(sum of addr+data bytes)) & 0x7F.
READ ONLY. This script never sends DT1 (0x12).
usage: rc505_rq1.py <addr-hex> [size=64] [--port 'RC-505 MIDI 2'] [--count N]
"""
import sys, time, argparse, mido

def b7(v): return [(v >> 21) & 0x7f, (v >> 14) & 0x7f, (v >> 7) & 0x7f, v & 0x7f]
def cs(bs): return (-sum(bs)) & 0x7f

def find(names, want):
    for n in names:
        if want.lower() in n.lower(): return n
    raise SystemExit(f"no port matching {want!r} in {names}")

ap = argparse.ArgumentParser()
ap.add_argument('addr'); ap.add_argument('size', nargs='?', default='64')
ap.add_argument('--port', default='RC-505 MIDI 1'); ap.add_argument('--count', type=int, default=1)
ap.add_argument('--wait', type=float, default=0.6)
a = ap.parse_args()
addr, size = int(a.addr, 16), int(a.size, 0)
out = mido.open_output(find(mido.get_output_names(), a.port))
inp = mido.open_input(find(mido.get_input_names(), 'RC-505 MIDI 1'))   # the RC only ever talks on port 1
for k in range(a.count):
    ad = addr + size * k          # address unit = one nibble (byte offset = addr/2)
    body = b7(ad) + b7(size)
    out.send(mido.Message('sysex', data=[0x41, 0x10, 0x3C, 0x11] + body + [cs(body)]))
    t0 = time.time(); got = False
    while time.time() - t0 < a.wait:
        m = inp.poll()
        if m is None: time.sleep(0.005); continue
        if m.type != 'sysex': continue
        dd = list(m.data); got = True
        if dd[:4] == [0x41, 0x10, 0x3C, 0x12]:
            ra = (dd[4] << 21) | (dd[5] << 14) | (dd[6] << 7) | dd[7]
            nib = dd[8:-1]; ok = cs(dd[4:-1]) == dd[-1]
            words = [int(''.join('%x' % n for n in nib[i:i+8]), 16) for i in range(0, len(nib) - 7, 8)]
            print(f"{ra:08x} {'ok ' if ok else 'BAD'} " + ' '.join(f'{w:08x}' for w in words))
        else:
            print('other sysex:', ' '.join(f'{x:02x}' for x in dd))
        break
    if not got: print(f"{ad:08x} (no reply)")
