"""Behavioural test of the CC layer (rc505_cc_build.py): runs the REAL patched FUN_60021a72 + our cave out of a built image in
Unicorn. The firmware helpers it calls are replaced by logging stubs; the parameter descriptors are the firmware's own
static table (in the image); the CC mailbox is plain memory at the address the firmware uses.

For EVERY CC number, several values and several "current value" situations it compares what the code did with a small
independent model of what it should do; then every one of the 808 parameter ids through the by-number path.

    py test_cc_layer.py <out_dir>            (the folder rc505_cc_build.py wrote)        Import: run_tests(img, manifest)
Exit code 0 and "ALL PASS" = good. What this cannot show: that the real helpers behave on the unit as read from the code
(that part was seen on the unit 2026-11-15: tempo set by number, measured on its MIDI clock).
"""
import json
import os
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import *

import rc505_paramdb as pdb

FUNC, SENT, STORE, EVT, STACK_TOP, PAGE = 0x60021A72, 0x60190000, 0x70000000, 0x20009000, 0x20008000, 7
NAMES = {0x60022860: 'store', 0x60026738: 'uistore', 0x60085DF0: 'init', 0x6004C5A4: 'open', 0x6004C600: 'open_area', 0x600482D4: 'get',
         0x60027EAE: 'set', 0x60047AAC: 'curpage', 0x60070E84: 'redraw_if', 0x600482EC: 'destruct',
         0x600269EA: 'assign_source', 0x60022754: 'pc_event', 0x600484D0: 'ASSERT',
         0x600477AA: 'mrange', 0x6004775E: 'mget', 0x600474A2: 'mset', 0x60047746: 'lrange', 0x60047718: 'lget', 0x6004748C: 'lset'}
PRESET = {UC_ARM_REG_R4: 0x44444444, UC_ARM_REG_R5: 0x55555555, UC_ARM_REG_R6: 0x66666666, UC_ARM_REG_R7: 0x77777777,
          UC_ARM_REG_R8: 0x88888888, UC_ARM_REG_R9: 0x99999999, UC_ARM_REG_R10: 0xAAAAAAAA, UC_ARM_REG_R11: 0xBBBBBBBB}


# (min, max, beat-loop settings offered) as the looper might report them: empty track, recorded track, partial beat
# loops, beat loops only, a range that misses the map's from..to entirely, one with a huge max
LOOPER_RANGES = [(-7, 16, [1] * 6), (1, 8, [0] * 6), (-7, 4, [1, 0, 1, 0, 0, 1]), (-5, 0, [0, 1, 1, 0, 1, 1]),
                 (40, 60, [1] * 6), (-6, 25362, [0, 0, 0, 0, 0, 1]), (0, 99, [1] * 6)]


def scale(lo, hi, v):
    return lo + ((hi - lo + 1) * v >> 7) if hi >= lo else lo - ((lo - hi + 1) * v >> 7)


