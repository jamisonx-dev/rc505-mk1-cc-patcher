"""RC-505 mk1 v2.01 firmware patcher: the direct CC layer.

What the patched firmware does (assign CCs 1-31 / 64-95 and everything else are untouched):

  1. FIXED MAP.  Any other CC can be tied to one parameter, the same in every memory. Per CC: the parameter, the range the
     0..127 sweep covers ("from".."to", may run backwards), and KNOB or TOGGLE behaviour (toggle: each press, value >= 64,
     flips the parameter between "from" and "to").
  2. ANY PARAMETER BY NUMBER (five CCs, numbers in the map's "address" section; defaults 115-119):
        SELECT HI   = parameter number / 128        SELECT LO = parameter number % 128
        SET SCALED  = value 0..127 spread over the parameter's whole range
        VALUE HI    = the exact value / 128         SET EXACT = the exact value % 128   (sets VALUE HI*128 + this)
     The three "remembered" CCs are read from the unit's own CC mailbox (it keeps the last value of every CC), so the
     patch holds no state. The unit handles pending CCs in CC-NUMBER order, not arrival order, and keeps only the LAST
     value per CC: send the remembered CCs first and leave ~20 ms before changing them again.
  Both paths: only parameters marked settable in rc505_paramdb are accepted (a bitmap in the patch; the ids that make the
  firmware halt are refused in the unit itself), the value is only written when it differs, an out-of-range exact value is
  ignored, and the screen is asked to redraw.

How it is done (addresses in the decompressed Appli image, base 0x60000000; every one is checked against the image below):
  HOOK 0x60021aa0 (in FUN_60021a72, where a CC outside 1-31 / 64-95 is dropped) -> b.w CAVE.
  CAVE 0x600530c2..0x60053674: four functions nothing refers to. Holds our routine, the 128 x 6-byte map
  and the 101-byte "settable" bitmap. Set path = exactly what the stock assign targets do: FUN_60022860 (store),
  FUN_60085df0 + FUN_6004c5a4 (open the id's group), FUN_600482d4 (get), FUN_60027eae (set), FUN_60070e84 (redraw request),
  FUN_600482ec (close + notify).

Usage:   py rc505_cc_build.py cc_map.json out_dir          (plain `py`: imports siblings; needs keystone-engine)
"""
import json
import os
import struct
import sys

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

import rc505_env as env
import rc505_kits as kits
import rc505_paramdb as pdb
import rc505_repack as rp

