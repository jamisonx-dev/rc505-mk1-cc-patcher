"""RC-505 mk1 v2.01: the VARISPEED patch (v4e). ON at every power-up. Background: FINDINGS.md, "Varispeed".

What it changes: when the tempo is away from a loop's recorded tempo, the firmware hands each track "segments" of S source
frames that must fill L output frames, and the per-block copier (FUN_0100b878, fast RAM) stock-plays them by jumping and
crossfading (pitch kept). With the switch ON, this patch plays such a segment at speed S / L with linear interpolation
(tape-style). Lengths, slice schedule and loop sync are untouched: every segment still produces exactly L frames, and its
source reads stay inside [0, S).

Pieces (run = fast RAM address, img = Appli image; run = img - 0x5f17fb44):
  HOOK  run 0x0100b878 (img 0x6018b3bc), 8 bytes: `ldr.w pc, [pc, #0]` + literal -> the wrapper. The stock path runs the
        displaced instructions and continues; it is CALLED (bl), so the stock copier returns to us and its cost is measured.
  CAVE  dead code region 0x60052770..0x600530bc (apply() checks it is stock before using it).
  FAST  the inner loop is copied on first use into an unused gap at 0x01016400.. and runs there: from SDRAM it costs ~27
        cycles per instruction (measured), enough to stop the unit.
  MPU   the boot code makes 0x01000000-0x0101ffff read-only, so a stub at boot adds region 7 (0x01016000-0x01018000 RW+X)
        and clears the "copied" marker.
Behaviour:
  - A segment's mode is decided at its first call and kept to its end (bit 30 = varispeed, bit 31 = stock).
  - Flags: 8 = stretched; 0x10 = hold back the last 128 frames; 0x40 = fade out in the tail. All are handled. Only the
    chained mode (0x20) stays stock.
  - Budget: 15 % of a block per call unless w10 is set. Three over-budget calls IN A ROW switch varispeed off (cycle counts
    are wall time, so one slow call can just be an interrupt).
MAILBOX DSP region 1, SysEx address 0x13f00 + 8*k = ARM 0x40109f80 + 4*k. That memory keeps only the TOP 16 BITS of a word,
so every value is stored << 16:
  w0 switch (0 = ON, SWITCH_OFF = OFF)   w1 segments taken     w2 last speed S/L x 4096     w3/w4 left-stock count / flags
  w5 max cycles/16 per varispeed call    w6 same, stock copier  w7 varispeed calls           w8 last cycles/16
  w9 cycle counter >> 16                 w10 budget cycles/16 (0 = built in)                 w11 trips
  w12 over-budget calls in a row         w13 = 1 once the fast part is copied
"""
import struct

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

