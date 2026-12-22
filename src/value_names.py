"""The RC-505's OWN on-screen value names, per parameter, read by running the firmware's selector in an emulator.

FUN_600293a6(parameter id) returns the start of a list of string pointers (char **) that the menu uses to show that
parameter's values (found 2026-11-16: its literal pool at 0x6002a140 points into the display-string tables 0x600b2be4 /
0x600b31cc / 0x600b44e4 / 0x600b4160). Entry v of the list = what the screen shows for stored value v (checked below on
ids whose meaning is already known: Filter type LPF/BPF/HPF, pan L50..R50, master comp -20..+20, input MONO/STEREO).
One rule on top: the shared "-50 .. +50" list is used CENTRED (a 0..40 parameter shows -20..+20). Ids whose list the
selector computes some other way (rates past 100, beat FX lengths, rec action) are left out and keep plain numbers.

    py value_names.py          -> writes value_names.json  {id: [name for value min..max]}  (only ids that get a list)

Run once, offline, from the firmware image; rc505_paramdb.derive() reads the json.
"""
import json
import os
import struct

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UcError
from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_SP, UC_ARM_REG_PC

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = os.path.join(HERE, 'rc505_v201_app_60000000.bin')
BASE = 0x60000000
FUNC = 0x600293A6
DESC_TABLE = 0x600B5E60
MAX_ID = 0x327
STRTAB = (0x600B1F88, 0x600B5E60)                      # where the display-string pointer tables live
STOP = 0x10000                                        # return address = an unmapped-but-hooked stop point


def run(img):
    mu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    size = (len(img) + 0xFFFF) & ~0xFFFF
    mu.mem_map(BASE, size)
    mu.mem_write(BASE, img)
    mu.mem_map(0x20000000, 0x10000)                   # stack
    mu.mem_map(0, 0x20000)                            # the return address lands here
    out = {}
    for pid in range(MAX_ID + 1):
        mu.reg_write(UC_ARM_REG_R0, pid)
        mu.reg_write(UC_ARM_REG_SP, 0x2000F000)
        mu.reg_write(UC_ARM_REG_LR, STOP | 1)
        try:
            mu.emu_start(FUNC | 1, STOP, count=5000)
        except UcError as e:
            out[pid] = ('error', str(e))
            continue
        if mu.reg_read(UC_ARM_REG_PC) & ~1 != STOP:
            out[pid] = ('no return', hex(mu.reg_read(UC_ARM_REG_PC)))
            continue
        out[pid] = ('ok', mu.reg_read(UC_ARM_REG_R0))
    return out


# The LCD's custom characters 08-0F, decoded 2026-11-17. A note value is ONE note glyph (08 whole .. 0D 32nd) plus
# 0E (dotted) or 0F (triplet). Two sources agree: (1) read this way, every list in the firmware is in strict duration
# order (rates and beat repeat / scatter longest first, beat shift shortest first); (2) the rate list read this way is,
# entry for entry, the "Note (rate)" list printed in Boss's RC-505 Version 2.0 Supplementary Manual, and the delay list
# at DELAY_NOTES is its "Note (delay)" list. Inside words (REC<08>OVERDUB) the screen loads a different character set:
# there 08 is an arrow.
NOTE_GLYPH = {8: 'whole', 9: 'half', 10: 'quarter', 11: 'eighth', 12: '16th', 13: '32nd'}
DELAY_NOTES = 0x600B4954                              # 11 pointers: delay / roll times 1001..1011 (1..1000 = ms)


def decode_glyphs(s):
    t = s.strip(b' ')
    if t and t[0] in NOTE_GLYPH and (len(t) == 1 or (len(t) == 2 and t[1] in (14, 15))):
        n = NOTE_GLYPH[t[0]]
        return ('dotted ' + n) if t[1:] == b'\x0e' else (n + ' triplet') if t[1:] == b'\x0f' else n
    s = s.replace(b'\x08', b'->')                     # REC->PLAY: an arrow on the screen
    return s.decode('latin1') if all(32 <= c < 127 for c in s) else None


def string_at(img, a):
    o = a - BASE
    if not 0 <= o < len(img):
        return None
    e = img.find(b'\0', o, o + 48)
    s = img[o:e] if e > o else b''
    if not s:
        return None
    if all(32 <= c < 127 for c in s):
        return s.decode('latin1').strip()
    if all(8 <= c < 127 for c in s):
        d = decode_glyphs(s)
        return d.strip() if d else None
    return None


RHYTHM_TABLE_MARK = b'       Shuffle 1'           # any record inside the 22-byte rhythm-pattern table


