"""Behavioural test of auto_double v2 (rc505_cc_build.py): runs the REAL fast-RAM FUN_0100f8c6 (where every new
recording's number of measures is settled) out of a built image, copied to its run address as the boot code does, in
Unicorn. Stubbed: only the settings-block getter FUN_01010f0c. Compared with a model of ALL of f8c6's rules (read from
its code): AUTO with no count -> the first loop's count A (Roland) or, with auto_double, 2 x max(A, longest other AUTO
count) capped at 16 x A; numbered counts rounded to fit A; count 1 kept; etc. Also checks FUN_0100f958 is stock bytes.

    py test_auto_double.py <out_dir> [--stock]     Import: run_tests(img, on, stock)  -> (checks, failures)
Exit 0 and "ALL PASS" = good. What this cannot show: that the looper keeps an AUTO track's count at 0 while it is empty
(read from FUN_01010428 / FUN_01010d28 / the memory defaults) -- the on-unit test settles it.
"""
import itertools
import os
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import *

B, RUN, IMGA, FUNC = 0x60000000, 0x01000300, 0x6017FE44, 0x0100F8C6
F0C = 0x01010F0C
F958, F958_END = 0x0100F958, 0x0100F9A8     # the v1 site's function: must be stock again
STATE, STACK_TOP, SENT = 0x20001000, 0x20008000, 0x20009000
PRESET = {UC_ARM_REG_R4: 0x44444444, UC_ARM_REG_R5: 0x55555555, UC_ARM_REG_R6: 0x66666666, UC_ARM_REG_R7: 0x77777777,
          UC_ARM_REG_R8: 0x88888888, UC_ARM_REG_R9: 0x99999999, UC_ARM_REG_R10: 0xAAAAAAAA, UC_ARM_REG_R11: 0xBBBBBBBB}


def stock_f8c6(n, A, mode, beat):
    """Roland's FUN_0100f8c6 (from its disassembly): -> (count, beat loop)."""
    if n < 2 or A == 0:
        if n == 0:
            return (A if mode == 0 and A else 0), 0
        return n, beat
    if A <= n:
        return ((n - 1) // A + 1) * A, 0
    if A % n == 0:
        return n, 0
    a = A
    while a % 2 == 0 and a >= 2 * n:
        a >>= 1
    return a, 0


def model(on, t, A, modes, beats, counts):
    n = counts[t]
    if on and n == 0 and modes[t] == 0 and A:
        longest = max([A] + [counts[i] for i in range(5) if i != t and modes[i] == 0])
        return min(2 * longest, 16 * A), 0
    return stock_f8c6(n, A, modes[t], beats[t])


def run_tests(img, on, stock):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(B, 0x400000)
    uc.mem_write(B, img[:0x400000])
    uc.mem_map(0x01000000, 0x20000)
    fast = img[IMGA - B:IMGA - B + 0x20000 - 0x300]
    uc.mem_write(RUN, fast)
    uc.mem_map(0x20000000, 0x10000)

    def hook(u, addr, size, ud):
        u.reg_write(UC_ARM_REG_R0, STATE)
        for r in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12):
            u.reg_write(r, 0xDEAD0000)          # the getter may destroy scratch registers
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook, begin=F0C, end=F0C)
    failures, checks = [], [0]

    checks[0] += 1
    o = IMGA - B + (F958 - RUN)
    if img[o:o + F958_END - F958] != stock[o:o + F958_END - F958]:
        failures.append('FUN_0100f958 is not stock (v1 hook left in?)')

    for t, A, case in itertools.product(range(5), (0, 1, 2, 3, 4, 6, 8, 16), range(48)):
        modes = [(case * 7 + i * 3 + t) % 3 for i in range(5)]
        modes[t] = (0, 0, 0, 1, 2, 0)[case % 6]
        beats = [(case + i) % 3 for i in range(5)]
        counts = [((case + 1) * (i + 2) * 5) % 37 for i in range(5)]
        if case % 4 == 0:
            counts = [A << (i % 5) for i in range(5)]
        if case % 3 == 0:
            counts[t] = 0                       # the usual case: an empty track about to record
        elif case % 3 == 1:
            counts[t] = (0, 1, 2, 3, 4, 5, 7, 8, 12, 16, 33)[case % 11]
        if case == 21:
            counts = [0] * 5                    # the first loop's own count not set
        if case == 30:
            counts = [0, 0, 0, 0, 0]
            counts[(t + 1) % 5] = 1000          # a huge other loop: the cap
        uc.mem_write(STATE, b'\0' * 0x88)
        uc.mem_write(STATE + 0x20, struct.pack('<I', A))
        for i in range(5):
            e = STATE + 0x24 + i * 0x14
            uc.mem_write(e + 2, bytes([modes[i], beats[i]]))
            uc.mem_write(e + 8, struct.pack('<I', counts[i]))
        for r, v in PRESET.items():
            uc.reg_write(r, v)
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        uc.reg_write(UC_ARM_REG_R0, t)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        want = model(on, t, A, modes, beats, counts)
        label = 'track %d A %d case %d (modes %s counts %s beat %d)' % (t, A, case, modes, counts, beats[t])
        checks[0] += 1
        try:
            uc.emu_start(FUNC | 1, SENT, count=5000)
        except Exception as e:
            failures.append('%s: EMULATOR %r' % (label, e))
            continue
        e = STATE + 0x24 + t * 0x14
        got = (struct.unpack('<I', uc.mem_read(e + 8, 4))[0], uc.mem_read(e + 3, 1)[0])
        others = [struct.unpack('<I', uc.mem_read(STATE + 0x24 + i * 0x14 + 8, 4))[0] for i in range(5) if i != t]
        clean = all(uc.reg_read(r) == v for r, v in PRESET.items()) and uc.reg_read(UC_ARM_REG_SP) == STACK_TOP \
            and uc.reg_read(UC_ARM_REG_PC) == SENT
        problems = []
        if got != want:
            problems.append('(count, beat) %s, wanted %s' % (got, want))
        if others != [counts[i] for i in range(5) if i != t]:
            problems.append('another track changed')
        if not clean:
            problems.append('registers / stack not restored')
        if problems:
            failures.append('%s: %s' % (label, '; '.join(problems)))
    return checks[0], failures


if __name__ == '__main__':
    out = sys.argv[1]
    img = open(os.path.join(out, 'patched_plain_60000000.bin'), 'rb').read()
    import rc505_env as env
    import rc505_repack as rp
    _, _, _, usz, comp = rp.read_block(env.load_stock(), rp.APPLI)
    n, bad = run_tests(img, on='--stock' not in sys.argv, stock=rp.model_decode(comp, usz)[0])
    for line in bad[:30]:
        print('FAIL ' + line)
    print('%d checks, %s' % (n, 'ALL PASS' if not bad else '%d FAILED' % len(bad)))
    sys.exit(1 if bad else 0)