BASE = 0x60000000
FAST_IMG, FAST_RUN, FAST_LEN = 0x6017FE44, 0x01000300, 0x16038
K = FAST_IMG - FAST_RUN                       # img = run + K
HOOK_RUN = 0x0100B878
HOOK_IMG = HOOK_RUN + K
HOOK_ORIG = bytes.fromhex('2de9ff4f8bb00546')  # push.w {r0-r11,lr} ; sub sp,#0x2c ; mov r5,r0
RESUME_RUN = 0x0100B880
F_FIND = 0x0100B48E                           # (desc, pos, reverse, &ptr, &count) -> ptr to logical frame pos, contiguous count
F_FIND_HEAD = bytes.fromhex('70b5d0f804c0049e')
CALLERS = {0x0100BA50: bytes.fromhex('002311e7'), 0x0100BA54: bytes.fromhex('012300220ee7')}
CAVE = 0x60052770                             # v4d: the two dead regions merged (the 10 bytes between them are the
CAVE_END = 0x60052CB0                         # tail of the same dead FUN_60052b1e): fast part here ...
CAVE_B = 0x60052CB0                           # ... and the per-call wrapper + MPU stub here, to the region's end. Checked
CAVE_B_END = 0x600530BC                       # 2026-11-16 (searched 0x60052770:0x600530bc + the constructor table):
CAVE_B_HEAD = None                            # no pointer / branch / movw-movt / constructor entry into it.
CAVE_HEAD = bytes.fromhex('2de9f84f06464ff0')   # stock first bytes at CAVE (FUN_60052770)
CAVE_STOCK_MD5 = '8bd27485fae0e08eb6c8bd9e7c641176'  # md5 of the stock bytes 0x60052770..0x600530bc (v4e, review #2)
# v3 FIRST used FUN_6006016c here and the unit HUNG AT BOOT (2026-11-16): it is a C++ static constructor, listed in the
# constructor table as a RELATIVE offset (entry at 0x601340a8), which absolute-pointer cave checks cannot see.
INIT_TABLE = (0x60134078, 0x601341C4)         # 83 relative entries (target = entry address + word); every cave is checked
GAP = 0x01016400                              # fast RAM between the copied code (ends 0x01016338) and .data (0x01017e00):
GAP_END = 0x01017E00                          # no pointer into it, not the stack (MSP = 0x01022000 down to 0x01020000), not
GAP_MAGIC = 0x56534B4F                        # initialised at boot. The fast part is copied there on first use (marker word
FORCE_COPY = 0x46430000                       # after it = GAP_MAGIC), only if the area is all zero, unless the Pi forces it.
# MPU (v3e). FUN_600003a0 programs MPU regions 0-6 at boot; region 1 = 0x01000000-0x0101ffff READ-ONLY (+exec), so the
# first write into the gap FAULTED and froze the unit (v3d, 2026-11-16). Its tail (enable MPU + return) is replaced by a
# b.w to MPU_STUB, which sets the unused region 7 = 0x01016000-0x01018000 full access + executable, then enables the MPU
# exactly as before (CTRL = 1) and returns. Region 7 outranks regions 1 and 2 inside that window only.
MPU_SITE = 0x6000040C
MPU_ORIG = bytes.fromhex('0248001f05607cbd')    # ldr r0,=0xe000ed98 ; subs r0,#4 ; str r5,[r0] ; pop {r2-r6,pc}
MPU_FN_HEAD = (0x600003A0, bytes.fromhex('7cb51c48d0e90010'))
MPU_R7_BASE, MPU_R7_RASR = 0x01016000, 0x03000019  # AP=3 full access, XN=0, SIZE=12 (8 KB), enable
MB = 0x40109F80                               # = 0x40100000 + RQ1 0x13f00 / 2
MB_RQ1 = 0x13F00
SWITCH_ON = 0x56530000                        # v2-v3e: needed to switch ON. v4: any value except SWITCH_OFF = ON
SWITCH_OFF = 0x4F460000                       # v4 ('OF'): written by the Pi (vs_mail.py off) or by a budget trip = stock
DEFAULT_BUDGET = 0x10950000                   # v4: 4245 x 16 = 67,920 cycles = 15 % of a 128-frame block at 156 MHz
                                              # (measured worst call on the unit 47,968), used while w10 == 0
MAX_L = 0x100000                              # invL = 2^28 / L and err * invL < 2^28
DWT_CTRL, DWT_CYCCNT, DEMCR = 0xE0001000, 0xE0001004, 0xE000EDFC