def rhythm_patterns(img, beats):
    """{beat name: [pattern names]}. The table holds 413 22-byte records (16-char name, then 6 bytes; byte 18/19 =
    the beat as n/d), grouped by beat in the same order as the firmware's own Beat list (checked below)."""
    import re
    ok = lambda r: re.fullmatch(rb'[ -~]{16}\x00[\x00-\xff]{5}', r) is not None
    s = img.find(RHYTHM_TABLE_MARK)
    while ok(img[s - 22:s]):
        s -= 22
    groups = []
    while ok(img[s:s + 22]):
        r = img[s:s + 22]
        beat = '%d/%d' % (r[18], r[19])
        if not groups or groups[-1][0] != beat:
            groups.append((beat, []))
        groups[-1][1].append(r[:16].decode().strip())
        s += 22
    assert [b for b, _ in groups] == beats, ([b for b, _ in groups], beats)
    return dict(groups)


def extras(img, table, res):
    """Lists the selector does not hand back (it returns 0 for these): built from what the firmware holds."""
    out = {}
    notes = [string_at(img, p) for p in struct.unpack_from('<11I', img, DELAY_NOTES - BASE)]
    assert notes == ['32nd', '16th', 'eighth triplet', 'dotted 16th', 'eighth', 'quarter triplet', 'dotted eighth',
                     'quarter', 'half triplet', 'dotted quarter', 'half'], notes
    for pid in range(MAX_ID + 1):
        mn, mx = struct.unpack_from('<2i', img, DESC_TABLE - BASE + pid * 0x20)
        if res[pid] == ('ok', 0) and (mn, mx) == (1, 1011):       # delay / panning delay / roll time
            out[pid] = ['%d ms' % v for v in range(1, 1001)] + notes
    return out


def names(img):
    res = run(img)
    table = {}
    bad = []
    for pid, (kind, val) in res.items():
        mn, mx = struct.unpack_from('<2i', img, DESC_TABLE - BASE + pid * 0x20)
        if kind != 'ok':
            bad.append((pid, kind, val))
            continue
        if not STRTAB[0] <= val < STRTAB[1]:
            continue                                  # not a list: plain number (or a shared numeric formatter)
        lst = []
        skip = 0
        n = mx - mn + 1
        if string_at(img, struct.unpack_from('<I', img, val - BASE)[0]) == '-50' and n < 101:
            skip = (101 - n) // 2     # the shared -50..+50 list is shown CENTRED (comp 0..40 -> -20..+20, unit-verified)
        for v in range(mn, mx + 1):
            p = struct.unpack_from('<I', img, val - BASE + 4 * (v + skip))[0]
            lst.append(string_at(img, p))
        if None in lst:
            bad.append((pid, 'list runs past the strings', hex(val)))
            continue
        table[pid] = lst
    return table, bad, res


if __name__ == '__main__':
    img = open(IMAGE, 'rb').read()
    table, bad, res = names(img)
    # sanity on ids whose meaning is known from elsewhere (FORMAT.md, unit-verified pan / comp)
    assert table[0x100] == ['LPF', 'BPF', 'HPF'], table.get(0x100)                    # FORMAT.md (westlicht + file)
    assert table[0x66][0] == '-20' and table[0x66][20] == '0' and table[0x66][-1] == '+20'   # master comp, seen on the unit
    assert table[0x02][0] == 'L50' and table[0x02][50] == 'CENTER' and table[0x02][-1] == 'R50', table[0x02][48:53]
    assert table[0x31B] == ['MONO', 'STEREO'] and table[0x326][0] == 'USB (AUTO)'          # seen on the unit
    assert table[0x01][-1] == '200'                                                          # levels show stored x2
    # glyph lists (2026-11-17): the rate list must be the v2.0 supplement's "Note (rate)" list, word for word
    assert table[0x101][101:] == ['4MEAS', '2MEAS', '1MEAS', 'half', 'dotted quarter', 'half triplet', 'quarter',
                                  'dotted eighth', 'quarter triplet', 'eighth', 'dotted 16th', 'eighth triplet', '16th',
                                  '32nd'], table[0x101][101:]
    assert table[0x6B] == ['REC->OVERDUB', 'REC->PLAY'], table.get(0x6B)        # REC_OPTION/RecAct
    table.update(extras(img, table, res))
    assert table[0x142][199] == '200 ms' and table[0x14E][1007] == 'quarter'               # delay default, roll default
    rhythm = rhythm_patterns(img, table[0x53])
    assert len(rhythm['4/4']) == 58 and sum(map(len, rhythm.values())) == 413
    table[0x52] = rhythm['4/4']                       # the default beat; the names follow RHYTHM Beat (rhythm_by_beat)
    print('ids with a value list: %d, not a list: %d, problems: %d' % (len(table), MAX_ID + 1 - len(table) - len(bad), len(bad)))
    for b in bad[:20]:
        print('  problem', b)
    out = {str(k): v for k, v in sorted(table.items())}
    out['rhythm_by_beat'] = rhythm
    json.dump(out, open(os.path.join(HERE, 'value_names.json'), 'w'), indent=0)
    print('wrote value_names.json')