BASE = 0x60000000
HOOK = 0x60021AA0
HOOK_ORIG = bytes.fromhex('40381f28')             # subs r0,#0x40 ; cmp r0,#0x1f
RESUME = 0x60021AA6
CAVE = 0x600530C2
CAVE_END = 0x60053674
F_STORE = 0x60022860
F_INIT = 0x60085DF0
F_OPEN = 0x6004C5A4                               # (obj, store, group): the per-memory accessor, groups 0 and 1 ONLY
F_OPEN_AREA = 0x6004C600                          # (obj, store, group, area): the global-area accessor, group 2 (system)
F_GET = 0x600482D4
F_SET = 0x60027EAE
F_CURPAGE = 0x60047AAC
F_REDRAW_IF = 0x60070E84
F_DESTRUCT = 0x600482EC
# LOOPER targets (built 2026-11-18, NOT run on a unit yet): track MEASURE and PLAY OPTION LOOP LENGTH are the
# looper engine's state; the menu changes them by message through these helpers (hmi_external.cpp), never by the store.
F_MRANGE = 0x600477AA                             # (track 0-4, &min, &max, avail[6]): combined measure value range now
F_MGET = 0x6004775E                               # (track) -> combined value: -7 AUTO, -6 FREE, -5..0 beat loop, n measures
F_MSET = 0x600474A2                               # (track, value) -> looper message type 4
F_LRANGE = 0x60047746                             # (&min, &max) loop length range now
F_LGET = 0x60047718                               # () -> loop length, 0 = off (AUTO)
F_LSET = 0x6004748C                               # (value) -> looper message type 3
MODE_LOOPER = 0x4000                              # table word: 0x4000 | target (0-4 = track 1-5 measure, 5 = loop length)
LOOPER_TARGETS = {'measure1': 0, 'measure2': 1, 'measure3': 2, 'measure4': 3, 'measure5': 4, 'loop_length': 5}
LOOPER_DEFAULT_RANGE = {'measure': (-7, 16), 'loop_length': (0, 16)}
LOOPER_LIMITS = {'measure': (-7, 9999), 'loop_length': (0, 9999)}
# The map table holds only the CCs that can reach it (33-63, 96-127 + the reserved 32): 64 entries, not 128.
TABLE_CCS = list(range(32, 64)) + list(range(96, 128))
MAILBOX_LITERALS = (0x600205CC, 0x6002AA04)        # two literal-pool words that hold the CC mailbox address
ASSIGN_CCS = set(range(1, 32)) | set(range(64, 96))
RESERVED_CCS = {0, 32} | set(range(120, 128))      # bank select / channel mode: nobody checked what the unit does with them
DEFAULT_ADDRESS = {'select_hi': 115, 'select_lo': 116, 'set_scaled': 117, 'value_hi': 118, 'set_exact': 119}
MODE_TOGGLE = 0x8000
# OPTIONAL "DSP port always open" (cfg "dsp_port_open": true; added 2026-11-15). The hidden SysEx DSP port
# (F0 41 10 3C 11/12) only reaches the DSP task while byte 3 of the MIDI router's flag struct is set (router
# FUN_6001420a). FUN_6007d978 sets it at load from the saved EditorModeSw (parameter 0x335, group 3):
#   6007d9fe cbz r0 -> 6007da04 movs r1,#0 ; 6007da08 bl FUN_60014428(obj, r1)
# Patch: 6007da04 movs r1,#0 (0021) -> movs r1,#1 (0121), so the port opens at every load. Turning EditorModeSw
# off on the hidden page still closes it until the next load (FUN_60013f04 is left alone).
DSP_PORT_SITE = 0x6007DA04
DSP_PORT_ORIG = bytes.fromhex('0021')
DSP_PORT_NEW = bytes.fromhex('0121')
DSP_PORT_CONTEXT = (0x6007D9FE, bytes.fromhex('08b1012100e0'), 0x6007DA08, bytes.fromhex('96f70efd'))
# Firmware features besides the CC layer (2026-11-16). A map without the key gets the default, as on the unit
# runs (v4e, md5 2f7d522f = CC layer v4 + DSP port open + varispeed). "varispeed": rc505_varispeed.py (loops change pitch
# with the tempo instead of the pitch-holding stretch; ON at every boot, off / on from the Pi with sysex/vs_mail.py, which
# needs the DSP port open). Set a key to false to leave that feature out.
FEATURE_DEFAULTS = {'varispeed': True, 'dsp_port_open': True, 'auto_double': False, 'drum_kits': False}
# AUTO DOUBLE v2 (2026-11-18): new AUTO loops get 1-2-4-8-16 x the first loop, tempo from loop 1. Seen on the unit: the length
# is then FIXED (an early press does not end the loop). v1 hooked FUN_0100f958, a side path the normal record start never takes (it did nothing on the
# unit). The FUNNEL is fast-RAM FUN_0100f8c6(track): every new recording's length is settled there (via FUN_0100f938 from
# FUN_0100fa1a / FUN_01010148 / FUN_0101002e, and the "set measure" message FUN_01010dea). Its AUTO branch (track count 0)
# gives the track the AUTO count A (settings +0x20, the first loop's measures): the cut-off. v2 hooks exactly that branch:
# mode AUTO and A set -> 2 x max(A, the longest count among the OTHER AUTO tracks), never more than 16 x A. An AUTO track's
# count is non-zero only while it holds a loop (FUN_01010d28 sets it at loop end, FUN_01010428 clears it on a stopped
# recording, memory defaults are 0), so no track mask is needed. Every other branch of f8c6 (numbered tracks rounded to a
# multiple of A, etc.) is untouched; FUN_0100f958 stays stock. Tempo / loop sync still come from the first loop.
AD_RUN, AD_IMG = 0x01000300, 0x6017FE44           # fast-RAM code: run address <- image address (copied at boot)
AD_SITE = 0x0100F922                              # f8c6's AUTO branch (16 B) up to its shared store at 0x0100f932
AD_SITE_ORIG = bytes.fromhex('997819b9002818bf002201d100221046')
AD_RESUME = 0x0100F932                            # strb r2,[r3,#3] (beat loop) ; str r0,[r3,#8] (measures) ; pop
AD_F0C = 0x01010F0C                               # () -> this memory's settings block (0x88 B, tracks at +0x24, 0x14 each)
AD_POCKET_LIMIT = 0x6005358A                      # reserved from here on for a later feature
# in: r0 = A, r1 = 0 (the track's count), r3 = this track's settings entry. out: r0 = measures, r2 = 0 (beat loop), r3 kept.
AD_SRC = """
    push   {{r3, r4, r5, lr}}
    mov    r4, r3                   ; this track's entry
    ldrb   r1, [r3, #2]
    cbnz   r1, ad_zero              ; not AUTO: 0, as Roland
    cbz    r0, ad_zero              ; no first loop yet: 0, as Roland
    mov    r5, r0                   ; A
    movw   r3, #{f0_lo}
    movt   r3, #{f0_hi}
    blx    r3                       ; r0 = settings
    adds   r0, #0x24                ; track 1's entry
    add    r3, r0, #0x64            ; past track 5's
    mov    r1, r5                   ; longest so far: at least A
ad_loop:
    cmp    r0, r4
    beq    ad_next
    ldrb   r2, [r0, #2]
    cbnz   r2, ad_next              ; only AUTO tracks count
    ldr    r2, [r0, #8]
    cmp    r2, r1
    it     hi
    movhi  r1, r2
ad_next:
    adds   r0, #0x14
    cmp    r0, r3
    blo    ad_loop
    lsls   r0, r1, #1               ; twice the longest
    lsls   r2, r5, #4
    cmp    r0, r2
    it     hi
    movhi  r0, r2                   ; never more than 16 x A
    b      ad_done
ad_zero:
    movs   r0, #0
ad_done:
    movs   r2, #0
    pop    {{r3, r4, r5, pc}}
"""