def run_tests(img, man, db=None):
    """-> (number of checks, list of failure lines)."""
    db = db or pdb.load()
    ADR = man['address']
    MAILBOX = int(man['mailbox'], 16)
    CCMAP = {int(k): v for k, v in man['cc'].items()}
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(0x60000000, 0x400000)
    uc.mem_map(0x20000000, 0x20000)
    uc.mem_map(0x70000000, 0x10000)
    uc.mem_map(MAILBOX & ~0xFFF, 0x2000)
    VS_CC = man.get('varispeed_cc')
    VS_MB, VS_OFF, MB_SENTINEL = 0x40109F80, 0x4F460000, 0x5A5A5A5A   # varispeed's switch word (rc505_varispeed.MB / SWITCH_OFF)
    uc.mem_map(VS_MB & ~0xFFF, 0x1000)
    state = {}
    failures = []
    checks = [0]

    def hook(u, addr, size, ud):
        name = NAMES[addr]
        a = [u.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)]
        state['log'].append((name, a, u.reg_read(UC_ARM_REG_SP)))
        ret = 0
        if name == 'store':
            ret = STORE
        elif name == 'uistore':
            ret = 0x70008000
        elif name == 'init':
            u.mem_write(a[0], struct.pack('<III', 0xA5A5A5A5, 0, 0))
        elif name == 'get':
            # the second get of a run can only be the patch asking for the TRACK FX mode
            is_mode = any(e[0] == 'get' for e in state['log'][:-1])
            u.mem_write(a[2], struct.pack('<i', state['mode'] if is_mode else state['current']))
            ret = 1
        elif name == 'set':
            ret = state['set_ok']
        elif name == 'curpage':
            ret = PAGE
        elif name == 'mrange':                           # looper: (track, &min, &max, avail[6])
            lo, hi, avail = state['looper_range']
            u.mem_write(a[1], struct.pack('<i', lo))
            u.mem_write(a[2], struct.pack('<i', hi))
            u.mem_write(a[3], bytes(avail))
        elif name == 'lrange':                           # (&min, &max)
            lo, hi, _ = state['looper_range']
            u.mem_write(a[0], struct.pack('<i', lo))
            u.mem_write(a[1], struct.pack('<i', hi))
        elif name in ('mget', 'lget'):
            ret = state['current'] & 0xFFFFFFFF
        # scratch registers are the callee's to destroy: make sure the patch does not rely on them
        for r in (UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12):
            u.reg_write(r, 0xDEAD0000)
        u.reg_write(UC_ARM_REG_R0, ret)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

    for a in NAMES:
        uc.hook_add(UC_HOOK_CODE, hook, begin=a, end=a)

    def run(status, cc, value, current=0, set_ok=1, mailbox=None, ts=0x11223344, mode=1, looper_range=(-7, 16, [1] * 6)):
        state['looper_range'] = looper_range
        uc.mem_write(0x60000000, img)
        uc.mem_write(STORE, b'\0' * 0x60)
        uc.mem_write(STORE + 0x28, struct.pack('<I', pdb.DESC_TABLE))
        uc.mem_write(MAILBOX, b'\0' * (129 * 8))
        for k, v in (mailbox or {}).items():
            uc.mem_write(MAILBOX + k * 8, bytes([v << 1]))
        uc.mem_write(EVT, bytes([0x1C, status, cc, value]) + struct.pack('<I', ts))
        uc.mem_write(VS_MB, struct.pack('<I', state.get('mb0', MB_SENTINEL)))
        uc.mem_write(VS_MB + 48, struct.pack('<I', 0x30000))         # w12: an over-budget run as a trip leaves it
        state.update(log=[], current=current, set_ok=set_ok, mode=mode)
        for r, v in PRESET.items():
            uc.reg_write(r, v)
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_R1, EVT)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        try:
            uc.emu_start(FUNC | 1, SENT, count=20000)
        except Exception as e:                           # a crash inside the patched code is a failure, not a test error
            return state['log'] + [('EMULATOR ' + repr(e), [0, 0, 0, 0], 0)], False
        clean = all(uc.reg_read(r) == v for r, v in PRESET.items()) and uc.reg_read(UC_ARM_REG_SP) == STACK_TOP \
            and uc.reg_read(UC_ARM_REG_PC) == SENT
        state['mb'] = struct.unpack('<I', uc.mem_read(VS_MB, 4))[0]
        state['w12'] = struct.unpack('<I', uc.mem_read(VS_MB + 48, 4))[0]
        if not (status == 0xB0 and cc == VS_CC) and (state['mb'] != state.get('mb0', MB_SENTINEL) or state['w12'] != 0x30000):
            failures.append('CC %d value %d wrote the varispeed mailbox (%#x %#x)' % (cc, value, state['mb'], state['w12']))
        return state['log'], clean

    def expect(log, pid, new, current, set_ok=1, mode=1):
        """The call sequence for 'parameter pid should become new' (new None = looked, did not write). The TRACK FX slot
        types are only written in the mode the firmware accepts them in (mode: 0 = multi, 1 = single)."""
        # the firmware has two accessors (read from its code, and learnt the hard way on the unit): 'open' is the
        # per-memory one and asserts on the system group; 'open_area' (group, area 0) is the one for the system group
        system = db[pid]['group'] == 2
        want = ['store', 'init', 'open_area' if system else 'open', 'get']
        guarded = pid in pdb.NEEDS_SINGLE or pid in pdb.NEEDS_MULTI
        allowed = not guarded or (mode != 0 if pid in pdb.NEEDS_SINGLE else mode == 0)
        if new is not None and new != current:
            if guarded:
                want += ['get']
            if allowed:
                want += ['set'] + (['curpage', 'redraw_if'] if set_ok and man['redraw'] else [])
        want += ['destruct']
        names = [e[0] for e in log]
        if names != want:
            return 'calls %s, wanted %s' % (names, want)
        if guarded and names.count('get') == 2:
            g = log[4][1]
            if not (g[0] == log[1][1][0] and g[1] == pdb.TRACK_FX_MODE):
                return 'mode get args %s' % g
            log = log[:4] + log[5:]                      # the rest is checked like any other parameter
            names = [e[0] for e in log]
        obj = log[1][1][0]
        if not (log[2][1][0] == obj and log[2][1][1] == STORE and log[2][1][2] == db[pid]['group']):
            return 'open args %s' % log[2][1]
        if system and log[2][1][3] != 0:
            return 'system group opened with area %s, must be 0' % log[2][1][3]
        if not (log[3][1][0] == obj and log[3][1][1] == pid):
            return 'get args %s' % log[3][1]
        if 'set' in names:
            s = log[4][1]
            if not (s[0] == obj and s[1] == pid and s[2] == new):
                return 'set(%#x, %d), wanted set(%#x, %d)' % (s[1], s[2], pid, new)
            if 'redraw_if' in names and log[6][1][0] != PAGE:
                return 'redraw page %s' % log[6][1][0]
        if log[-1][1][0] != obj:
            return 'destruct arg'
        if any(e[2] != STACK_TOP - 16 - 32 for e in log):
            return 'stack depth %s' % [hex(e[2]) for e in log]
        return ''

    def looper_values(ent, rng, measure):
        """The model: the values the menu knob would step through, clamped to the map's from..to."""
        mn, mx, avail = rng
        lo, hi = max(mn, ent['from']), min(mx, ent['to'])
        if not measure:
            return list(range(lo, hi + 1))
        return [v for v in range(lo, hi + 1) if v < -5 or v > 0 or avail[v + 5]]

    def expect_looper(log, ent, measure, vals, value, current):
        track = int(ent['key'][-1]) - 1 if measure else None
        names = [e[0] for e in log]
        rng_call, get_call, set_call = ('mrange', 'mget', 'mset') if measure else ('lrange', 'lget', 'lset')
        if not vals:
            return '' if names == [rng_call] else 'empty range: calls %s' % names
        new = vals[len(vals) * value >> 7]
        want = [rng_call, get_call] + ([set_call] + (['curpage', 'redraw_if'] if man['redraw'] else []) if new != current else [])
        if names != want:
            return 'calls %s, wanted %s (new %d)' % (names, want, new)
        if measure and (log[0][1][0] != track or log[1][1][0] != track):
            return 'range / get for track %s %s, wanted %d' % (log[0][1][0], log[1][1][0], track)
        if set_call in names:
            s = log[2][1]
            got = (s[0], struct.unpack('<i', struct.pack('<I', s[1]))[0]) if measure else struct.unpack('<i', struct.pack('<I', s[0]))[0]
            if got != ((track, new) if measure else new):
                return 'set %s, wanted %s' % (got, (track, new) if measure else new)
        if any(e[2] != STACK_TOP - 16 - 32 for e in log):
            return 'stack depth %s' % [hex(e[2]) for e in log]
        return ''

    def check(label, problem):
        checks[0] += 1
        if problem:
            failures.append('%s: %s' % (label, problem))

    # 1. assign CCs and program change: exactly the stock behaviour
    for cc in list(range(1, 32)) + list(range(64, 96)):
        idx = cc - 1 + 0x10 if cc < 32 else cc - 0x40 + 0x2F
        for value in (0, 99, 127):
            log, clean = run(0xB0, cc, value)
            ok = [e[0] for e in log] == ['uistore', 'assign_source'] and log[1][1] == [0x70008000, idx, value, 0x11223344]
            check('assign CC %d value %d' % (cc, value), '' if ok and clean else str(log))
    log, clean = run(0xC0, 5, 0)
    check('PC 5', '' if [e[0] for e in log] == ['pc_event'] and log[0][1][:3] == [1, 5, 0] and clean else str(log))
    log, clean = run(0xC0, 99, 0)
    check('PC 99 ignored', '' if not log and clean else str(log))

    # 2. every other CC: the fixed map, the five by-number CCs, or nothing
    others = [c for c in range(128) if not (1 <= c <= 31 or 64 <= c <= 95)]
    for cc in others:
        for value in (0, 1, 63, 64, 100, 127):
            ent = CCMAP.get(cc)
            if ent and ent['mode'] == 'looper':
                for rng in LOOPER_RANGES:
                    measure = ent['key'] != 'LOOPER/loop_length'
                    vals = looper_values(ent, rng, measure)
                    for current in sorted({vals[0] if vals else 0, vals[-1] if vals else 0, -7, 3}):
                        log, clean = run(0xB0, cc, value, current=current, looper_range=rng)
                        check('looper CC %d (%s) value %d range %s current %d' % (cc, ent['key'], value, rng, current),
                              expect_looper(log, ent, measure, vals, value, current) or ('' if clean else 'registers / stack not restored'))
            elif ent:
                p = db[ent['id']]
                lo, hi = ent['from'], ent['to']
                for current in sorted({lo, hi, p['default'], p['min'], p['max']}):
                    if ent['mode'] == 'toggle':
                        new = None if value < 64 else (lo if current == hi else hi)
                    else:
                        new = scale(lo, hi, value)
                    for mode in (0, 1):
                        log, clean = run(0xB0, cc, value, current=current, mode=mode)
                        check('map CC %d (%s) value %d current %d mode %d' % (cc, ent['key'], value, current, mode),
                              expect(log, p['id'], new, current, mode=mode) or ('' if clean else 'registers / stack not restored'))
            elif cc == VS_CC:
                for before in (MB_SENTINEL, 0, VS_OFF):                   # from on, off, or anything (a trip, power-on noise)
                    state['mb0'] = before
                    log, clean = run(0xB0, cc, value)
                    want = 0 if value >= 64 else VS_OFF
                    want12 = 0 if value >= 64 else 0x30000                 # ON clears the over-budget run, OFF leaves it
                    check('varispeed CC %d value %d (word was %#x)' % (cc, value, before),
                          '' if not log and clean and state['mb'] == want and state['w12'] == want12 else
                          'calls %s clean %s word %#x w12 %#x, wanted %#x %#x' % (
                              [e[0] for e in log], clean, state['mb'], state['w12'], want, want12))
                state.pop('mb0')
            elif cc in (ADR['set_scaled'], ADR['set_exact']):
                continue                                                   # section 3
            else:
                log, clean = run(0xB0, cc, value, mailbox={ADR['select_hi']: 0, ADR['select_lo']: 1})
                check('unmapped CC %d value %d does nothing' % (cc, value), '' if not log and clean else str(log))
    if CCMAP:
        first = sorted(CCMAP)[0]
        ent = CCMAP[first]
        log, clean = run(0xB0, first, 127, current=-999, set_ok=0)
        new = ent['to'] if ent['mode'] == 'toggle' else scale(ent['from'], ent['to'], 127)
        check('refused set: no redraw, still closes', expect(log, ent['id'], new, -999, set_ok=0) or ('' if clean else 'not clean'))

    # 3. any parameter by number: every id plus samples beyond the list, scaled and exact
    for pid in list(range(pdb.MAX_ID + 1)) + [pdb.MAX_ID + 1, 0x3FF, 0x1000, 0x3FFF]:
        box = {ADR['select_hi']: pid >> 7, ADR['select_lo']: pid & 127}
        p = db[pid] if pid <= pdb.MAX_ID else None
        for value in (0, 64, 127):
            for mode in (0, 1):
                log, clean = run(0xB0, ADR['set_scaled'], value, current=-1, mailbox=box, mode=mode)
                if p is None or p['blocked']:
                    check('by number %#x scaled: refused' % pid, '' if not log and clean else str(log))
                else:
                    check('by number %#x (%s) scaled %d mode %d' % (pid, p['key'], value, mode),
                          expect(log, pid, scale(p['min'], p['max'], value), -1, mode=mode) or ('' if clean else 'not clean'))
        if p is None or p['blocked']:
            log, clean = run(0xB0, ADR['set_exact'], 1, mailbox={**box, ADR['value_hi']: 0})
            check('by number %#x exact: refused' % pid, '' if not log and clean else str(log))
            continue
        for exact in sorted({p['min'], p['max'], p['default'], (p['min'] + p['max']) // 2}):
            if exact > 0x3FFF:
                continue
            for mode in (0, 1):
                log, clean = run(0xB0, ADR['set_exact'], exact & 127, current=-1, mailbox={**box, ADR['value_hi']: exact >> 7}, mode=mode)
                check('by number %#x (%s) exact %d mode %d' % (pid, p['key'], exact, mode),
                      expect(log, pid, exact, -1, mode=mode) or ('' if clean else 'not clean'))
            log, clean = run(0xB0, ADR['set_exact'], exact & 127, current=exact, mailbox={**box, ADR['value_hi']: exact >> 7})
            check('by number %#x exact %d already there: no write' % (pid, exact), expect(log, pid, exact, exact) or ('' if clean else 'not clean'))
        for bad in (p['min'] - 1, p['max'] + 1):
            if 0 <= bad <= 0x3FFF:
                log, clean = run(0xB0, ADR['set_exact'], bad & 127, mailbox={**box, ADR['value_hi']: bad >> 7})
                check('by number %#x exact %d out of range: nothing opened' % (pid, bad),
                      '' if [e[0] for e in log] == ['store'] and clean else str(log))
    return checks[0], failures


if __name__ == '__main__':
    outdir = sys.argv[1]
    n, bad = run_tests(open(os.path.join(outdir, 'patched_plain_60000000.bin'), 'rb').read(),
                       json.load(open(os.path.join(outdir, 'manifest.json'))))
    for line in bad[:40]:
        print('FAIL ' + line)
    print('%d checks, %s' % (n, 'ALL PASS' if not bad else '%d FAILED' % len(bad)))
    sys.exit(1 if bad else 0)
