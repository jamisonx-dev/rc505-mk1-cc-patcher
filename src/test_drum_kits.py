"""Behavioural test of the drum kit patch (rc505_kits.py), in Unicorn, using the firmware's OWN code: the real startup tail,
the real patched FUN_6005bb54 per drum note, the real voice start and sample reader. Faked: the card (fopen / fread /
fclose), FUN_6000813c (load MEMORY.RC0) and a parameter store laid out like the firmware's. The kits are made-up sounds.
Rules under test: a memory with no kit KEEPS the current kit; the kit CC wins until the next memory change; a missing or
damaged card file = Roland's sounds; sounds stored at a lower rate play at the right pitch, sample for sample.

    py test_drum_kits.py            build the starter map with drum kits and test it
    py test_drum_kits.py mutate     also break 11 checks one at a time: the test must notice every one
"""
import os
import random
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, \
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R12, UC_ARM_REG_LR, \
    UC_ARM_REG_PC
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

import rc505_kits as bk

B = bk.B
KEEP = bk.KEEP


def code_at(plain, a, b):
    return list(Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(plain[a - B:b - B], a))


def mutate(plain, name):
    """-> the image with one of the patch's own checks replaced by nothing."""
    ins = code_at(plain, bk.CODE, bk.PATH_AT)
    fa, nb = code_at(plain, *bk.POCKET_A), code_at(plain, *bk.POCKET_B)

    def after(op, k=0):
        i = [n for n, x in enumerate(ins) if x.mnemonic == 'cmp' and x.op_str == op][k]
        return ins[i + 1]
    pick = {'bounds': lambda: after('r0, r1'), 'fmt': lambda: after('r5, #0x10'), 'wrap': lambda: after('r0, r3', -2),
            'memwrap': lambda: after('r0, r3', -1), 'keep': lambda: after('r1, #0xff'), 'ts': lambda: after('r1, r3'),
            'interp': lambda: [fa[k + 1] for k, x in enumerate(fa) if x.mnemonic.startswith('tst')][0],
            'frac': lambda: [x for x in fa if x.mnemonic == 'bfi'][0],
            'marker': lambda: [x for x in nb if x.mnemonic == 'beq'][0],
            'rate': lambda: [x for x in nb if x.mnemonic == 'bhs'][0],
            'flag': lambda: [x for x in nb if x.mnemonic.startswith('orr')][0]}[name]()
    p = bytearray(plain)
    p[pick.address - B:pick.address - B + pick.size] = b'\x00\xbf' * (pick.size // 2)
    assert bytes(p) != plain
    return bytes(p)


MUTATIONS = ('bounds', 'fmt', 'wrap', 'memwrap', 'keep', 'ts', 'interp', 'frac', 'marker', 'rate', 'flag')


def made_up_kits(rng):
    """Three kits of noise: all 22 sounds, all but one, and two only (the rest stay Roland's)."""
    snd = lambda: (bk.wav_pcm(struct.pack('<200h', *(rng.randint(-20000, 20000) for _ in range(200)))), 'x')
    return [{w: snd() for w in range(22)}, {w: snd() for w in range(22) if w != 6}, {0: snd(), 9: snd()}]


def run_tests(plain, fw, cc):
    """plain = the built main program, fw = the whole update file, cc = the kit CC -> (number of checks, [failures])."""
    done, fails = [], []

    def check(label, cond):
        done.append(label)
        if not cond:
            fails.append(label)

    rng = random.Random(505)
    kits = made_up_kits(rng)
    MT = [KEEP] * 99
    MT[0], MT[1], MT[3], MT[4] = 2, 0, 3, 9      # memory 1 -> kit 2, 2 -> stock, 3 keep, 4 -> kit 3, 5 -> 9 (no such kit)
    sd, sd_rows = bk.pack(kits, MT)
    sd_plain, plain_rows = bk.pack(kits)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    MAINP = bk.MAIN & ~1
    SENT = 0x20001000
    FOPEN, FREAD, FCLOSE = 0x60033098, 0x600330EC, 0x60033088
    GT, DATA2 = 0x60331000, 0x60332000
    FILE, LOG, cnt, ts = [None], [], [0], [100]

    def fake(u, a, s, x):
        r = [u.reg_read(R) for R in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        if a == FOPEN:
            LOG.append(('open', bytes(u.mem_read(r[0], 40)).split(b'\0')[0], bytes(u.mem_read(r[1], 4)).split(b'\0')[0]))
            ret = 0x5150 if FILE[0] is not None else 0
        elif a == FREAD:
            LOG.append(('read', r[0], r[1], r[2], r[3]))
            data = FILE[0][:r[1] * r[2]]
            u.mem_write(r[0], data)
            ret = len(data) // r[1]
        elif a == FCLOSE:
            LOG.append(('close', r[0]))
            ret = 0
        else:
            LOG.append(('memload', r[0]))
            ret = 0x77
        for R in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12):
            u.reg_write(R, 0xDEAD0000)
        u.reg_write(UC_ARM_REG_R0, ret)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(B, 0x1A0000)
    uc.mem_write(B, plain)
    uc.mem_map(0x60300000, 0x40000)                  # the parameter store lives in RAM at run time
    uc.mem_map(0x63DE0000, 0x220000)
    uc.mem_write(0x63DE0000, bytes([0x5A]) * 0x220000)
    uc.mem_write(0x63DEABDC, bytes(8 * 128))
    uc.mem_map(0x03000000, 0x200000)
    uc.mem_write(0x03000000, fw)
    uc.mem_map(0x40109000, 0x1000)
    uc.mem_write(0x40109000, bytes([0x33]) * 0x1000)
    uc.mem_map(0x01000000, 0x20000)
    uc.mem_write(MAINP, b'\x00\xbf\x00\xbf')
    uc.mem_map(0x20000000, 0x10000)
    uc.mem_write(SENT, b'\x00\xbf\x00\xbf')
    for a in (FOPEN, FREAD, FCLOSE, bk.MEM_LOAD):
        uc.hook_add(UC_HOOK_CODE, fake, begin=a, end=a)
    uc.hook_add(UC_HOOK_CODE, lambda u, a, s, x: cnt.__setitem__(0, cnt[0] + 1), begin=bk.CODE, end=bk.PATH_AT)
    w32 = lambda a, v: uc.mem_write(a, struct.pack('<I', v & 0xFFFFFFFF))
    st = lambda off: struct.unpack('<I', bytes(uc.mem_read(bk.STATE + off, 4)))[0]

    def store(ready=True, mem=0):
        w32(bk.PSTORE + 0x24, GT if ready else 0)
        w32(GT + 24, DATA2)
        w32(DATA2, mem)

    def memory(n):                                   # the RC switched to memory n (1..99)
        w32(DATA2, n - 1)

    def send_cc(v):                                  # a NEW kit CC message (new timestamp), like the firmware files it
        ts[0] += 7
        uc.mem_write(0x63DEABDC + 8 * cc, struct.pack('<II', (v * 2) & 0xFF, ts[0]))

    uc.reg_write(UC_ARM_REG_SP, 0x20008000)
    uc.emu_start(0x6000007C | 1, MAINP, count=10_000_000)
    check('boot reaches main, no kits', uc.reg_read(UC_ARM_REG_PC) == MAINP and st(24) == 0)
    store(False)

    def call(n):
        uc.reg_write(UC_ARM_REG_SP, 0x20008000)
        regs = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8)
        for i, reg in enumerate(regs):
            uc.reg_write(reg, 0x11110000 + i)
        uc.reg_write(UC_ARM_REG_R0, n)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        cnt[0] = 0
        uc.emu_start(0x6005BB54 | 1, SENT, count=100_000)
        assert all(uc.reg_read(reg) == 0x11110000 + i for i, reg in enumerate(regs)), 'callee-saved register clobbered'
        assert uc.reg_read(UC_ARM_REG_SP) == 0x20008000
        v = uc.reg_read(UC_ARM_REG_R0)
        assert not (0x03000000 <= v < 0x04000000), 'a sound points into FLASH (%#x)' % v
        return v

    stock = {i: (bk.WAVE_BASE + struct.unpack_from('<I', plain, bk.OFFS - B + 4 * i)[0]) & 0xFFFFFFFF for i in range(22)}

    def playing(rws=None):
        """Which kit the drums play now: 0 = stock, else the card kit number (checked on every one of the 22 sounds)."""
        rws = rws or sd_rows
        got = [call(i) for i in range(22)]
        if got == [stock[i] for i in range(22)]:
            return 0
        for k in range(len(rws)):
            if got == [rws[k][i] or stock[i] for i in range(22)]:
                return k + 1
        return 'mixed'

    targets = set()
    for s in bk.LOAD_SITES:
        c = list(md.disasm(plain[s - B:s - B + 4], s))
        targets.add(int(c[0].op_str.split('#')[-1], 16) if c and c[0].mnemonic == 'bl' else None)
    check('both MEMORY.RC0 load sites call the loader', len(targets) == 1 and None not in targets)
    load_at = targets.pop()

    def load(file):
        FILE[0] = file
        LOG.clear()
        uc.reg_write(UC_ARM_REG_SP, 0x20008000)
        regs = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8)
        for i, reg in enumerate(regs):
            uc.reg_write(reg, 0x22220000 + i)
        uc.reg_write(UC_ARM_REG_R0, 0x1234)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        uc.emu_start(load_at | 1, SENT, count=50_000_000)
        return (uc.reg_read(UC_ARM_REG_R0) == 0x77 and LOG[0] == ('memload', 0x1234) and uc.reg_read(UC_ARM_REG_SP) == 0x20008000
                and all(uc.reg_read(reg) == 0x22220000 + i for i, reg in enumerate(regs)))

    # ---- before any card file
    send_cc(1)
    check('no card file yet: stock, whatever kit CC says', playing() == 0)
    check('no card file: MEMORY.RC0 still loads, registers kept', load(None) and len(LOG) == 2 and playing() == 0)

    # ---- a card file WITHOUT a memory table (the format before this build): CC only
    check('card file without memory table loads', load(sd_plain) and st(24) == len(sd_plain) and st(16) == 0)
    send_cc(2)
    store(True, 0)
    check('  kit CC = 2 -> kit 2', playing(plain_rows) == 2)
    memory(4)
    check('  memory changes do nothing without a table', playing(plain_rows) == 2)

    # ---- the card file WITH the memory table; the store not built yet at first
    store(False)
    check('card file with memory table loads', load(sd) and st(24) == len(sd) and st(16) == bk.KR + bk.HDR + 3 * 88)
    send_cc(1)
    check('  store not ready: memory ignored, CC still works (kit 1)', playing() == 1)
    store(True, 0)                                   # power-on on memory 1 (MemNum 0)
    check('  memory 1 -> its kit 2 (applies at the first note: power-on)', playing() == 2)
    send_cc(3)
    check('  kit CC = 3 wins over the memory', playing() == 3)
    check('  ... and stays while the memory does not change', playing() == 3)
    memory(3)
    check('  memory 3 has no kit: keeps kit 3', playing() == 3)
    memory(2)
    check('  memory 2 -> stock', playing() == 0)
    send_cc(3)
    check('  the SAME CC value again (new message) still wins -> kit 3', playing() == 3)
    memory(4)
    check('  memory 4 -> kit 3', playing() == 3)
    memory(1)
    check('  back to memory 1 -> kit 2', playing() == 2)
    memory(5)
    check('  memory 5 -> kit 9 (does not exist): stock', playing() == 0)
    memory(1)
    playing()
    send_cc(0)
    check('  kit CC = 0 -> stock', playing() == 0)
    w32(DATA2, 99)
    check('  memory number out of range (99): ignored', playing() == 0)
    w32(DATA2, 0xFFFFFFFF)
    check('  memory number -1: ignored', playing() == 0)
    memory(4)
    check('  then a real change works again (memory 4 -> kit 3)', playing() == 3)
    maxins = 0
    for i in range(22):
        call(i)
        maxins = max(maxins, cnt[0])
    memory(2)
    for i in range(22):
        call(i)
        maxins = max(maxins, cnt[0])
    check('cost per drum note < %d instructions' % 90, maxins < 90)

    # ---- reload (storage mode) keeps working; a bad memory-table offset only drops the table
    memory(1)
    check('reload with the memory table: memory 1 -> kit 2 at the next note', load(sd) and playing() == 2)

    def sd_with(src, changes):
        b = bytearray(src)
        for off, val in changes:
            struct.pack_into('<I', b, off, val & 0xFFFFFFFF)
        return bytes(b)

    for name, off in (('past the end', len(sd) - 50), ('wraps', 0xFFFFFF00),
                      ('reaching the top of memory (+100 wraps)', (0xFFFFFFA0 - bk.KR) & 0xFFFFFFFF), ('not 4-aligned', bk.HDR + 3 * 88 + 2),
                      ('inside the kit table', bk.HDR)):
        load(sd_with(sd, [(12, off)]))
        send_cc(1)
        memory(4)
        check('memory-table offset %s: kits still load, table ignored (CC kit 1 stays)' % name,
              st(32) == 1 and st(16) == 0 and playing() == 1)

    # ---- the card-file checks from before
    first = sd_rows[0][0]
    bad = [('bad magic', sd_with(sd, [(0, 0x58585858)])), ('truncated', sd[:-1000]),
           ('entry past the end', sd_with(sd, [(16, bk.KR + len(sd) + 64)])), ('entry not 4-aligned', sd_with(sd, [(16, first + 2)])),
           ('entry inside the table', sd_with(sd, [(16, bk.KR + 16)])),
           ('entry wraps the address space', sd_with(sd, [(16, 0xFFFFFFE0)])),
           ('first chunk not 16 bytes', sd_with(sd, [(first - bk.KR + 16, 18)])),
           ('no data chunk', sd_with(sd, [(first - bk.KR + 36, 0x61746165)])),
           ('huge data size', sd_with(sd, [(first - bk.KR + 40, 0x7FFFFFF0)])), ('0 kits', sd_with(sd, [(8, 0)])),
           ('128 kits', sd_with(sd, [(8, 128)]))]
    for name, f in bad:
        load(sd)
        ok = load(f)
        send_cc(2)
        memory(1)
        check('bad card file (%s): stock everywhere' % name, ok and st(24) == 0 and playing() == 0)
    load(sd + bytes(bk.POOL - bk.KR))
    check('oversized card file: loads, pool untouched', st(24) == len(sd) and
          bytes(uc.mem_read(bk.POOL, 0x64000000 - bk.POOL)) == bytes([0x5A]) * (0x64000000 - bk.POOL))
    check('sound chip mailbox never written', bytes(uc.mem_read(0x40109000, 0x1000)) == bytes([0x33]) * 0x1000)
    # ===== PITCH: sounds stored at a lower rate, hold or interpolate =====
    FAST_SRC, FAST_LEN = 0x6017FE44, 0x16038
    uc.mem_write(0x01000300, plain[FAST_SRC - B:FAST_SRC - B + FAST_LEN])      # what the startup copy leaves in fast RAM
    uc.mem_write(0x01016400, bytes(rng.getrandbits(8) for _ in range(0x01017E00 - 0x01016400)))   # power-on leftovers
    w32(0x6017F6A8, 22)                                                          # number of waves (set by FUN_6005b7ec)
    VOICES = 0x2000B0B8
    uc.mem_write(VOICES, bytes(4 * 0x40))
    fast, mark, magic, note, entry, callb = bk.pitch_parts()
    check('pitch: fast reader entry patched (b.w to the gap) in the startup copy',
          bytes(uc.mem_read(bk.READER, 4)) == entry)
    check('pitch: the gap does not hold the reader before the first note', bytes(uc.mem_read(bk.FAST_RUN, len(fast))) != fast)

    def pwav(samples, rate, interp=False):
        return bk.wav_pcm(struct.pack('<%dh' % len(samples), *samples), rate, interp)

    rnd = [rng.randint(-30000, 30000) for _ in range(40)]
    SOUNDS = {0: pwav(rnd, 44100), 1: pwav(rnd, 22050), 2: pwav(rnd, 11025), 3: pwav(rnd, 22050, True),
              4: pwav(rnd, 11025, True), 5: pwav(rnd, 48000), 6: pwav(rnd, 33075), 9: pwav(rnd, 0), 10: pwav(rnd, 1)}
    pk, prow = bk.pack([{w: (d, 'x') for w, d in SOUNDS.items()}])
    check('pitch: card file with pitched sounds loads', load(pk) and st(24) == len(pk))
    send_cc(1)
    FUN_START = 0x6005B80C

    def note_on(voice, wave):
        uc.reg_write(UC_ARM_REG_SP, 0x20008000)
        regs = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8)
        for i, reg in enumerate(regs):
            uc.reg_write(reg, 0x33330000 + i)
        uc.reg_write(UC_ARM_REG_R0, voice)
        uc.reg_write(UC_ARM_REG_R1, wave)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        uc.emu_start(FUN_START | 1, SENT, count=200_000)
        assert all(uc.reg_read(reg) == 0x33330000 + i for i, reg in enumerate(regs)), 'note-on clobbered a register'
        return uc.reg_read(UC_ARM_REG_R0)

    vword = lambda v, off: struct.unpack('<I', bytes(uc.mem_read(VOICES + v * 0x40 + off, 4)))[0]
    OUT = 0x20009000
    fcount = [0]
    uc.hook_add(UC_HOOK_CODE, lambda u, a, s, x: fcount.__setitem__(0, fcount[0] + 1), begin=bk.FAST_RUN, end=bk.FAST_RUN + 0x100)

    def read_one(voice):
        uc.reg_write(UC_ARM_REG_SP, 0x20008000)
        regs = (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8)
        for i, reg in enumerate(regs):
            uc.reg_write(reg, 0x44440000 + i)
        uc.reg_write(UC_ARM_REG_R0, VOICES + voice * 0x40 + 8)
        uc.reg_write(UC_ARM_REG_R1, OUT)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        fcount[0] = 0
        uc.emu_start(bk.READER | 1, SENT, count=10_000)
        assert all(uc.reg_read(reg) == 0x44440000 + i for i, reg in enumerate(regs)), 'reader clobbered a register'
        assert uc.reg_read(UC_ARM_REG_SP) == 0x20008000
        r = uc.reg_read(UC_ARM_REG_R0)
        return (r if r < 0x80000000 else r - 0x100000000), struct.unpack('<i', bytes(uc.mem_read(OUT, 4)))[0], fcount[0]

    def play(voice, limit=400):
        out, maxi = [], 0
        for _ in range(limit):
            r, v, n = read_one(voice)
            maxi = max(maxi, n)
            if r < 0:
                return out, v, maxi
            out.append(v)
        return out, None, maxi

    def model(x, step, interp):
        """Python model of the fast reader: Q15 step, frac starts 0, pos advances by frac >> 15."""
        if step == 0:
            return list(x)
        out, pos, frac = [], 0, 0
        while pos < len(x):
            s0 = x[pos]
            if interp and pos + 1 < len(x):
                s0 = s0 + (((x[pos + 1] - s0) * frac) >> 15)
            out.append(s0)
            frac += step
            pos += frac >> 15
            frac &= 0x7FFF
        return out

    r = note_on(0, 0)
    check('pitch: first note copies the reader into the gap + sets the marker',
          r == 1 and bytes(uc.mem_read(bk.FAST_RUN, len(fast))) == fast and struct.unpack('<I', bytes(uc.mem_read(mark, 4)))[0] == magic)
    CASES = [(0, 'stock rate 44100', 0, False), (1, '22050 hold', 0x4000, False), (2, '11025 hold', 0x2000, False),
             (3, '22050 interpolate', 0x4000, True), (4, '11025 interpolate', 0x2000, True), (5, '48000 (above 44100) = normal', 0, False),
             (6, '33075 hold (3/4)', 0x6000, False), (9, 'rate 0 = normal', 0, False), (10, 'rate 1 = normal', 0, False)]
    cost = {}
    for v_wave, label, step, interp in CASES:
        note_on(1, v_wave)
        w = vword(1, 4)
        want_w = (step << 16) | (0x8000 if interp else 0)
        got, end_out, maxi = play(1)
        cost[label] = maxi
        check('pitch %s: step word %#x, output = model sample for sample (%d samples), then end' % (label, want_w, len(got)),
              w == want_w and got == model(rnd, step, interp) and end_out == 0)
    check('pitch: stock path <= 16 (the original reader is 13) and pitched <= 32 instructions per sample (fast RAM)',
          cost['stock rate 44100'] <= 16 and max(cost.values()) <= 32)
    # stock sounds (no card kit): step 0, plays exactly like the original reader
    send_cc(0)
    note_on(2, 7)
    check('pitch: a stock sound gets step 0', vword(2, 4) == 0)
    # a second note does not copy again; a different build's marker makes it copy
    before = bytes(uc.mem_read(bk.FAST_RUN, len(fast)))
    uc.mem_write(bk.POCKET_A[0], bytes([0xFF]) * 4)               # if it copied again, the gap would change
    note_on(3, 0)
    check('pitch: second note does not copy again', bytes(uc.mem_read(bk.FAST_RUN, len(fast))) == before)
    uc.mem_write(bk.POCKET_A[0], plain[bk.POCKET_A[0] - B:bk.POCKET_A[0] - B + 4])
    w32(mark, magic ^ 0x100)
    uc.mem_write(bk.FAST_RUN, bytes(8))
    note_on(3, 0)
    check('pitch: a stale marker (another build) makes it copy again', bytes(uc.mem_read(bk.FAST_RUN, len(fast))) == fast and
          struct.unpack('<I', bytes(uc.mem_read(mark, 4)))[0] == magic)
    send_cc(1)
    return len(done), fails


def main():
    import json
    import rc505_cc_build as b
    import rc505_env as env
    import rc505_repack as rp
    cfg = json.load(open(os.path.join(env.RES, 'cc_map_default.json'), encoding='utf-8'))
    cfg['drum_kits'] = True
    plain, man, stock = b.build_plain(cfg)
    fw, cc = rp.build(stock, rp.encode(plain), len(plain)), man['drum_kits']['cc']
    n, bad = run_tests(plain, fw, cc)
    print('%d checks, %d failed %s' % (n, len(bad), bad))
    ok = not bad
    for m in MUTATIONS if 'mutate' in sys.argv else ():
        try:
            n, bad = run_tests(mutate(plain, m), fw, cc)
        except Exception as e:
            bad = [repr(e)]
        print('broken on purpose: %-8s %s' % (m, 'noticed (%s)' % bad[0][:90] if bad else 'NOT NOTICED'))
        ok = ok and bool(bad)
    print('ALL PASSED' if ok else 'FAILED')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
