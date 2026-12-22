"""Behavioural test of the varispeed patch (rc505_varispeed.py), in Unicorn, using the firmware's OWN code:
  - FUN_600548aa (segment setup, SDRAM) incl. its jump-table builders FUN_60054758 / FUN_600544cc,
  - the copier FUN_0100b878 entered through its real callers FUN_0100ba50 (write) / FUN_0100ba54 (count only),
  - FUN_0100b48e (frame lookup) and the stock mixing kernels, all run from a fast-RAM copy made the way the boot does it.
Nothing is stubbed except the assert handlers (any call = failure).

Checks:
  A. STOCK EQUIVALENCE: for segments the patch must leave alone (S == L; stretched with the switch OFF; stretched with the
     0x10 / 0x20 / 0x40 modes) the patched image gives byte-identical audio and stream state to the stock image.
  B. VARISPEED: stretched segments, ratios 0.36 .. 2.8, forward / reverse, fade in / out, source split in two pieces at
     several points, write and count-only calls mixed, odd block sizes: exactly L frames, every call returns what it
     produced, output == an independent Python model sample for sample, source never read outside [0, S), stream state
     (out pos, frames left, source pos) as expected, mailbox counters.
  C. PITCH: a sine of known period comes out with period x L / S.
Usage: py test_varispeed.py            (needs the stock RC505PRG.BIN via rc505_env, unicorn, keystone, capstone)
Exit 0 + "ALL PASS" = good. Import: run_all(stock_plain, patched_plain) -> (checks, failures).
"""
import math
import random
import struct
import sys

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE, UcError
from unicorn.arm_const import *

import rc505_varispeed as vs

SENT = 0x60190000
STACK_TOP = 0x20018000
P_ADDR, MSG_ADDR, DESC_ADDR = 0x20010000, 0x20010200, 0x20010300
SRC_A, SRC_B, OUT = 0x30000000, 0x30400000, 0x30800000
ASSERTS = (0x600429FC, 0x600484D0, 0x0100B3EE - 0x0100B3EE + 0x600429FC)


_MPU_CACHE = {}


def mpu_regions(plain):
    """Run the firmware's own MPU setup (FUN_600003a0) in Unicorn and record the regions it programs:
    -> {region: (base, size, ap, xn, enabled)}. The one call it makes first (0x60046160) is skipped."""
    key = hash(bytes(plain[:0x200000]))
    if key in _MPU_CACHE:
        return _MPU_CACHE[key]
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(0x60000000, 0x400000)
    uc.mem_write(0x60000000, bytes(plain))
    uc.mem_map(0x20000000, 0x20000)
    uc.mem_map(0xE000E000, 0x1000)
    uc.mem_map(0x01000000, 0x30000)
    uc.mem_write(vs.GAP, b'\xa5' * (vs.GAP_END - vs.GAP))       # a stale copy + marker from before a warm reset
    fast_, wrap_, lay_ = vs.assemble()
    uc.mem_write(lay_['mark'], struct.pack('<I', vs.GAP_MAGIC))
    regs = {}
    cur = {'rnr': 0}

    def w(u, access, addr, size, value, ud):
        if addr == 0xE000ED98:
            cur['rnr'] = value
        elif addr == 0xE000ED9C:
            regs.setdefault(cur['rnr'], {})['rbar'] = value
        elif addr == 0xE000EDA0:
            regs.setdefault(cur['rnr'], {})['rasr'] = value
        elif addr == 0xE000ED94:
            cur['ctrl'] = value

    uc.hook_add(UC_HOOK_MEM_WRITE, w, begin=0xE000ED90, end=0xE000EDBF)
    uc.hook_add(UC_HOOK_CODE, lambda u, a, sz, d: u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR)),
                begin=0x60046160, end=0x60046160)
    uc.reg_write(UC_ARM_REG_SP, 0x20010000)
    uc.reg_write(UC_ARM_REG_LR, SENT | 1)
    uc.emu_start(0x600003A1, SENT, count=10000)
    out = {}
    for n, r in regs.items():
        rasr = r.get('rasr', 0)
        out[n] = (r.get('rbar', 0) & ~0x1F, 1 << (((rasr >> 1) & 0x1F) + 1), (rasr >> 24) & 7, (rasr >> 28) & 1, rasr & 1)
    assert cur.get('ctrl') == 1, 'MPU not enabled by the setup'
    out['marker_after_boot'] = struct.unpack('<I', bytes(uc.mem_read(lay_['mark'], 4)))[0]
    _MPU_CACHE[key] = out
    return out