def auto_double_apply(plain, at):
    """Write the AUTO-double routine at `at` (SDRAM) and the fast-RAM site that calls it. Returns (code bytes, manifest)."""
    lo = lambda v: hex(v & 0xFFFF)
    hi = lambda v: hex(v >> 16)
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code = bytes(ks.asm(strip_comments(AD_SRC.format(f0_lo=lo(AD_F0C | 1), f0_hi=hi(AD_F0C | 1))), at)[0])
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    ins = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB).disasm(code, at))
    assert sum(i.size for i in ins) == len(code), 'auto_double does not disassemble cleanly'
    starts = {i.address for i in ins}
    for i in ins:
        if i.mnemonic.startswith(('b', 'cb')) and not i.mnemonic.startswith(('bl', 'bx', 'bic', 'bfc', 'bfi')):
            t = int(i.op_str.split('#')[-1], 16)
            assert t in starts, 'auto_double branch at %#x leaves the routine' % i.address
    assert at + len(code) <= min(CAVE_END, AD_POCKET_LIMIT), 'auto_double does not fit before the pitch pocket'
    site = AD_IMG - BASE + (AD_SITE - AD_RUN)
    assert bytes(plain[site:site + 16]) == AD_SITE_ORIG, 'auto_double site is not the expected stock code'
    # ldr r1,[pc,#4] (PC = site+4 = ...926, aligned ...924, +4 = literal at site+6 = ...928) ; blx r1 ; b.n RESUME ; literal
    tramp = bytes(ks.asm('ldr r1, [pc, #4]\nblx r1\nb %#x' % AD_RESUME, AD_SITE)[0])
    tramp += struct.pack('<I', at | 1) + b'\x00\xbf' * 3      # 6 code + 4 literal + 6 nop (never run)
    assert len(tramp) == 16 and (AD_SITE + 6) % 4 == 0
    plain[site:site + 16] = tramp
    plain[at - BASE:at - BASE + len(code)] = code
    return code, {'version': 2, 'site': hex(AD_SITE), 'code': hex(at), 'code_bytes': len(code)}
# VARISPEED ON / OFF CC (2026-11-18, NOT run on a unit yet, so off by default). Map key "varispeed_cc": a free CC
# number, or null for none; missing = VARISPEED_CC_DEFAULT. Only built when varispeed is in. Value 64-127 = ON, 0-63 = OFF
# (stock stretch). It writes varispeed's own switch word (DSP mailbox w0, see rc505_varispeed.py) straight from the ARM,
# so it needs no DSP port; ON also clears a budget trip. Power-on stays ON. Takes effect from the next loop segment.
VARISPEED_CC_DEFAULT = None                       # suggested CC when you want it: 54
VS_MB = 0x40109F80                                # = rc505_varispeed.MB
VS_SWITCH_OFF = 0x4F460000                        # = rc505_varispeed.SWITCH_OFF
# first bytes of each firmware function we call, so a wrong image / address is caught at build time
EXPECT = {F_GET: '30b40d46', F_REDRAW_IF: '10b50446', HOOK - 0x2E: '70b54878',
          F_MRANGE: '2de9fc47', F_MGET: '10b50446', F_MSET: '11f1070f', F_LRANGE: '7cb50d46', F_LGET: '10b50021', F_LSET: '18b10146'}


# Runs with: r2 = map entry, r4 = target, r5 = CC value, sp+0..31 ours. Range = the entry's from..to (signed) clamped to
# what the looper allows NOW; a measure CC sweeps the list of allowed values in order (AUTO, FREE, the beat-loop
# settings the looper offers for this track, 1, 2, ... measures), the way the menu knob steps. Set only on a change.
LOOPER_SRC = """
    ldrsh  r0, [r2, #2]
    str    r0, [sp, #24]            ; from (signed)
    ldrsh  r0, [r2, #4]
    str    r0, [sp, #28]            ; to
    cmp    r4, #5
    bhi.w  fail
    beq    lp_len
    mov    r0, r4
    mov    r1, sp
    add    r2, sp, #4
    add    r3, sp, #8
    bl     {F_MRANGE}               ; sp+0 min, sp+4 max, sp+8..13 beat-loop settings available (value v -> sp+13+v)
    bl     clamp                    ; r0 = lo, r1 = hi (returns to fail itself if empty)
    sub    r2, r1, r0
    adds   r2, #1                   ; r2 = values in lo..hi
    mvn    r3, #4                   ; r3 = -5
cnt:
    cmp    r3, r0
    blt    cnt_next
    cmp    r3, r1
    bgt    cnt_done
    add    r12, sp, #13
    ldrb   r12, [r12, r3]
    cmp    r12, #0
    bne    cnt_next
    subs   r2, #1                   ; a beat-loop setting the looper does not offer
cnt_next:
    adds   r3, #1
    cmp    r3, #0
    ble    cnt
cnt_done:
    mul    r2, r2, r5
    asrs   r2, r2, #7               ; r2 = position in the list = count * cc / 128
    mov    r3, r0
walk:
    cmp    r3, #0
    bgt    walk_pos
    cmn    r3, #5
    blt    w_take                   ; AUTO / FREE
    add    r12, sp, #13
    ldrb   r12, [r12, r3]
    cmp    r12, #0
    beq    w_skip
w_take:
    cmp    r2, #0
    beq    picked
    subs   r2, #1
w_skip:
    adds   r3, #1
    b      walk
walk_pos:
    add    r3, r3, r2               ; measures: every value is offered
picked:
    str    r3, [sp, #16]
    mov    r0, r4
    bl     {F_MGET}
    ldr    r1, [sp, #16]
    cmp    r0, r1
    beq.w  fail
    mov    r0, r4
    bl     {F_MSET}
    b      l_redraw
lp_len:
    mov    r0, sp
    add    r1, sp, #4
    bl     {F_LRANGE}
    bl     clamp
    sub    r2, r1, r0
    adds   r2, #1
    mul    r2, r2, r5
    asrs   r2, r2, #7
    adds   r3, r0, r2
    str    r3, [sp, #16]
    bl     {F_LGET}
    ldr    r1, [sp, #16]
    cmp    r0, r1
    beq.w  fail
    mov    r0, r1
    bl     {F_LSET}
l_redraw:
""" + "{L_REDRAW}" + """
    b.w    fail
clamp:
    ldr    r0, [sp]                 ; called with bl: sp is still ours (no push)
    ldr    r1, [sp, #24]
    cmp    r0, r1
    it     lt
    movlt  r0, r1
    ldr    r1, [sp, #4]
    ldr    r2, [sp, #28]
    cmp    r1, r2
    it     gt
    movgt  r1, r2
    cmp    r0, r1
    it     le
    bxle   lr
    b.w    fail                     ; empty range: drop (lr is junk now, fail pops the real return)
"""