SRC_FAST = r"""
cyc_start:
    push    {{r0, r1}}
    movw    r0, #{ctl_lo}
    movt    r0, #{ctl_hi}
    ldr     r1, [r0]
    tst     r1, #1
    bne     cyc_on
    movw    r0, #{demcr_lo}
    movt    r0, #{demcr_hi}
    ldr     r1, [r0]
    orr     r1, r1, #0x1000000
    str     r1, [r0]
    movw    r0, #{ctl_lo}
    movt    r0, #{ctl_hi}
    ldr     r1, [r0]
    orr     r1, r1, #1
    str     r1, [r0]
cyc_on:
    movw    r0, #{cyc_lo}
    movt    r0, #{cyc_hi}
    ldr     ip, [r0]
    lsr     r1, ip, #16
    lsl     r1, r1, #16
    movw    r0, #{mb_lo}
    movt    r0, #{mb_hi}
    str     r1, [r0, #36]
    pop     {{r0, r1}}
    bx      lr

store_max:
    lsr     r1, r1, #4
    movw    r3, #0xffff
    cmp     r1, r3
    bls     sm_capped
    mov     r1, r3
sm_capped:
    lsl     r1, r1, #16
    ldr     r3, [r2]
    cmp     r1, r3
    bls     sm_done
    str     r1, [r2]
sm_done:
    bx      lr

vs_copy:
    push.w  {{r4, r5, r6, r7, r8, r9, r10, r11, lr}}
    sub     sp, #80
    bl      cyc_start
    str     ip, [sp, #56]
    mov     r4, r0
    mov     r6, r2
    str     r3, [sp, #24]
    ldr     r11, [r4, #8]
    ldr     r0, [r4, #12]
    str     r0, [sp, #20]
    {udiv_r9_r0_r11}
    mls     r10, r9, r11, r0
    movs    r0, #0x10000000
    {udiv_r0_r0_r11}
    str     r0, [sp, #60]
    ldr     r7, [r4, #24]
    ldr     r8, [r4, #28]
    ldr     lr, [r4, #16]
    ldr     r0, [r4, #20]
    movs    r2, #0
    ldr     r3, [r4, #4]
    tst     r3, #0x10
    beq     hb_set
    cmp     r0, #128
    ble     hb_tail
    movs    r2, #128
    sub     r0, r0, #128
    b       hb_set
hb_tail:
    tst     r3, #0x40
    beq     hb_set
    bic     r3, r3, #0x40
    orr     r3, r3, #2
    str     r3, [r4, #4]
hb_set:
    str     r2, [sp, #76]
    str     r0, [sp, #28]
    cmp     r1, r0
    bge     k_set
    mov     r0, r1
k_set:
    mov     r5, r0
    str     r0, [sp, #32]
    cmp     r5, #1
    blt     done
    ldr     r0, [r4, #4]
    movs    r1, #4
    tst     r0, #4
    beq     dir_set
    mvn     r1, #3
dir_set:
    str     r1, [sp, #16]
    movs    r0, #0
    str     r0, [sp, #4]
    str     r0, [sp, #8]
    cmp     lr, #0
    bne     loop
    movw    r2, #{mb_lo}
    movt    r2, #{mb_hi}
    ldr     r0, [r2, #4]
    add     r0, r0, #0x10000
    str     r0, [r2, #4]
    ldr     r0, [sp, #20]
    movw    r1, #0xffff
    cmp     r0, #0x100000
    bhs     ratio_cap
    lsl     r0, r0, #12
    {udiv_r0_r0_r11}
    cmp     r0, r1
    bls     ratio_ok
ratio_cap:
    mov     r0, r1
ratio_ok:
    lsl     r0, r0, #16
    str     r0, [r2, #8]

loop:
    cmp     r5, #0
    beq     done
    ldr     r0, [sp, #24]
    cmp     r0, #0
    bne     dry_ff
    mov     ip, r5
win_chk:
    ldr     r1, [sp, #4]
    cmp     r7, r1
    blt     slow
    ldr     r2, [sp, #8]
    cmp     r7, r2
    bge     slow
    sub     r2, r2, r7
    subs    r2, r2, #2
    blt     slow
    add     r3, r9, #1
    {udiv_r2_r2_r3}
    add     r2, r2, #1
    cmp     r2, ip
    ble     n_set
    mov     r2, ip
n_set:
    str     r2, [sp, #72]
    sub     r0, r5, r2
    str     r0, [sp, #68]
    mov     r5, r2
    ldr     r3, [sp, #16]
    sub     r1, r7, r1
    ldr     ip, [sp, #12]
    mla     r0, r1, r3, ip
    str     lr, [sp, #40]
    str     r4, [sp, #64]
    ldr     lr, [sp, #60]
    cmp     r3, #0
    blt     frev
ffwd:
    ldr     r3, [r0]
    ldr     ip, [r0, #4]
    mul     r4, r8, lr
    lsr     r4, r4, #16
    sxth    r1, r3
    sxth    r2, ip
    sub     r2, r2, r1
    mul     r2, r2, r4
    add     r1, r1, r2, asr #12
    asr     r3, r3, #16
    asr     ip, ip, #16
    sub     ip, ip, r3
    mul     ip, ip, r4
    add     r3, r3, ip, asr #12
    bfi     r1, r3, #16, #16
    str     r1, [r6], #4
    add     r7, r7, r9
    add     r0, r0, r9, lsl #2
    add     r8, r8, r10
    cmp     r8, r11
    blt     ffwd_nc
    sub     r8, r8, r11
    add     r7, r7, #1
    add     r0, r0, #4
ffwd_nc:
    subs    r5, r5, #1
    bne     ffwd
    b       fast_done
frev:
    ldr     r3, [r0]
    ldr     ip, [r0, #-4]
    mul     r4, r8, lr
    lsr     r4, r4, #16
    sxth    r1, r3
    sxth    r2, ip
    sub     r2, r2, r1
    mul     r2, r2, r4
    add     r1, r1, r2, asr #12
    asr     r3, r3, #16
    asr     ip, ip, #16
    sub     ip, ip, r3
    mul     ip, ip, r4
    add     r3, r3, ip, asr #12
    bfi     r1, r3, #16, #16
    str     r1, [r6], #4
    add     r7, r7, r9
    sub     r0, r0, r9, lsl #2
    add     r8, r8, r10
    cmp     r8, r11
    blt     frev_nc
    sub     r8, r8, r11
    add     r7, r7, #1
    sub     r0, r0, #4
frev_nc:
    subs    r5, r5, #1
    bne     frev
fast_done:
    ldr     r4, [sp, #64]
    ldr     lr, [sp, #40]
    ldr     r0, [r4, #4]
    tst     r0, #1
    beq     gk_fo
    cmp     lr, #128
    blt     do_gain
gk_fo:
    tst     r0, #2
    beq     no_gain
    ldr     r1, [sp, #28]
    ldr     r2, [sp, #72]
    sub     r1, r1, r2
    cmp     r1, #128
    bge     no_gain
do_gain:
    ldr     r5, [sp, #72]
    lsl     r1, r5, #2
    sub     r1, r6, r1
    mov     r2, lr
    ldr     r3, [sp, #28]
    push    {{r7, r8}}
gl:
    movs    r7, #128
    tst     r0, #1
    beq     gl_fi
    cmp     r2, #128
    bge     gl_fi
    mov     r7, r2
gl_fi:
    tst     r0, #2
    beq     gl_fo
    cmp     r3, #128
    bgt     gl_fo
    sub     r7, r3, #1
gl_fo:
    cmp     r7, #128
    beq     gl_next
    ldrsh   r8, [r1]
    mul     r8, r8, r7
    asr     r8, r8, #7
    strh    r8, [r1]
    ldrsh   r8, [r1, #2]
    mul     r8, r8, r7
    asr     r8, r8, #7
    strh    r8, [r1, #2]
gl_next:
    add     r1, r1, #4
    add     r2, r2, #1
    sub     r3, r3, #1
    subs    r5, r5, #1
    bne     gl
    pop     {{r7, r8}}
no_gain:
    ldr     r0, [sp, #72]
    add     lr, lr, r0
    ldr     r1, [sp, #28]
    sub     r1, r1, r0
    str     r1, [sp, #28]
    ldr     r5, [sp, #68]
    b       loop

dry_ff:
    mul     r0, r5, r10
    add     r0, r0, r8
    {udiv_r1_r0_r11}
    mls     r8, r1, r11, r0
    mla     r7, r5, r9, r7
    add     r7, r7, r1
    add     lr, lr, r5
    ldr     r0, [sp, #28]
    sub     r0, r0, r5
    str     r0, [sp, #28]
    movs    r5, #0
    b       loop

slow:
    ldr     r0, [sp, #4]
    cmp     r7, r0
    blt     refill
    ldr     r0, [sp, #8]
    cmp     r7, r0
    blt     in_window
refill:
    str     lr, [sp, #40]
    add     r0, sp, #36
    str     r0, [sp, #0]
    add     r3, sp, #12
    ldr     r2, [r4, #4]
    ubfx    r2, r2, #2, #1
    mov     r1, r7
    ldr     r0, [r4, #0]
    movw    ip, #{find_lo}
    movt    ip, #{find_hi}
    blx     ip
    ldr     lr, [sp, #40]
    str     r7, [sp, #4]
    ldr     r0, [sp, #36]
    add     r0, r0, r7
    str     r0, [sp, #8]
in_window:
    ldr     r0, [sp, #4]
    sub     r0, r7, r0
    ldr     r1, [sp, #16]
    ldr     r2, [sp, #12]
    mla     r2, r0, r1, r2
    ldr     r3, [r2]
    add     r0, r7, #1
    ldr     r1, [sp, #20]
    cmp     r0, r1
    bge     b_is_a
    ldr     r1, [sp, #8]
    cmp     r0, r1
    bge     b_far
    ldr     r1, [sp, #16]
    ldr     r0, [r2, r1]
    b       have_b
b_is_a:
    mov     r0, r3
    b       have_b
b_far:
    str     r3, [sp, #48]
    str     lr, [sp, #40]
    add     r1, sp, #52
    str     r1, [sp, #0]
    add     r3, sp, #44
    ldr     r2, [r4, #4]
    ubfx    r2, r2, #2, #1
    add     r1, r7, #1
    ldr     r0, [r4, #0]
    movw    ip, #{find_lo}
    movt    ip, #{find_hi}
    blx     ip
    ldr     lr, [sp, #40]
    ldr     r3, [sp, #48]
    ldr     r0, [sp, #44]
    ldr     r0, [r0]
have_b:
    ldr     r1, [sp, #60]
    mul     r1, r1, r8
    lsr     r1, r1, #16
    sxth    r2, r3
    sxth    ip, r0
    sub     ip, ip, r2
    mul     ip, ip, r1
    add     r2, r2, ip, asr #12
    asr     r3, r3, #16
    asr     r0, r0, #16
    sub     r0, r0, r3
    mul     r0, r0, r1
    add     r3, r3, r0, asr #12
    ldr     r0, [r4, #4]
    tst     r0, #3
    beq     gained
    movs    r1, #128
    tst     r0, #1
    beq     no_fade_in
    cmp     lr, #128
    bge     no_fade_in
    mov     r1, lr
no_fade_in:
    tst     r0, #2
    beq     no_fade_out
    ldr     ip, [sp, #28]
    cmp     ip, #128
    bgt     no_fade_out
    sub     r1, ip, #1
no_fade_out:
    cmp     r1, #128
    beq     gained
    mul     r2, r2, r1
    asr     r2, r2, #7
    mul     r3, r3, r1
    asr     r3, r3, #7
gained:
    ldr     r0, [sp, #24]
    cmp     r0, #0
    bne     stored
    strh    r2, [r6], #2
    strh    r3, [r6], #2
stored:
    add     r7, r7, r9
    add     r8, r8, r10
    cmp     r8, r11
    blt     no_carry
    sub     r8, r8, r11
    add     r7, r7, #1
no_carry:
    add     lr, lr, #1
    ldr     r0, [sp, #28]
    sub     r0, r0, #1
    str     r0, [sp, #28]
    subs    r5, r5, #1
    b       loop
done:
    str     r7, [r4, #24]
    str     r8, [r4, #28]
    str     lr, [r4, #16]
    ldr     r0, [sp, #28]
    ldr     r1, [sp, #76]
    add     r0, r0, r1
    str     r0, [r4, #20]
    movw    r1, #{cyc_lo}
    movt    r1, #{cyc_hi}
    ldr     r1, [r1]
    ldr     r0, [sp, #56]
    sub     r1, r1, r0
    movw    r2, #{mb_lo}
    movt    r2, #{mb_hi}
    ldr     r0, [r2, #28]
    add     r0, r0, #0x10000
    str     r0, [r2, #28]
    lsr     r0, r1, #4
    movw    r3, #0xffff
    cmp     r0, r3
    bls     last_ok
    mov     r0, r3
last_ok:
    lsl     r0, r0, #16
    str     r0, [r2, #32]
    ldr     r3, [r2, #40]
    cmp     r3, #0
    bne     bud_ok
    movw    r3, #0
    movt    r3, #{defbud_hi}
bud_ok:
    cmp     r0, r3
    bls     over_reset
    ldr     r3, [r2, #48]
    add     r3, r3, #0x10000
    str     r3, [r2, #48]
    cmp     r3, #0x30000
    blo     in_budget
    movw    r3, #0
    movt    r3, #{off_hi}
    ldr     r0, [r2]
    cmp     r0, r3
    beq     in_budget
    str     r3, [r2]
    ldr     r3, [r2, #44]
    add     r3, r3, #0x10000
    str     r3, [r2, #44]
    b       in_budget
over_reset:
    movs    r3, #0
    str     r3, [r2, #48]
in_budget:
    add     r2, r2, #20
    bl      store_max
    ldr     r0, [sp, #32]
    cmp     r0, #0
    bge     ret
    movs    r0, #0
ret:
    add     sp, #80
    pop.w   {{r4, r5, r6, r7, r8, r9, r10, r11, pc}}
"""