def mpu_lookup(regions, addr):
    for n in sorted((k for k in regions if isinstance(k, int)), reverse=True):
        base, size, ap, xn, en = regions[n]
        if en and base <= addr < base + size:
            return regions[n]
    return None


class Rig:
    def __init__(self, plain):
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(0x60000000, 0x400000)
        uc.mem_write(0x60000000, bytes(plain))
        uc.mem_map(0x01000000, 0x30000)
        uc.mem_write(vs.FAST_RUN, bytes(plain[vs.FAST_IMG - 0x60000000: vs.FAST_IMG - 0x60000000 + vs.FAST_LEN]))
        uc.mem_map(0x20000000, 0x20000)
        uc.mem_map(0x40100000, 0x80000)          # DSP memory incl. the region-1 mailbox
        uc.mem_map(0xE0000000, 0x100000)         # DWT / DEMCR (cycle counter reads 0 here)
        uc.mem_map(0x30000000, 0xC00000)
        self.asserts = []
        for a in (0x600429FC, 0x600484D0):
            uc.hook_add(UC_HOOK_CODE, self._assert, begin=a, end=a)
        self.reads = []
        self.watch = False
        # the unit's MPU, as the firmware programs it (v3d froze on the real one: a write into read-only fast RAM)
        self.mpu = mpu_regions(plain)
        self.mpu_faults = []

        def mw(u, access, addr, size, value, ud):
            r = mpu_lookup(self.mpu, addr)
            if r is None or r[2] not in (1, 2, 3):
                self.mpu_faults.append(('write', hex(addr)))
                u.emu_stop()

        def mx(u, addr, size, ud):
            r = mpu_lookup(self.mpu, addr)
            if r is None or r[3]:
                self.mpu_faults.append(('exec', hex(addr)))
                u.emu_stop()
        uc.hook_add(UC_HOOK_MEM_WRITE, mw, begin=0x01000000, end=0x0101FFFF)
        uc.hook_add(UC_HOOK_CODE, mx, begin=0x01000000, end=0x0101FFFF)
        uc.hook_add(UC_HOOK_MEM_READ, self._read, begin=SRC_A, end=SRC_B + 0x400000)

    @property
    def faults(self):
        return self.asserts + self.mpu_faults

    def _assert(self, u, addr, size, ud):
        self.asserts.append((hex(addr), u.reg_read(UC_ARM_REG_R0), hex(u.reg_read(UC_ARM_REG_LR))))
        u.emu_stop()

    def _read(self, u, access, addr, size, value, ud):
        if self.watch:
            self.reads.append(addr)

    def call(self, fn, *args):
        uc = self.uc
        regs = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)
        for r, v in zip(regs, args):
            uc.reg_write(r, v & 0xFFFFFFFF)
        for r in (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
                  UC_ARM_REG_R10, UC_ARM_REG_R11):
            uc.reg_write(r, 0x5A5A0000 + r)
        uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        uc.reg_write(UC_ARM_REG_LR, SENT | 1)
        uc.emu_start(fn | 1, SENT, count=20_000_000)
        for r in (UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8, UC_ARM_REG_R9,
                  UC_ARM_REG_R10, UC_ARM_REG_R11):
            assert uc.reg_read(r) == 0x5A5A0000 + r or self.asserts, 'callee-saved register %d clobbered' % r
        assert uc.reg_read(UC_ARM_REG_SP) == STACK_TOP or self.asserts, 'stack not balanced'
        return uc.reg_read(UC_ARM_REG_R0)

    def setup(self, frames, split, total_flags, msg_flags, L):
        """source frames (list of (l, r)), split = frames in piece 0 -> stream struct ready via the firmware's FUN_600548aa."""
        uc = self.uc
        raw = b''.join(struct.pack('<hh', l, r) for l, r in frames)
        uc.mem_write(SRC_A, raw[:split * 4])
        uc.mem_write(SRC_B, raw[split * 4:])
        S = len(frames)
        uc.mem_write(DESC_ADDR, struct.pack('<6I', SRC_A, split, SRC_B if S > split else 0, S - split, S, total_flags))
        uc.mem_write(P_ADDR, b'\0' * 0xA8)
        uc.mem_write(MSG_ADDR, struct.pack('<3I', DESC_ADDR, msg_flags, L))
        self.call(0x600548AA, P_ADDR, MSG_ADDR)

    def state(self):
        return list(struct.unpack('<42i', self.uc.mem_read(P_ADDR, 0xA8)))

    def play(self, sizes, dry_every=0):
        """call the copier block by block until the segment is done; returns (audio frames list, per-call returns)."""
        out, rets, k = [], [], 0
        while True:
            st = self.state()
            if st[5] <= 0:
                break
            n = sizes[k % len(sizes)]
            dry = dry_every and k % dry_every == dry_every - 1
            self.uc.mem_write(OUT, b'\x77' * (n * 4 + 8))
            r = self.call(0x0100BA54, P_ADDR, n) if dry else self.call(0x0100BA50, P_ADDR, n, OUT)
            if self.asserts or self.mpu_faults:
                return out, rets
            rets.append((n, r, dry))
            data = self.uc.mem_read(OUT, n * 4 + 8)
            if dry:
                out += [None] * r
                assert data == b'\x77' * (n * 4 + 8), 'count-only call wrote audio'
            else:
                out += [struct.unpack_from('<hh', data, 4 * j) for j in range(r)]
                assert data[r * 4:] == b'\x77' * (len(data) - r * 4), 'wrote past what it reported'
            k += 1
            if k > 100000:
                raise RuntimeError('segment never ended')
        return out, rets

    def mailbox(self):
        return struct.unpack('<15I', self.uc.mem_read(vs.MB, 60))

    def count_gap_exec(self):
        self.gap_exec = [0]
        self.uc.hook_add(UC_HOOK_CODE, lambda u, a, sz, d: self.gap_exec.__setitem__(0, self.gap_exec[0] + 1),
                         begin=vs.GAP, end=vs.GAP_END)

    def set_switch(self, off, budget=0xFFFF0000):
        """v4: power-up (0) = ON; only SWITCH_OFF is off. off='powerup' leaves both words 0 (built-in budget)."""
        v = 0 if off in (False, 'powerup') else 0x56520000 if off == 'junk' else vs.SWITCH_OFF
        self.uc.mem_write(vs.MB, struct.pack('<I', v))
        self.uc.mem_write(vs.MB + 40, struct.pack('<I', 0 if off == 'powerup' else budget))

    def fake_cycles(self, per_read):
        """every read of DWT_CYCCNT returns 'per_read' more than the last one (a list = a repeating pattern)"""
        st = {'v': 0, 'k': 0}
        pattern = per_read if isinstance(per_read, list) else [per_read]

        def h(u, access, addr, size, value, ud):
            st['v'] = (st['v'] + pattern[st['k'] % len(pattern)]) & 0xFFFFFFFF
            st['k'] += 1
            u.mem_write(vs.DWT_CYCCNT, struct.pack('<I', st['v']))
        self.uc.hook_add(UC_HOOK_MEM_READ, h, begin=vs.DWT_CYCCNT, end=vs.DWT_CYCCNT + 3)