def cave_source(table, bitmap, mailbox, adr, redraw, vs_cc=None):
    lo = lambda v: hex(v & 0xFFFF)
    hi = lambda v: hex(v >> 16)
    vs = '' if vs_cc is None else """
    cmp    r0, #%d
    bne    not_vs
    ldrb   r3, [r1, #3]
    movw   r2, #%s
    movt   r2, #%s                  ; varispeed's switch word (DSP mailbox w0)
    movs   r0, #0                   ; 0 = ON (also clears a budget trip)
    cmp    r3, #64
    bhs    vs_on
    movt   r0, #%s                  ; SWITCH_OFF = Roland's stretch from the next segment
    str    r0, [r2]
    pop    {{r4, r5, r6, pc}}       ; nothing was pushed or reserved yet: same exit as fail
vs_on:
    str    r0, [r2]
    str    r0, [r2, #48]            ; w12 = over-budget run: left at >= 3 by a trip, would re-trip on one slow call
    pop    {{r4, r5, r6, pc}}
not_vs:""" % (vs_cc, lo(VS_MB), hi(VS_MB), hi(VS_SWITCH_OFF))
    src = """
    subs   r0, #0x40
    cmp    r0, #0x1f
    bhi    direct
    b.w    {RESUME}                 ; CC 64..95: the original code, untouched
direct:
    adds   r0, #0x40                ; r0 = CC number""" + vs + """
    ldrb   r5, [r1, #3]             ; r5 = CC value
    sub    sp, #32                  ; 0 accessor(12)  12 group  16 current  20 store  24 from  28 to
    cmp    r0, #{SET_SCALED}
    beq.w  a_scaled                 ; wide: they jump over the looper code (keystone trap, check_branches)
    cmp    r0, #{SET_EXACT}
    beq.w  a_exact
    cmp    r0, #0x7f
    bhi.w  fail                     ; written wide on purpose: see check_branches()
    subs   r0, #32
    bcc.w  fail                     ; CC 0 (bank select): nothing
    cmp    r0, #64
    it     hs
    subhs  r0, #32                  ; table index: CC 32-63 -> 0-31, CC 96-127 -> 32-63 (64-95 never get here)
    movw   r2, #{tlo}
    movt   r2, #{thi}
    add    r0, r0, r0, lsl #1
    add    r2, r2, r0, lsl #1       ; map entry = table + index * 6
    ldrh   r4, [r2]
    ldrh   r0, [r2, #2]
    str    r0, [sp, #24]
    ldrh   r0, [r2, #4]
    str    r0, [sp, #28]
    lsrs   r6, r4, #14              ; r6 = mode: 0 knob, 1 looper, 2 toggle (3 = unmapped, id check below throws it out)
    ubfx   r4, r4, #0, #14          ; r4 = parameter id (looper: the target)
    cmp    r6, #1
    bne.w  have_id
""" + LOOPER_SRC + """
a_exact:
    movs   r6, #1
    b      addr
a_scaled:
    movs   r6, #0
addr:
    movw   r2, #{mlo}
    movt   r2, #{mhi}               ; the unit's CC mailbox: 8 bytes per CC, first byte = last value * 2
    ldrb   r3, [r2, #{SEL_HI8}]
    lsrs   r3, r3, #1
    ldrb   r4, [r2, #{SEL_LO8}]
    lsrs   r4, r4, #1
    orr    r4, r4, r3, lsl #7       ; r4 = parameter id
    mvn    r0, #0
    str    r0, [sp, #24]            ; from = -1: use the parameter's own range
    cmp    r6, #1
    bne    have_id
    ldrb   r3, [r2, #{VAL_HI8}]
    lsrs   r3, r3, #1
    orr    r5, r5, r3, lsl #7       ; r5 = exact value
have_id:
    movw   r2, #{MAXID}
    cmp    r4, r2
    bhi    fail
    movw   r2, #{blo}
    movt   r2, #{bhi}
    lsrs   r3, r4, #3
    ldrb   r3, [r2, r3]
    and    r2, r4, #7
    lsrs   r3, r2
    lsls   r3, r3, #31
    bpl    fail                     ; not in the settable bitmap
    bl     {F_STORE}
    str    r0, [sp, #20]
    ldr    r2, [r0, #0x28]
    add    r2, r2, r4, lsl #5       ; this id's descriptor
    ldr    r3, [r2, #12]
    str    r3, [sp, #12]            ; its group
    ldr    r0, [r2]                 ; min
    ldr    r1, [r2, #4]             ; max
    ldr    r3, [sp, #24]
    adds   r3, #1
    beq    own_range
    ldr    r0, [sp, #24]
    ldr    r1, [sp, #28]
own_range:
    str    r0, [sp, #24]
    str    r1, [sp, #28]
    cmp    r6, #1
    bne    not_exact
    cmp    r5, r0
    blt    fail
    cmp    r5, r1
    bgt    fail
    b      open
not_exact:
    cmp    r6, #0
    bne    open                     ; toggle: decided after reading the current value
    subs   r1, r1, r0
    bmi    backwards
    adds   r1, #1
    mul    r1, r1, r5
    asrs   r1, r1, #7
    adds   r5, r0, r1               ; from + (cc * (to - from + 1)) >> 7   (the firmware's own assign formula)
    b      open
backwards:
    rsbs   r1, r1, #0
    adds   r1, #1
    mul    r1, r1, r5
    asrs   r1, r1, #7
    subs   r5, r0, r1
open:
    mov    r0, sp
    bl     {F_INIT}
    mov    r0, sp
    ldr    r1, [sp, #20]
    ldr    r2, [sp, #12]
    cmp    r2, #2
    bhs    open_system
    bl     {F_OPEN}                 ; groups 0 / 1: the current memory's values
    b      opened
open_system:
    movs   r3, #0                   ; group 2 (system) lives in a global area: the memory accessor ASSERTS on it
    bl     {F_OPEN_AREA}            ; (found on the unit 2026-11-15: "SYSTEM ERROR", parameter_accessor.cpp "local->data")
opened:
    mov    r0, sp
    mov    r1, r4
    add    r2, sp, #16
    bl     {F_GET}
    ldr    r0, [sp, #16]
    cmp    r6, #2
    bne    compare
    cmp    r5, #64
    blt    close                    ; toggle acts on a press only
    ldr    r5, [sp, #28]
    cmp    r0, r5
    bne    compare
    ldr    r5, [sp, #24]
compare:
    cmp    r0, r5
    beq    close                    ; already there
    sub    r0, r4, #{GUARD_LO}      ; TRACK FX slot types: the firmware halts if they are set in the other mode
    cmp    r0, #4
    bhi    set_it
    cmp    r0, #3
    beq    set_it
    mov    r0, sp
    movs   r1, #{TFX_MODE}
    add    r2, sp, #16
    bl     {F_GET}                  ; TRACK_FX mode: 0 = multi, 1 = single
    ldr    r0, [sp, #16]
    cmp    r4, #{NEEDS_MULTI}
    beq    want_multi
    cmp    r0, #0
    beq    close                    ; Typ1-3 need single mode
    b      set_it
want_multi:
    cmp    r0, #0
    bne    close                    ; MltTyp1 needs multi mode
set_it:
    mov    r0, sp
    mov    r1, r4
    mov    r2, r5
    bl     {F_SET}
""" + ("""
    cmp    r0, #0
    beq    close
    bl     {F_CURPAGE}
    bl     {F_REDRAW_IF}            ; redraw the page being shown (unless a popup is up)
""" if redraw else '') + """
close:
    mov    r0, sp
    bl     {F_DESTRUCT}
fail:
    add    sp, #32
    pop    {{r4, r5, r6, pc}}
"""
    assert pdb.NEEDS_SINGLE == {0xE4, 0xE5, 0xE6} and pdb.NEEDS_MULTI == {0xE8} and pdb.TRACK_FX_MODE == 0xE0
    l_redraw = '    bl     {F_CURPAGE}\n    bl     {F_REDRAW_IF}' if redraw else ''
    src = src.replace('{L_REDRAW}', l_redraw)
    return src.format(F_MRANGE=hex(F_MRANGE), F_MGET=hex(F_MGET), F_MSET=hex(F_MSET), F_LRANGE=hex(F_LRANGE), F_LGET=hex(F_LGET), F_LSET=hex(F_LSET),
                      GUARD_LO=hex(0xE4), TFX_MODE=hex(pdb.TRACK_FX_MODE), NEEDS_MULTI=hex(0xE8), RESUME=hex(RESUME), tlo=lo(table), thi=hi(table), mlo=lo(mailbox), mhi=hi(mailbox), blo=lo(bitmap),
                      bhi=hi(bitmap), MAXID=hex(pdb.MAX_ID), SET_SCALED=adr['set_scaled'], SET_EXACT=adr['set_exact'],
                      SEL_HI8=adr['select_hi'] * 8, SEL_LO8=adr['select_lo'] * 8, VAL_HI8=adr['value_hi'] * 8,
                      F_STORE=hex(F_STORE), F_INIT=hex(F_INIT), F_OPEN=hex(F_OPEN), F_OPEN_AREA=hex(F_OPEN_AREA), F_GET=hex(F_GET), F_SET=hex(F_SET),
                      F_CURPAGE=hex(F_CURPAGE), F_REDRAW_IF=hex(F_REDRAW_IF), F_DESTRUCT=hex(F_DESTRUCT))