SRC_WRAP = r"""
wrap:
    ldr     ip, [r0, #4]
    tst     ip, #8
    beq     stock
    tst     ip, #0x80000000
    bne     stock
    tst     ip, #0x20
    bne     excluded
    tst     ip, #0x40000000
    bne     vs_go
    push    {{r0, r1}}
    movw    r0, #{mb_lo}
    movt    r0, #{mb_hi}
    ldr     r0, [r0]
    movw    r1, #0
    movt    r1, #{off_hi}
    cmp     r0, r1
    beq     sw_off
    pop     {{r0, r1}}
    b       sw_on
sw_off:
    pop     {{r0, r1}}
    b       stock
sw_on:
    ldr     ip, [r0, #8]
    cmp     ip, #1
    blt     stock
    cmp     ip, #{max_l}
    bge     stock
    ldr     ip, [r0, #12]
    cmp     ip, #1
    blt     stock
    ldr     ip, [r0, #16]
    cmp     ip, #0
    bne     stock
    ldr     ip, [r0, #4]
    orr     ip, ip, #0x40000000
    str     ip, [r0, #4]
vs_go:
    push    {{r0, r1, r2, r3}}
    movw    r0, #{mark_lo}
    movt    r0, #{mark_hi}
    ldr     r1, [r0]
    movw    r2, #{magic_lo}
    movt    r2, #{magic_hi}
    cmp     r1, r2
    beq     in_gap
do_copy:
    movw    r0, #{cave_lo}
    movt    r0, #{cave_hi}
    movw    r1, #{gap_lo}
    movt    r1, #{gap_hi}
    movw    r2, #{fast_words}
cp:
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #1
    bne     cp
    movw    r0, #{mark_lo}
    movt    r0, #{mark_hi}
    movw    r2, #{magic_lo}
    movt    r2, #{magic_hi}
    str     r2, [r0]
    .short  0xf3bf, 0x8f4f
    .short  0xf3bf, 0x8f6f
    movw    r1, #{mb_lo}
    movt    r1, #{mb_hi}
    movs    r2, #1
    lsl     r2, r2, #16
    str     r2, [r1, #52]
in_gap:
    pop     {{r0, r1, r2, r3}}
    movw    ip, #{vsgap_lo}
    movt    ip, #{vsgap_hi}
    bx      ip
excluded:
    push    {{r0, r1, r2, r3}}
    orr     r1, ip, #0x80000000
    str     r1, [r0, #4]
    ldr     r1, [r0, #16]
    cmp     r1, #0
    bne     excl_done
    movw    r2, #{mb_lo}
    movt    r2, #{mb_hi}
    ldr     r1, [r2, #12]
    add     r1, r1, #0x10000
    str     r1, [r2, #12]
    lsl     r1, ip, #16
    str     r1, [r2, #16]
excl_done:
    pop     {{r0, r1, r2, r3}}
stock:
    push    {{r4, lr}}
    movw    ip, #{abscyc_lo}
    movt    ip, #{abscyc_hi}
    blx     ip
    mov     r4, ip
    bl      stock_body
    movw    r1, #{cyc_lo}
    movt    r1, #{cyc_hi}
    ldr     r1, [r1]
    sub     r1, r1, r4
    movw    r2, #{mb_lo}
    movt    r2, #{mb_hi}
    add     r2, r2, #24
    movw    ip, #{abssm_lo}
    movt    ip, #{abssm_hi}
    blx     ip
    pop     {{r4, pc}}
stock_body:
    push.w  {{r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11, lr}}
    sub     sp, #0x2c
    mov     r5, r0
    movw    ip, #{res_lo}
    movt    ip, #{res_hi}
    bx      ip

"""