def model(frames, L, flags):
    """independent model of what the patch should output."""
    S = len(frames)
    rev = flags & 4
    get = (lambda i: frames[S - 1 - i]) if rev else (lambda i: frames[i])
    step, rem = divmod(S, L)
    i, err, out = 0, 0, []
    for o in range(L):
        left = L - o
        # 0x10 (v4d): the last 128 frames are held back; the fade-out reference is the held-back count, and in the
        # tail 0x40 acts as a fade-out (FUN_0100b878)
        eff = left - 128 if flags & 0x10 and left > 128 else left
        fo = flags & 2 or (flags & 0x10 and flags & 0x40 and left <= 128)
        a = get(i)
        b = get(i + 1) if i + 1 < S else a
        f = (err * ((1 << 28) // L)) >> 16
        s = [a[c] + (((b[c] - a[c]) * f) >> 12) for c in (0, 1)]
        g = 128
        if flags & 1 and o < 128:
            g = o
        if fo and eff <= 128:
            g = eff - 1
        if g != 128:
            s = [(x * g) >> 7 for x in s]
        out.append(tuple(((x + 0x8000) & 0xFFFF) - 0x8000 for x in s))
        i += step
        err += rem
        if err >= L:
            err -= L
            i += 1
    assert i == S, (i, S)
    return out


def sine(S, period, amp=20000, phase=0.0):
    return [(int(amp * math.sin(2 * math.pi * j / period + phase)), int(-amp * 0.5 * math.sin(2 * math.pi * j / period + phase)))
            for j in range(S)]


def period_of(sig):
    ups = [j for j in range(1, len(sig)) if sig[j - 1] < 0 <= sig[j]]
    return (ups[-1] - ups[0]) / (len(ups) - 1) if len(ups) > 2 else None


def run_all(stock_plain, patched_plain, quick=False):
    checks, fail = [0], []

    def ok(cond, msg):
        checks[0] += 1
        if not cond:
            fail.append(msg)

    rnd = random.Random(1116)
    noise = lambda S: [(rnd.randint(-32768, 32767), rnd.randint(-32768, 32767)) for _ in range(S)]

    # ---- A: stock equivalence -----------------------------------------------------------------------------------------
    cases = []
    for S, L in ((1000, 1000), (3000, 2000), (2000, 3000), (9000, 6000), (5000, 12000)):
        for flags in (0, 1, 2, 3, 4):
            for switch_off in ((False,) if S == L else (True,)):
                cases.append((S, L, flags, switch_off))
    for S, L in ((3000, 2000), (2000, 3000)):
        for mf in (0x10, 0x10 | 1, 0x8 | 0x10):   # msg 0x10 -> stream 0x20 (chained): still left stock in v4d
            cases.append((S, L, mf, False))
    for S, L, flags, switch_off in cases:
        fr = noise(S)
        res = []
        for img in (stock_plain, patched_plain):
            rig = Rig(img)
            rig.set_switch(switch_off)
            rig.setup(fr, S // 3, 0, flags, L)
            st0 = rig.state()
            out, rets = rig.play([128, 37, 128, 1, 90], dry_every=4)
            res.append((out, rets, rig.state(), rig.faults, st0))
        tag = 'A S=%d L=%d flags=%#x off=%s' % (S, L, flags, switch_off)
        ok(res[0][3] == [] and res[1][3] == [], tag + ': assert hit %r %r' % (res[0][3], res[1][3]))
        ok(res[0][0] == res[1][0], tag + ': audio differs from stock')
        ok(res[0][1] == res[1][1], tag + ': call returns differ from stock')
        strip = lambda st: [st[0], st[1] & 0x7FFFFFFF] + st[2:]
        ok(strip(res[0][2]) == strip(res[1][2]), tag + ': stream state differs from stock')
        if flags & 0x18 and S != L:
            ok(res[1][4][1] & 0x30, tag + ': expected the firmware to set 0x10 / 0x20 (got %#x)' % res[1][4][1])
            ok(res[1][2][1] & 0x80000000 and not res[0][2][1] & 0x80000000 or res[1][2][1] == res[0][2][1],
               tag + ': sticky-stock bit')

    # ---- B: varispeed -------------------------------------------------------------------------------------------------
    ratios = [(3000, 2000), (2000, 3000), (2800, 1000), (1000, 2800), (4410, 4410 * 3 // 4), (777, 2161), (12000, 9001),
              (9001, 12000), (300, 129), (129, 300), (5, 200), (200, 5), (40000, 20000)]
    if quick:
        ratios = ratios[:4]
    n_seg = 0
    for S, L in ratios:
        for flags in (0, 1, 2, 3, 8, 9, 10, 11):          # msg 8 -> stream 0x10 (hold-back), +2 -> 0x40 (v4d)
            for rev in (0, 4):
                for split in sorted({S, max(1, S // 2), 1, S - 1} - {0}):
                    fr = noise(S)
                    rig = Rig(patched_plain)
                    rig.set_switch(False)
                    rig.setup(fr, split, rev, flags, L)
                    st0 = rig.state()
                    tag = 'B S=%d L=%d flags=%#x rev=%d split=%d' % (S, L, flags, rev, split)
                    if not (st0[1] & 8) or st0[1] & 0x20:
                        ok(False, tag + ': firmware did not make a plain stretched segment (flags %#x)' % st0[1])
                        continue
                    rig.count_gap_exec()
                    rig.watch = True
                    out, rets = rig.play([128, 128, 50, 1, 127, 128], dry_every=3)
                    rig.watch = False
                    n_seg += 1
                    ok(rig.faults == [], tag + ': assert hit %r' % rig.asserts)
                    if rig.asserts:
                        continue
                    want = model(fr, L, st0[1])
                    ok(len(out) == L, tag + ': produced %d frames, want %d' % (len(out), L))
                    bad = [j for j, (x, y) in enumerate(zip(out, want)) if x is not None and x != y]
                    ok(not bad, tag + ': %d frames differ from the model, first at %s: %r vs %r' % (
                        len(bad), bad[:1], out[bad[0]] if bad else None, want[bad[0]] if bad else None))
                    # frame counts per call must match Roland's copier exactly (the track's crossfade state machine
                    # waits for exactly 128 left on 0x10 segments)
                    # (only where the stock copier is well-defined: its crossfade logic returns NEGATIVE counts for
                    # tiny slices, e.g. S=5 L=200 or S=129 L=300; real slices are thousands of frames)
                    if S >= 512 and L >= 512:
                        ref = Rig(stock_plain)
                        ref.setup(fr, split, rev, flags, L)
                        _, ref_rets = ref.play([128, 128, 50, 1, 127, 128], dry_every=3)
                        ok(rets == ref_rets, tag + ': per-call frame counts differ from the stock copier: %r vs %r' % (
                            [r for _, r, _ in rets][:12], [r for _, r, _ in ref_rets][:12]))
                    else:
                        lefts, done_ = [], 0
                        for n, r, _ in rets:
                            left = L - done_
                            want_r = min(n, left - 128) if (st0[1] & 0x10 and left > 128) else min(n, left)
                            lefts.append(r == want_r)
                            done_ += r
                        ok(all(lefts), tag + ': per-call frame counts break the hold-back rule')
                    ok(not (flags & 8) or st0[1] & 0x10, tag + ': expected the firmware to set 0x10 (got %#x)' % st0[1])
                    lo_ok = all((SRC_A <= a < SRC_A + split * 4) or (SRC_B <= a < SRC_B + (S - split) * 4) for a in rig.reads)
                    ok(lo_ok, tag + ': read outside the source')
                    st = rig.state()
                    ok(st[4] == L and st[5] == 0 and st[6] == S and st[7] == 0,
                       tag + ': end state out=%d left=%d src=%d err=%d' % (st[4], st[5], st[6], st[7]))
                    mb = rig.mailbox()
                    ratio = min((S << 12) // L, 0xFFFF) if S < 0x100000 else 0xFFFF
                    ok(mb[0] == 0 and mb[1] == 0x10000 and mb[2] == ratio << 16 and mb[7] == len(rets) << 16
                       and mb[3] == 0 and mb[4] == 0, tag + ': mailbox %r' % (mb,))
                    ok(rig.uc.mem_read(vs.DEMCR, 4)[3] & 1 and rig.uc.mem_read(vs.DWT_CTRL, 4)[0] & 1,
                       tag + ': cycle counter not enabled')
                    ok(mb[12] == 0 and mb[13] == 0x10000, tag + ': gap copy not reported (w12 %#x w13 %#x)' % (mb[12], mb[13]))
                    ok(rig.gap_exec[0] > 10 * L, tag + ': varispeed did not run from the fast-RAM gap (%d instr)' % rig.gap_exec[0])

    # ---- C: pitch -------------------------------------------------------------------------------------------------------
    for S, L in ((44100, 33075), (22050, 44100), (30000, 30000 * 90 // 120)):
        fr = sine(S, 100.0)
        rig = Rig(patched_plain)
        rig.set_switch(False)
        rig.setup(fr, S, 0, 0, L)
        out, rets = rig.play([128])
        per = period_of([x[0] for x in out])
        ok(per is not None and abs(per - 100.0 * L / S) < 0.05, 'C S=%d L=%d: period %s, want %.3f' % (S, L, per, 100.0 * L / S))
    # ---- D: budget trip + cycle reporting --------------------------------------------------------------------------------
    for per_read, budget, trips in ((0x40, 0xFFFF0000, False), (0x1000, 0x00080000, True)):
        S, L = 3000, 2000
        fr = noise(S)
        rig = Rig(patched_plain)
        rig.set_switch(False, budget)
        rig.fake_cycles(per_read)
        rig.setup(fr, S, 0, 0, L)
        out, rets = rig.play([128])
        mb = rig.mailbox()
        tag = 'D per_read=%#x budget=%#x' % (per_read, budget)
        ok(rig.faults == [] and len(out) == L, tag + ': segment did not complete')
        if trips:
            # v4b: the segment that tripped finishes as varispeed (mode locked at its start), the NEXT one is stock
            ok(mb[0] == vs.SWITCH_OFF and mb[11] == 0x10000, tag + ': expected exactly one trip and switch OFF, mailbox %r' % (mb,))
            ok(mb[7] == len(rets) << 16 and out == model(fr, L, 8), tag + ': tripped segment should finish as varispeed')
            ref = Rig(stock_plain)
            ref.setup(fr, S, 0, 0, L)
            stock_out, _ = ref.play([128])
            rig.setup(fr, S, 0, 0, L)
            out2, _ = rig.play([128])
            ok(out2 == stock_out and rig.mailbox()[11] == 0x10000, tag + ': segment after the trip should be stock')
        else:
            ok(mb[0] == 0 and mb[11] == 0 and mb[7] == len(rets) << 16, tag + ': mailbox %r' % (mb,))
            ok(mb[5] == mb[8] and mb[5] == (per_read >> 4) << 16, tag + ': cycle words %r' % (mb[5:9],))
            ok(mb[9] != 0 or per_read * 2 * len(rets) < 0x10000, tag + ': no CYCCNT snapshot')
    for per_read, trips in ((0x4000, False), (0x8000, True)):      # call cost = 2 reads apart: 0x8000 / 0x10000 cycles
        S, L = 3000, 2000
        fr = noise(S)
        rig = Rig(patched_plain)
        rig.set_switch('powerup')
        rig.fake_cycles(per_read * 4)
        rig.setup(fr, S, 0, 0, L)
        out, rets = rig.play([128])
        mb = rig.mailbox()
        tag = 'D built-in budget, per_read=%#x' % (per_read * 4)
        ok(rig.faults == [] and len(out) == L, tag + ': segment did not complete')
        ok((mb[11] == 0x10000 and mb[0] == vs.SWITCH_OFF) if trips else (mb[11] == 0 and mb[0] == 0),
           tag + ': trips %#x switch %#x (default budget %#x)' % (mb[11], mb[0], vs.DEFAULT_BUDGET))
        ok(out == model(fr, L, 8), tag + ': this segment should play varispeed to its end')
    # v4c: a trip needs 3 over-budget calls IN A ROW (an interrupt inside one call must not trip it)
    small, big = 0x100, 0x200000                                   # 16 / 131072 units of 16 cycles
    for pattern, trips, label in (([small, big, small, small], False, 'every other call over budget'),
                                  ([small, big, small, big, small, small], False, 'two in a row'),
                                  ([small, big], True, 'every call over budget')):
        S, L = 3000, 2000
        fr = noise(S)
        rig = Rig(patched_plain)
        rig.set_switch('powerup')
        rig.fake_cycles(pattern)
        rig.setup(fr, S, 0, 0, L)
        out, rets = rig.play([128])
        mb = rig.mailbox()
        tag = 'D v4c %s' % label
        ok(out == model(fr, L, 8), tag + ': segment should play varispeed to its end')
        ok((mb[11] == 0x10000 and mb[0] == vs.SWITCH_OFF) if trips else (mb[11] == 0 and mb[0] == 0),
           tag + ': trips %#x switch %#x run %#x' % (mb[11], mb[0], mb[12]))
    # ---- E: fast-RAM gap (v4: copied on first use, no empty-check) -------------------------------------------------------
    import struct as _st
    S, L = 3000, 2000
    fr = noise(S)
    # power-up state: RAM noise in the gap, all mailbox words 0 -> varispeed from the first stretched call
    rig = Rig(patched_plain)
    rig.set_switch('powerup')
    noise_words = [rnd.getrandbits(32) for _ in range((vs.GAP_END - vs.GAP) // 4)]
    rig.uc.mem_write(vs.GAP, _st.pack('<%dI' % len(noise_words), *noise_words))
    rig.count_gap_exec()
    sd = [0]
    rig.uc.hook_add(UC_HOOK_CODE, lambda u, a, sz, d: sd.__setitem__(0, sd[0] + 1), begin=0x60000000, end=0x601FFFFF)
    rig.setup(fr, S, 0, 0, L)
    per_call, out = [], []
    while rig.state()[5] > 0:
        sd[0] = 0
        n = rig.call(0x0100BA50, P_ADDR, 128, OUT)
        per_call.append(sd[0])
        out += [_st.unpack_from('<hh', bytes(rig.uc.mem_read(OUT, n * 4)), 4 * j) for j in range(n)]
        if rig.faults:
            break
    mb = rig.mailbox()
    ok(rig.faults == [], 'E power-up: fault %r' % rig.faults)
    ok(out == model(fr, L, 8), 'E power-up: output is not the varispeed model')
    ok(mb[13] == 0x10000 and rig.gap_exec[0] > 10 * L, 'E power-up: not copied / not run from the gap (w13 %#x, %d instr)' % (
        mb[13], rig.gap_exec[0]))
    # cost per call (v3c overloaded the unit with per-call work): SDRAM code ~27 cycles / instruction on the unit, a block is
    # ~452,000 cycles. The first call copies the fast part once; every later call must stay tiny in SDRAM.
    ok(per_call[0] < 3000, 'E cost: first (copying) call ran %d SDRAM instructions' % per_call[0])
    ok(max(per_call[1:]) < 150, 'E cost: later calls ran up to %d SDRAM instructions' % max(per_call[1:]))
    # marker: a second segment must not copy again (overwrite the gap copy's tail word that the copy would restore)
    fast_, wrap_, lay_ = vs.assemble()
    rig.uc.mem_write(vs.MB + 52, _st.pack('<I', 0x7770000))
    rig.setup(fr, S, 0, 0, L)
    sd[0] = 0
    out2, _ = rig.play([128])
    ok(rig.mailbox()[13] == 0x7770000 and out2 == model(fr, L, 8), 'E marker: second segment copied the gap again')
    ok(bytes(rig.uc.mem_read(lay_['mark'] + 4, vs.GAP_END - lay_['mark'] - 4)) ==
       _st.pack('<%dI' % len(noise_words), *noise_words)[lay_['mark'] + 4 - vs.GAP:], 'E: wrote past the marker in the gap')
    # v4b: switching mid-segment must not change the current segment (v4 handed over mid-segment: a wrong note)
    ref = Rig(stock_plain)
    ref.setup(fr, S, 0, 0, L)
    stock_seg, _ = ref.play([128])
    for start_off in (False, True):
        r2 = Rig(patched_plain)
        r2.set_switch(start_off)
        r2.setup(fr, S, 0, 0, L)
        first = []
        for _ in range(3):
            n = r2.call(0x0100BA50, P_ADDR, 128, OUT)
            first += [_st.unpack_from('<hh', bytes(r2.uc.mem_read(OUT, n * 4)), 4 * j) for j in range(n)]
        r2.set_switch(not start_off)
        rest, _ = r2.play([128])
        want = stock_seg if start_off else model(fr, L, 8)
        ok(r2.faults == [] and first + rest == want, 'E mid-segment switch (started %s): segment changed mode halfway' % (
            'OFF' if start_off else 'ON'))
        r2.setup(fr, S, 0, 0, L)
        nxt, _ = r2.play([128])
        ok(nxt == (model(fr, L, 8) if start_off else stock_seg), 'E mid-segment switch: next segment did not follow the switch')
    # cost per call in the fast part too: fades and count-only calls must not fall back to the per-frame slow path
    for flags in (1, 2, 3):
        r3 = Rig(patched_plain)
        r3.set_switch('powerup')
        r3.setup(fr, S, 0, flags, L)
        cnt = [0]
        r3.uc.hook_add(UC_HOOK_CODE, lambda u, a, sz, d: cnt.__setitem__(0, cnt[0] + 1), begin=vs.GAP, end=vs.GAP_END)
        worst = 0
        k = 0
        while r3.state()[5] > 0:
            cnt[0] = 0
            if k % 3 == 2:
                r3.call(0x0100BA54, P_ADDR, 128)
                ok(cnt[0] < 400, 'E cost: count-only call ran %d instructions' % cnt[0])
            else:
                r3.call(0x0100BA50, P_ADDR, 128, OUT)
                if k:
                    worst = max(worst, cnt[0])
            k += 1
        ok(worst < 6000, 'E cost: worst fade-zone call ran %d instructions in the fast part (flags %d)' % (worst, flags))
    # switch OFF from the Pi: stock from the next call
    rig.set_switch(True)
    ref = Rig(stock_plain)
    ref.setup(fr, S, 0, 0, L)
    stock_out, _ = ref.play([128])
    rig.setup(fr, S, 0, 0, L)
    out3, _ = rig.play([128])
    ok(out3 == stock_out, 'E: switched OFF but not stock')
    # ---- F: MPU, as the firmware programs it -------------------------------------------------------------------------------
    reg = mpu_regions(patched_plain)
    ok(7 in reg and reg[7][:5] == (vs.MPU_R7_BASE, 0x2000, 3, 0, 1), 'F: region 7 not programmed as RW+X 8 KB: %r' % (reg.get(7),))
    for n, r in mpu_regions(stock_plain).items():
        if isinstance(n, int):
            ok(reg.get(n) == r, 'F: region %d changed by the patch: %r -> %r' % (n, r, reg.get(n)))
    ok(reg['marker_after_boot'] != vs.GAP_MAGIC, 'F: a stale copy marker survives boot (review #1): %#x' % reg['marker_after_boot'])
    ok(mpu_lookup(mpu_regions(stock_plain), vs.GAP)[2] in (5, 6, 7), 'F: sanity: stock MPU should make the gap read-only')
    return checks[0], fail, n_seg


def main():
    import rc505_env as env
    import rc505_repack as rp
    stock = env.load_stock()
    h, csz, chk, usz, comp = rp.read_block(stock, rp.APPLI)
    plain = rp.model_decode(comp, usz)[0]
    patched, man = vs.apply(plain)
    n, fail, segs = run_all(plain, patched, quick='--quick' in sys.argv)
    for f in fail[:40]:
        print('FAIL', f)
    print('%d checks, %d stretched segments played, %d failures' % (n, segs, len(fail)))
    print('ALL PASS' if not fail else 'FAILED')
    return 0 if not fail else 1


if __name__ == '__main__':
    sys.exit(main())