def strip_comments(src):
    return '\n'.join(line.split(';')[0].rstrip() for line in src.splitlines())   # ';' separates statements in keystone


def assemble(mailbox, adr, redraw, vs_cc=None):
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    enc, _ = ks.asm(strip_comments(cave_source(0x60053000, 0x60053000, mailbox, adr, redraw, vs_cc)), CAVE)
    size = len(enc)
    table = (CAVE + size + 3) & ~3
    bitmap = table + len(TABLE_CCS) * 6
    enc, _ = ks.asm(strip_comments(cave_source(table, bitmap, mailbox, adr, redraw, vs_cc)), CAVE)
    assert len(enc) == size, 'code size changed between passes'
    check_branches(bytes(enc))
    return bytes(enc), table, bitmap


def check_branches(code):
    """Keystone trap (found 2026-11-15 by the emulator test): when it has to widen a short conditional branch, every later
    `bl` / `b.w` to an absolute address comes out 2 bytes too far. So disassemble what it produced and insist that every
    call lands exactly on a function we meant, and every other branch stays inside our routine on an instruction start."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    ins = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB).disasm(code, CAVE))
    assert sum(i.size for i in ins) == len(code), 'routine does not disassemble cleanly'
    starts = {i.address for i in ins}
    calls = {F_STORE, F_INIT, F_OPEN, F_OPEN_AREA, F_GET, F_SET, F_CURPAGE, F_REDRAW_IF, F_DESTRUCT,
             F_MRANGE, F_MGET, F_MSET, F_LRANGE, F_LGET, F_LSET}
    seen = set()
    for i in ins:
        if i.mnemonic == 'bl':
            t = int(i.op_str.lstrip('#'), 16)
            assert t in calls or t in starts, 'bl at %#x goes to %#x, not a function we call' % (i.address, t)
            seen.add(t)
        elif i.mnemonic.startswith('bx'):
            assert i.op_str == 'lr', 'bx at %#x' % i.address
        elif i.mnemonic.startswith('b') and i.mnemonic not in ('bic', 'bics', 'bfc', 'bfi', 'blx'):
            t = int(i.op_str.lstrip('#'), 16)
            assert t == RESUME or t in starts, 'branch at %#x goes to %#x' % (i.address, t)
    assert {F_STORE, F_OPEN, F_OPEN_AREA, F_GET, F_SET, F_DESTRUCT, F_MRANGE, F_MGET, F_MSET, F_LRANGE, F_LGET, F_LSET} <= seen


class MapError(Exception):
    pass


def resolve(spec, db):
    by_key = {p['key']: p for p in db}
    if isinstance(spec, int):
        return db[spec]
    if spec.lower().startswith('0x'):
        return db[int(spec, 16)]
    if spec not in by_key:
        raise MapError('unknown parameter %r' % spec)
    return by_key[spec]


def check_map(cfg, db):
    """Validate a map dict. Returns (address dict, {cc: (param, mode, lo, hi)}). Raises MapError with a plain message."""
    adr = dict(DEFAULT_ADDRESS)
    adr.update(cfg.get('address') or {})
    if set(adr) != set(DEFAULT_ADDRESS):
        raise MapError('address section must have exactly: ' + ', '.join(DEFAULT_ADDRESS))
    used = {}
    for name, cc in adr.items():
        if not isinstance(cc, int) or not 0 <= cc <= 127 or cc in ASSIGN_CCS or cc in RESERVED_CCS:
            raise MapError('%s = CC %r: must be a free CC (33-63 or 96-119)' % (name, cc))
        if cc in used:
            raise MapError('CC %d is used for both %s and %s' % (cc, used[cc], name))
        used[cc] = name
    out = {}
    for cc_s, ent in (cfg.get('cc') or {}).items():
        cc = int(cc_s)
        if isinstance(ent, (str, int)):
            ent = {'param': ent}
        if not 0 <= cc <= 127 or cc in ASSIGN_CCS:
            raise MapError('CC %d belongs to the assign system (1-31, 64-95)' % cc)
        if cc in RESERVED_CCS:
            raise MapError('CC %d is bank select / channel mode: left alone' % cc)
        if cc in used:
            raise MapError('CC %d is the %s CC' % (cc, used[cc]))
        if 'looper' in ent:
            out[cc] = looper_entry(cc, ent)
            continue
        p = resolve(ent['param'], db)
        if p['blocked']:
            raise MapError('CC %d -> %s: %s' % (cc, p['label'], p['blocked']))
        mode = ent.get('mode', 'knob')
        if mode not in ('knob', 'toggle'):
            raise MapError('CC %d: mode must be knob or toggle' % cc)
        lo = int(ent.get('from', p['min']))
        hi = int(ent.get('to', p['max']))
        for v in (lo, hi):
            if not p['min'] <= v <= p['max']:
                raise MapError('CC %d -> %s: %d is outside %d..%d' % (cc, p['label'], v, p['min'], p['max']))
        if lo == hi:
            raise MapError('CC %d -> %s: "from" and "to" are the same' % (cc, p['label']))
        out[cc] = (p, mode, lo, hi)
    vs_cc = varispeed_cc(cfg)
    if vs_cc is not None:
        if not isinstance(vs_cc, int) or not 0 <= vs_cc <= 127 or vs_cc in ASSIGN_CCS or vs_cc in RESERVED_CCS:
            raise MapError('varispeed on/off = CC %r: must be a free CC (33-63 or 96-119)' % (vs_cc,))
        if vs_cc in used:
            raise MapError('CC %d is both the varispeed on/off CC and the %s CC' % (vs_cc, used[vs_cc]))
        if vs_cc in out:
            raise MapError('CC %d is both the varispeed on/off CC and mapped to %s' % (vs_cc, out[vs_cc][0]['label']))
    kit_cc = drum_kits_cc(cfg)
    if kit_cc is not None:
        if not cfg.get('varispeed', FEATURE_DEFAULTS['varispeed']):
            raise MapError('drum kits need varispeed in the same firmware: turn varispeed on, or drum kits off')
        if not isinstance(kit_cc, int) or not 0 <= kit_cc <= 127 or kit_cc in ASSIGN_CCS or kit_cc in RESERVED_CCS:
            raise MapError('drum kit = CC %r: must be a free CC (33-63 or 96-119)' % (kit_cc,))
        if kit_cc in used or kit_cc == vs_cc:
            raise MapError('CC %d is both the drum kit CC and the %s CC' % (kit_cc, used.get(kit_cc, 'varispeed on/off')))
        if kit_cc in out:
            raise MapError('CC %d is both the drum kit CC and mapped to %s' % (kit_cc, out[kit_cc][0]['label']))
    return adr, out


def looper_info(name):
    """Pseudo-parameter for a looper target (shared with the Config page)."""
    t = LOOPER_TARGETS[name]
    kind = 'loop_length' if name == 'loop_length' else 'measure'
    label = 'Play option: Loop length' if kind == 'loop_length' else 'Track %d: Measure' % (t + 1)
    lo, hi = LOOPER_LIMITS[kind]
    dlo, dhi = LOOPER_DEFAULT_RANGE[kind]
    return {'target': t, 'kind': kind, 'key': 'LOOPER/' + name, 'label': label, 'id': None, 'min': lo, 'max': hi,
            'default_from': dlo, 'default_to': dhi}


def looper_entry(cc, ent):
    name = ent['looper']
    if name not in LOOPER_TARGETS:
        raise MapError('CC %d: unknown looper target %r (one of %s)' % (cc, name, ', '.join(LOOPER_TARGETS)))
    p = looper_info(name)
    lo = int(ent.get('from', p['default_from']))
    hi = int(ent.get('to', p['default_to']))
    for v in (lo, hi):
        if not p['min'] <= v <= p['max']:
            raise MapError('CC %d -> %s: %d is outside %d..%d' % (cc, p['label'], v, p['min'], p['max']))
    if lo >= hi:
        raise MapError('CC %d -> %s: "from" must be below "to" (the sweep always runs upwards)' % (cc, p['label']))
    return p, 'looper', lo, hi


def varispeed_cc(cfg):
    """The varispeed on/off CC this map builds, or None (no varispeed, or the map says null / false)."""
    if not cfg.get('varispeed', FEATURE_DEFAULTS['varispeed']):
        return None
    v = cfg.get('varispeed_cc', VARISPEED_CC_DEFAULT)
    return None if v is None or v is False else v


def drum_kits_cc(cfg):
    """The CC that picks the drum kit, or None when the map builds no drum kits."""
    if not cfg.get('drum_kits', FEATURE_DEFAULTS['drum_kits']):
        return None
    v = cfg.get('drum_kits_cc')
    return kits.KIT_CC_DEFAULT if v is None else v


def add_kits(plain, stock_plain, cc):
    """The drum kit patch goes in last. Its boot code looks at the first flash sector after the compressed program, which is
    erased (build() checks), and where that is depends on the compressed size: so repeat until it settles."""
    tail = 0x160000
    for _ in range(4):
        out, code = kits.apply(plain, stock_plain, cc, tail)
        now = kits.tail_offset(rp.APPLI + rp.HDR + len(rp.encode(out)))
        if now == tail:
            return out, {'cc': cc, 'code_bytes': len(code), 'flash_tail': tail}
        tail = now
    raise AssertionError('the drum kit patch did not settle')


def build_plain(cfg, db=None, stock=None):
    """stock = Roland's untouched v2.01 RC505PRG.BIN bytes (default: the user's copy, md5-checked by rc505_env)."""
    db = db or pdb.load()
    adr, entries = check_map(cfg, db)
    stock = env.check_stock(stock) if stock is not None else env.load_stock()
    h, csz, chk, usz, comp = rp.read_block(stock, rp.APPLI)
    stock_plain = rp.model_decode(comp, usz)[0]
    plain = bytearray(stock_plain)
    off = lambda a: a - BASE
    assert bytes(plain[off(HOOK):off(HOOK) + 4]) == HOOK_ORIG, 'hook site is not the expected stock code'
    for a, hexs in EXPECT.items():
        assert plain[off(a):off(a) + 4].hex() == hexs, 'unexpected code at %#x' % a
    boxes = {struct.unpack_from('<I', plain, off(a))[0] for a in MAILBOX_LITERALS}
    assert len(boxes) == 1, 'the two mailbox literals disagree'
    mailbox = boxes.pop()
    assert struct.unpack_from('<3i', plain, off(pdb.DESC_TABLE) + 0x65 * 0x20) == (400, 2500, 1200), 'descriptor table moved'
    vs_cc = varispeed_cc(cfg)
    code, table, bitmap = assemble(mailbox, adr, cfg.get('redraw', True), vs_cc)
    tab = b''
    for cc in TABLE_CCS:
        if cc in entries:
            p, mode, lo, hi = entries[cc]
            if mode == 'looper':
                tab += struct.pack('<Hhh', MODE_LOOPER | p['target'], lo, hi)
            else:
                tab += struct.pack('<HHH', p['id'] | (MODE_TOGGLE if mode == 'toggle' else 0), lo, hi)
        else:
            tab += b'\xff' * 6
    bits = bytearray((pdb.MAX_ID + 8) // 8)
    for p in db:
        if not p['blocked']:
            bits[p['id'] >> 3] |= 1 << (p['id'] & 7)
    blob = code + b'\x00' * (table - CAVE - len(code)) + tab + bytes(bits)
    assert bitmap == table + len(tab)
    assert CAVE + len(blob) <= CAVE_END, 'routine + tables do not fit the dead region'
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    hook_bytes, _ = ks.asm('b.w %#x' % CAVE, HOOK)
    assert len(hook_bytes) == 4
    plain[off(HOOK):off(HOOK) + 4] = bytes(hook_bytes)
    plain[off(CAVE):off(CAVE) + len(blob)] = blob
    dsp_open = bool(cfg.get('dsp_port_open', FEATURE_DEFAULTS['dsp_port_open']))
    if dsp_open:
        a1, b1, a2, b2 = DSP_PORT_CONTEXT
        assert bytes(plain[off(a1):off(a1) + len(b1)]) == b1 and bytes(plain[off(a2):off(a2) + len(b2)]) == b2, \
            'DSP port gate site is not the expected stock code'
        assert bytes(plain[off(DSP_PORT_SITE):off(DSP_PORT_SITE) + 2]) == DSP_PORT_ORIG
        plain[off(DSP_PORT_SITE):off(DSP_PORT_SITE) + 2] = DSP_PORT_NEW
    ad_man = None
    if cfg.get('auto_double', FEATURE_DEFAULTS['auto_double']):
        _, ad_man = auto_double_apply(plain, (CAVE + len(blob) + 3) & ~3)
    vs_man = None
    if cfg.get('varispeed', FEATURE_DEFAULTS['varispeed']):
        import rc505_varispeed as vs
        assert (vs.MB, vs.SWITCH_OFF) == (VS_MB, VS_SWITCH_OFF), 'varispeed switch word moved: update VS_MB / VS_SWITCH_OFF'
        plain, vs_man = vs.apply(plain)
    kit_cc, kit_man = drum_kits_cc(cfg), None
    if kit_cc is not None:
        plain, kit_man = add_kits(plain, stock_plain, kit_cc)
    manifest = {'layer_version': 4, 'dsp_port_open': dsp_open, 'varispeed': vs_man, 'varispeed_cc': vs_cc, 'auto_double': ad_man, 'drum_kits': kit_man, 'hook': hex(HOOK), 'cave': hex(CAVE), 'code_bytes': len(code), 'table': hex(table),
                'bitmap': hex(bitmap), 'mailbox': hex(mailbox), 'blob_bytes': len(blob), 'redraw': bool(cfg.get('redraw', True)),
                'address': adr,
                'cc': {str(cc): {'id': p['id'], 'key': p['key'], 'label': p['label'], 'mode': mode, 'from': lo, 'to': hi}
                       for cc, (p, mode, lo, hi) in sorted(entries.items())}}
    return bytes(plain), manifest, stock


def build(cfg, outdir, stock=None):
    patched, manifest, stock = build_plain(cfg, stock=stock)
    comp = rp.encode(patched)
    back, used = rp.model_decode(comp, len(patched))
    assert back == patched and used == len(comp), 'our own decoder does not reproduce the image'
    new_fw = rp.build(stock, comp, len(patched))
    if manifest['drum_kits']:
        t = manifest['drum_kits']['flash_tail']
        assert rp.APPLI + rp.HDR + len(comp) <= t < len(new_fw) and all(b == 0xFF for b in new_fw[t:]), 'flash tail is not erased'
    os.makedirs(outdir, exist_ok=True)
    open(os.path.join(outdir, 'RC505PRG.BIN'), 'wb').write(new_fw)
    open(os.path.join(outdir, 'ROMINFO.TXT'), 'wb').write(env.ROMINFO)
    open(os.path.join(outdir, 'patched_plain_60000000.bin'), 'wb').write(patched)
    json.dump(manifest, open(os.path.join(outdir, 'manifest.json'), 'w'), indent=1)
    json.dump(cfg, open(os.path.join(outdir, 'cc_map.json'), 'w'), indent=1)
    return manifest


if __name__ == '__main__':
    try:
        m = build(json.load(open(sys.argv[1])), sys.argv[2])
    except MapError as e:
        sys.exit('MAP ERROR: %s' % e)
    print('code %d B + tables = %d B of %d in the cave; %d CCs mapped; address CCs %s' % (
        m['code_bytes'], m['blob_bytes'], CAVE_END - CAVE, len(m['cc']), m['address']))
    print('wrote', sys.argv[2])