def udiv(rd, rn, rm):
    """keystone refuses UDIV in its Thumb mode: emit T1 encoding FBB0|Rn, F0F0|Rd<<8|Rm (checked by check_code)."""
    return '.short %#x, %#x' % (0xFBB0 | rn, 0xF0F0 | rd << 8 | rm)


lo = lambda v: hex(v & 0xFFFF)
hi = lambda v: hex(v >> 16)


def _strip(src):
    return '\n'.join(l.split(';')[0].rstrip() for l in src.splitlines())


def fast_source():
    return SRC_FAST.format(mb_lo=lo(MB), mb_hi=hi(MB), find_lo=lo(F_FIND | 1), find_hi=hi(F_FIND | 1), cyc_lo=lo(DWT_CYCCNT),
                           cyc_hi=hi(DWT_CYCCNT), ctl_lo=lo(DWT_CTRL), ctl_hi=hi(DWT_CTRL), demcr_lo=lo(DEMCR),
                           demcr_hi=hi(DEMCR), udiv_r9_r0_r11=udiv(9, 0, 11), udiv_r0_r0_r11=udiv(0, 0, 11),
                           udiv_r2_r2_r3=udiv(2, 2, 3), udiv_r1_r0_r11=udiv(1, 0, 11), defbud_hi=hi(DEFAULT_BUDGET), off_hi=hi(SWITCH_OFF))


def assemble():
    """-> (fast bytes, wrap bytes, layout dict). FAST = [cyc_start, store_max, vs_copy] at CAVE (master copy, also used by
    the stock path) and copied at run time to GAP; WRAP at CAVE_B."""
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    fs = _strip(fast_source())
    fast = bytes(ks.asm(fs, CAVE)[0])
    off_sm = len(bytes(ks.asm(fs[:fs.index('store_max:')], CAVE)[0]))
    off_vs = len(bytes(ks.asm(fs[:fs.index('vs_copy:')], CAVE)[0]))
    fast_padded = fast + b'\0' * (-len(fast) % 4)
    mark = GAP + len(fast_padded)
    lay = {'abs_cyc': CAVE, 'abs_sm': CAVE + off_sm, 'vs_gap': GAP + off_vs, 'mark': mark, 'words': len(fast_padded) // 4}
    ws = _strip(SRC_WRAP.format(
        mb_lo=lo(MB), mb_hi=hi(MB), on_hi=hi(SWITCH_ON), res_lo=lo(RESUME_RUN | 1), res_hi=hi(RESUME_RUN | 1),
        max_l=hex(MAX_L), cyc_lo=lo(DWT_CYCCNT), cyc_hi=hi(DWT_CYCCNT), abscyc_lo=lo(lay['abs_cyc'] | 1), abscyc_hi=hi(lay['abs_cyc'] | 1), abssm_lo=lo(lay['abs_sm'] | 1), abssm_hi=hi(lay['abs_sm'] | 1),
        mark_lo=lo(mark), mark_hi=hi(mark), magic_lo=lo(GAP_MAGIC), magic_hi=hi(GAP_MAGIC), gap_lo=lo(GAP), gap_hi=hi(GAP),
        markend_lo=lo(mark + 4), markend_hi=hi(mark + 4), gapend_lo=lo(GAP_END), gapend_hi=hi(GAP_END), force_hi=hi(FORCE_COPY), cave_lo=lo(CAVE), cave_hi=hi(CAVE),
        fast_words=lay['words'], off_hi=hi(SWITCH_OFF), vsgap_lo=lo(lay['vs_gap'] | 1), vsgap_hi=hi(lay['vs_gap'] | 1)))
    wrap = bytes(ks.asm(ws, CAVE_B)[0])
    check_code(fast, CAVE, 'fast', calls=set(), divs=5, pic=True)
    check_code(wrap, CAVE_B, 'wrap', calls={lay['abs_cyc'], lay['abs_sm']}, divs=0, pic=False)
    return fast, wrap, lay


def check_code(code, base, name, calls, divs, pic):
    """Every branch stays inside the routine on an instruction start (keystone widening trap, see rc505_cc_build) except a
    bl to an expected absolute target; hand-encoded UDIVs decode as meant; FAST is position independent (no PC-relative
    loads), since it runs from a copy; the code disassembles cleanly."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    ins = list(Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS).disasm(code, base))
    assert sum(i.size for i in ins) == len(code), '%s does not disassemble cleanly' % name
    starts = {i.address for i in ins}
    assert sum(1 for i in ins if i.mnemonic == 'udiv') == divs, name + ': udiv count'
    if divs:
        assert [i.op_str for i in ins if i.mnemonic == 'udiv'] == ['sb, r0, fp', 'r0, r0, fp', 'r0, r0, fp', 'r2, r2, r3',
                                                                    'r1, r0, fp']
    if name == 'wrap':
        assert [i.mnemonic for i in ins if i.mnemonic in ('dsb', 'isb')] == ['dsb', 'isb'], 'dsb / isb encoding'
    for i in ins:
        m = i.mnemonic
        if pic:
            assert not ('pc' in i.op_str and m.startswith(('ldr', 'add', 'adr'))), '%s: PC-relative %s at %#x' % (name, m, i.address)
        if m.startswith(('b', 'cb')) and m not in ('bic', 'bics', 'bfc', 'bfi', 'bx', 'blx'):
            t = int(i.op_str.split('#')[-1], 16)
            assert t in starts or (m == 'bl' and t in calls), '%s: branch at %#x goes to %#x' % (name, i.address, t)


SRC_MPU = r"""
mpu_stub:
    movw    r0, #0xed98
    movt    r0, #0xe000
    movs    r3, #7
    str     r3, [r0]
    movw    r3, #{r7b_lo}
    movt    r3, #{r7b_hi}
    str     r3, [r0, #4]
    movw    r3, #{r7r_lo}
    movt    r3, #{r7r_hi}
    str     r3, [r0, #8]
    movw    r3, #{mk_lo}
    movt    r3, #{mk_hi}
    movs    r1, #0
    str     r1, [r3]
    str     r5, [r0, #-4]
    pop     {{r2, r3, r4, r5, r6, pc}}
"""


def bw(src, dst):
    """Thumb-2 B.W encoding (T4), computed here: keystone mis-encodes absolute targets (see check_code)."""
    off = dst - (src + 4)
    assert -(1 << 24) <= off < (1 << 24) and off % 2 == 0
    S = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (1 - i1) ^ S, (1 - i2) ^ S
    h1 = 0xF000 | (S << 10) | ((off >> 12) & 0x3FF)
    h2 = 0x9000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return struct.pack('<HH', h1, h2)


def mpu_stub_bytes(at, mark):
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    code = bytes(ks.asm(_strip(SRC_MPU.format(r7b_lo=lo(MPU_R7_BASE), r7b_hi=hi(MPU_R7_BASE), r7r_lo=lo(MPU_R7_RASR),
                                              r7r_hi=hi(MPU_R7_RASR), mk_lo=lo(mark), mk_hi=hi(mark))), at)[0])
    check_code(code, at, 'mpu', calls=set(), divs=0, pic=False)
    return code


def apply(plain):
    """plain = decompressed Appli image (base 0x60000000). Returns (patched bytearray, manifest)."""
    p = bytearray(plain)
    off = lambda a: a - BASE
    assert bytes(p[off(HOOK_IMG):off(HOOK_IMG) + 8]) == HOOK_ORIG, 'copier entry is not the expected stock code'
    assert bytes(p[off(F_FIND + K):off(F_FIND + K) + 8]) == F_FIND_HEAD, 'FUN_0100b48e is not where expected'
    for run, b in CALLERS.items():
        assert bytes(p[off(run + K):off(run + K) + len(b)]) == b, 'caller %#x changed' % run
    assert struct.unpack_from('<3I', p, 0xE4) == (FAST_RUN, FAST_LEN, FAST_IMG), 'startup copy table differs'
    assert struct.unpack_from('<2I', p, 0xF0) == (FAST_RUN + FAST_LEN, 0), 'the zero-length block after the copy moved'
    assert struct.unpack_from('<I', p, 0xF8)[0] == GAP_END, '.data no longer starts at 0x01017e00'
    assert bytes(p[off(CAVE):off(CAVE) + 8]) == CAVE_HEAD, 'cave is not the expected (dead) code'
    import hashlib
    assert hashlib.md5(bytes(p[off(CAVE):off(CAVE_B_END)])).hexdigest() == CAVE_STOCK_MD5, \
        'the cave region 0x60052770..0x600530bc is no longer the stock (dead) code: something else was patched there'
    ctors = [(a + struct.unpack_from('<i', p, off(a))[0]) & 0xFFFFFFFE for a in range(INIT_TABLE[0], INIT_TABLE[1], 4)]
    assert all(0x60000000 <= t < 0x60196000 for t in ctors), 'constructor table moved'
    assert 0x6006016C in ctors, 'constructor table sanity: FUN_6006016c must be listed'
    for lo_, hi_ in ((CAVE, CAVE_END), (CAVE_B, CAVE_B_END)):
        assert not [t for t in ctors if lo_ <= t < hi_], 'a cave holds a static constructor: %#x' % lo_
    fast, wrap, lay = assemble()
    assert CAVE + len(fast) <= CAVE_END, 'fast part does not fit the cave'
    assert CAVE_B + len(wrap) <= CAVE_B_END, 'wrapper does not fit the second cave'
    assert FAST_RUN + FAST_LEN <= GAP and lay['mark'] + 4 <= GAP_END, 'fast part does not fit the fast-RAM gap'
    assert HOOK_RUN % 4 == 0 and CAVE % 4 == 0 and GAP % 4 == 0
    p[off(HOOK_IMG):off(HOOK_IMG) + 8] = bytes.fromhex('dff800f0') + struct.pack('<I', CAVE_B | 1)
    p[off(CAVE):off(CAVE) + len(fast)] = fast
    p[off(CAVE_B):off(CAVE_B) + len(wrap)] = wrap
    # MPU region 7 for the gap (v3e)
    assert bytes(p[off(MPU_SITE):off(MPU_SITE) + 8]) == MPU_ORIG, 'MPU setup tail is not the expected stock code'
    assert bytes(p[off(MPU_FN_HEAD[0]):off(MPU_FN_HEAD[0]) + 8]) == MPU_FN_HEAD[1], 'MPU setup function moved'
    assert MPU_R7_BASE <= GAP and lay['mark'] + 4 <= MPU_R7_BASE + 0x2000 and MPU_R7_BASE % 0x2000 == 0
    stub_at = (CAVE_B + len(wrap) + 3) & ~3
    stub = mpu_stub_bytes(stub_at, lay['mark'])
    assert stub_at + len(stub) <= CAVE_B_END, 'MPU stub does not fit the second cave'
    p[off(stub_at):off(stub_at) + len(stub)] = stub
    p[off(MPU_SITE):off(MPU_SITE) + 8] = bw(MPU_SITE, stub_at) + bytes.fromhex('00bf00bf')
    manifest = {'varispeed': '4e', 'hook_run': hex(HOOK_RUN), 'hook_img': hex(HOOK_IMG), 'cave_fast': hex(CAVE),
                'cave_wrap': hex(CAVE_B), 'fast_bytes': len(fast), 'wrap_bytes': len(wrap), 'gap': hex(GAP),
                'vs_in_gap': hex(lay['vs_gap']), 'mark': hex(lay['mark']), 'mailbox_rq1': hex(MB_RQ1),
                'switch_off_value': hex(SWITCH_OFF), 'default': 'ON', 'mpu_region7': '0x01016000 8KB RW+X',
                'mpu_stub': hex(stub_at)}
    return p, manifest


if __name__ == '__main__':
    f, w, lay = assemble()
    print('varispeed v3: fast part %d B (cave %d, runs at %#x), wrapper %d B (cave %d)' % (
        len(f), CAVE_END - CAVE, GAP, len(w), CAVE_B_END - CAVE_B), {k: hex(v) for k, v in lay.items()})
