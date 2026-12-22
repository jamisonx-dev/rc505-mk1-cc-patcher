"""RC-505 mk1 v2.01: the DRUM KITS patch (rhythm sounds from a file on the unit's card) and the KITS.BIN file format.

What it does: the 22 rhythm sounds can come from ROLAND\\KITS.BIN on the unit's own card (written by rc505_drum_kits.py).
One CC picks the kit: 0 = Roland's sounds, 1..N = kit N, anything higher = Roland's sounds; it takes effect on the next drum
hit. The file can also tie kits to memories. No file, or a damaged one, = Roland's sounds. The sounds are read into RAM at
power-on and after storage mode, so changing kits never needs a new firmware. Background: FINDINGS.md, "Drum kits".

  boot   the startup's last literal (0x60000164, stock 0x01008951 = main) -> BOOT, which clears the "kits loaded" state
         and jumps to main. (BOOT can also copy a kit pack from the update file's flash tail. This builder never puts one
         there, and rc505_cc_build.build checks that the place it looks at is erased.)
  load   the two `bl FUN_6000813c` (load MEMORY.RC0: power-on, and leaving storage mode) -> the original, then read and
         validate the card file
  hook   inside FUN_6005bb54 (wave index in r4), `bl FUN_6005bb74` at 0x6005bb60 -> KIT: returns the base that makes the
         stock `base + offs[i]` land on kit N's sound i (0 in the kit table = keep the stock sound)
  CC     read from the firmware's own CC mailbox (8 bytes per CC, first byte = value * 2), as the CC layer does
  pitch  sounds may be stored at a lower rate: see the second half

Needs varispeed in the same image (the pitch reader runs in the fast-RAM window that varispeed's memory-protection region
makes writable). Used by rc505_cc_build.py; the kit utility only needs pack() and the constants.
"""
import struct
import zlib

B = 0x60000000
FLASH = 0x03000000                              # where the CPU sees the update file
RATE = 44100
ENTRY_LIT = 0x60000164                          # `ldr r0, [pc, #0xe4]; bx r0` at 0x6000007c = jump to main
MAIN = 0x01008951
CALL_SITE = 0x6005BB60                          # in FUN_6005bb54: bl FUN_6005bb74 (r4 = wave index, < 22)
BB74 = 0x6005BB74
WAVE_BASE = 0x600C4720
OFFS = 0x60110358
MAILBOX_LIT = 0x6002AA04
CODE = 0x60052E30                               # dead code after varispeed's part
STATE = 0x60053094                              # 10 words, to 0x600530bc
REGION_LO = 0x60052E30                          # varispeed uses it only up to 0x60052e2d
REGION_HI = 0x600530BC
KR = 0x63DEC000                                 # RAM copy of the card file
POOL = 0x63FF0000                               # firmware memory pool: never write at or above this
MAGIC = 0x3154494B                              # 'KIT1'
NWAVES = 22
HDR = 16
KIT_CC_DEFAULT = 53
MAX_KITS = 127


def lo(v): return '%#x' % (v & 0xFFFF)
def hi(v): return '%#x' % (v >> 16)


def wav_pcm(pcm, rate=RATE, interp=False):
    """16-bit mono samples (bytes) -> the WAV the firmware expects: 44-byte header, data padded to 4 bytes. rate below 44100 =
    played back slower at the right pitch; the byte-rate field + 1 = interpolate (the firmware reads both at note-on)."""
    pcm += b'\0' * (-len(pcm) % 4)
    return (b'RIFF' + struct.pack('<I', 36 + len(pcm)) + b'WAVE' + b'fmt ' +
            struct.pack('<IHHIIHH', 16, 1, 1, rate, rate * 2 + (1 if interp else 0), 2, 16) +
            b'data' + struct.pack('<I', len(pcm)) + pcm)


def stock_sounds(plain):
    """The 22 rhythm sounds in an unpacked main program (the user's own copy of Roland's firmware) -> list of WAV bytes."""
    out = []
    for i in range(NWAVES):
        a = WAVE_BASE + struct.unpack_from('<I', plain, OFFS - B + 4 * i)[0] - B
        assert plain[a:a + 4] == b'RIFF'
        out.append(bytes(plain[a:a + 8 + struct.unpack_from('<I', plain, a + 4)[0]]))
    return out


def pack(kits, memtab=None):
    """kits: list of {wave: (bytes, name)}; memtab: None or 99 values (KEEP, 0 = stock, 1..N) for memories 1..99
    -> (pack bytes, table rows of RAM addresses). Header +12 = the memory table's offset (0 = none)."""
    n = len(kits)
    assert 1 <= n <= MAX_KITS
    pos = HDR + n * NWAVES * 4
    mt_off = 0
    if memtab is not None:
        assert len(memtab) == 99 and all(0 <= v <= 255 for v in memtab)   # > n plays stock (firmware bound)
        mt_off, pos = pos, pos + MEMTAB
    blobs, where, rows = [], {}, []
    for k in kits:
        row = []
        for w in range(NWAVES):
            if w not in k:
                row.append(0)
                continue
            d = k[w][0]
            if d not in where:
                where[d] = KR + pos
                blobs.append(d)
                pos += len(d)
            row.append(where[d])
        rows.append(row)
    body = b''.join(struct.pack('<%dI' % NWAVES, *r) for r in rows)
    if memtab is not None:
        body += bytes(memtab) + bytes([KEEP])
    body += b''.join(blobs)
    total = HDR + len(body)
    assert total % 4 == 0
    out = struct.pack('<4I', MAGIC, total, n, mt_off) + body
    assert KR + total <= POOL, 'kits too big for RAM (%d B)' % total
    return out, rows


SRC_BOOT = r"""
boot:
    bl      copy_flash
    movw    r0, #MN_LO
    movt    r0, #MN_HI
    bx      r0
copy_flash:
    movw    r0, #FP_LO
    movt    r0, #FP_HI
    movw    r6, #ST_LO
    movt    r6, #ST_HI
    movs    r1, #0
    str     r1, [r6, #24]
    ldr     r1, [r0]
    movw    r2, #MG_LO
    movt    r2, #MG_HI
    cmp     r1, r2
    bne     cf_out
    ldr     r3, [r0, #4]
    movw    r2, #MX_LO
    movt    r2, #MX_HI
    cmp     r3, r2
    bhi     cf_out
    tst     r3, #3
    bne     cf_out
    movw    r1, #KR_LO
    movt    r1, #KR_HI
    adds    r2, r1, r3
    movs    r4, #0
cp_l:
    ldr     r5, [r0], #4
    str     r5, [r1], #4
    add     r4, r4, r5
    cmp     r1, r2
    blo     cp_l
cf_store:
    str     r4, [r6, #0]
    movs    r1, #0
    str     r1, [r6, #4]
    str     r1, [r6, #8]
    str     r1, [r6, #12]
    str     r1, [r6, #16]
    str     r1, [r6, #20]
    str     r3, [r6, #24]
cf_out:
    bx      lr
load:
    push    {r3, r4, r5, r6, r7, lr}
    bl      #0x6000813c
    mov     r7, r0
    movw    r6, #ST_LO
    movt    r6, #ST_HI
    movw    r0, #PA_LO
    movt    r0, #PA_HI
    movw    r1, #0x8330
    movt    r1, #0x6000
    bl      #0x60033098
    movs    r1, #0
    str     r1, [r6, #32]
    cmp     r0, #0
    beq     ld_out
    mov     r4, r0
    str     r1, [r6, #24]
    movw    r0, #KR_LO
    movt    r0, #KR_HI
    movs    r1, #1
    movw    r2, #MX_LO
    movt    r2, #MX_HI
    mov     r3, r4
    bl      #0x600330ec
    mov     r5, r0
    str     r5, [r6, #36]
    mov     r0, r4
    bl      #0x60033088
    movw    r4, #KR_LO
    movt    r4, #KR_HI
    ldr     r0, [r4]
    movw    r1, #MG_LO
    movt    r1, #MG_HI
    cmp     r0, r1
    bne     ld_bad
    ldr     r3, [r4, #4]
    cmp     r3, r5
    bhi     ld_bad
    ldr     r2, [r4, #8]
    subs    r0, r2, #1
    cmp     r0, #126
    bhi     ld_bad
    movs    r0, #88
    mul     r2, r2, r0
    add     r1, r4, #16
    add     r2, r2, r1
    add     r3, r3, r4
    cmp     r2, r3
    bhi     ld_bad
ent_l:
    cmp     r1, r2
    bhs     ld_good
    ldr     r0, [r1], #4
    cmp     r0, #0
    beq     ent_l
    tst     r0, #3
    bne     ld_bad
    cmp     r0, r2
    blo     ld_bad
    cmp     r0, r3
    bhs     ld_bad
    add     r12, r0, #44
    cmp     r12, r3
    bhi     ld_bad
    ldr     r5, [r0, #16]
    cmp     r5, #16
    bne     ld_bad
    ldr     r5, [r0, #36]
    movw    lr, #0x6164
    movt    lr, #0x6174
    cmp     r5, lr
    bne     ld_bad
    ldr     r5, [r0, #40]
    cmp     r5, r3
    bhs     ld_bad
    add     r12, r12, r5
    cmp     r12, r3
    bhi     ld_bad
    b       ent_l
ld_good:
    ldr     r0, [r4, #12]
    cmp     r0, #0
    beq     mt_none
    tst     r0, #3
    bne     mt_none
    add     r0, r0, r4
    cmp     r0, r2
    blo     mt_none
    cmp     r0, r3
    bhs     mt_none
    add     r1, r0, #100
    cmp     r1, r3
    bls     mt_ok
mt_none:
    movs    r0, #0
mt_ok:
    mov     r2, r0
    movs    r0, #0
    mov     r1, r4
sum_l:
    ldr     r5, [r1], #4
    add     r0, r0, r5
    cmp     r1, r3
    blo     sum_l
    subs    r3, r3, r4
    mov     r4, r0
    bl      cf_store
    str     r2, [r6, #16]
    movs    r0, #1
    str     r0, [r6, #32]
    b       ld_out
ld_bad:
    bl      copy_flash
    movs    r0, #2
    str     r0, [r6, #32]
ld_out:
    mov     r0, r7
    pop     {r3, r4, r5, r6, r7, pc}
"""
LOAD_SITES = (0x600079C8, 0x60086C0C)           # `bl FUN_6000813c` (load MEMORY.RC0) in the misc task: reload + power-on
MEM_LOAD = 0x6000813C
EXTERNAL = {MEM_LOAD, 0x60033098, 0x600330EC, 0x60033088}   # MEMORY.RC0 load, fopen, fread, fclose
PATH = b'A:\\ROLAND\\KITS.BIN\0'
PATH_AT = 0x60053094 - 20                       # just below STATE
PSTORE = 0x6032FBC0                             # the parameter store (FUN_60022860): +0x24 group table; group 2 (system)
                                                # entry at +24 = its data; slot 0 = SETUP/MemNum (id 0x310, 0..98)
MEMTAB = 100                                    # card file header +12 = offset of 100 bytes: memory 0..98 -> kit
KEEP = 0xFF                                     # memory-table value: leave the kit as it is

SRC_KIT = r"""
kit:
    push    {r4, r5, r6, r7, lr}
    movw    r5, #BS_LO
    movt    r5, #BS_HI
    movw    r6, #ST_LO
    movt    r6, #ST_HI
    ldr     r3, [r6, #24]
    cmp     r3, #0
    beq     done
    movw    r7, #KR_LO
    movt    r7, #KR_HI
    movw    r0, #CB_LO
    movt    r0, #CB_HI
    ldr     r1, [r0, #4]
    ldrb    r2, [r0]
    ldr     r3, [r6, #8]
    cmp     r1, r3
    bne     cc_new
    ldr     r3, [r6, #20]
    cmp     r2, r3
    beq     no_cc
cc_new:
    str     r1, [r6, #8]
    str     r2, [r6, #20]
    lsrs    r2, r2, #1
    str     r2, [r6, #12]
no_cc:
    ldr     r0, [r6, #16]
    cbz     r0, pick
    movw    r1, #SO_LO
    movt    r1, #SO_HI
    ldr     r1, [r1, #36]
    cbz     r1, pick
    ldr     r1, [r1, #24]
    cbz     r1, pick
    ldr     r1, [r1]
    cmp     r1, #98
    bhi     pick
    adds    r2, r1, #1
    ldr     r3, [r6, #4]
    cmp     r2, r3
    beq     pick
    str     r2, [r6, #4]
    ldrb    r1, [r0, r1]
    cmp     r1, #255
    beq     pick
    str     r1, [r6, #12]
pick:
    ldr     r0, [r6, #12]
    cbz     r0, done
    ldr     r1, [r7, #8]
    cmp     r0, r1
    bhi     done
    subs    r0, #1
    movs    r1, #22
    mla     r0, r0, r1, r4
    add     r0, r7, r0, lsl #2
    ldr     r0, [r0, #16]
    cbz     r0, done
    movw    r1, #OF_LO
    movt    r1, #OF_HI
    ldr     r1, [r1, r4, lsl #2]
    subs    r5, r0, r1
done:
    mov     r0, r5
    pop     {r4, r5, r6, r7, pc}
"""


def tail_offset(blk_end):
    return (blk_end + 0xFFF) & ~0xFFF


def assemble(mailbox, cc, tail):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    rep = {'FP_LO': lo(FLASH + tail), 'FP_HI': hi(FLASH + tail), 'ST_LO': lo(STATE), 'ST_HI': hi(STATE),
           'MG_LO': lo(MAGIC), 'MG_HI': hi(MAGIC), 'MX_LO': lo(POOL - KR), 'MX_HI': hi(POOL - KR),
           'KR_LO': lo(KR), 'KR_HI': hi(KR), 'MN_LO': lo(MAIN), 'MN_HI': hi(MAIN), 'BS_LO': lo(WAVE_BASE),
           'BS_HI': hi(WAVE_BASE), 'CB_LO': lo(mailbox + 8 * cc), 'CB_HI': hi(mailbox + 8 * cc),
           'OF_LO': lo(OFFS), 'OF_HI': hi(OFFS),
           'PA_LO': lo(PATH_AT), 'PA_HI': hi(PATH_AT), 'SO_LO': lo(PSTORE), 'SO_HI': hi(PSTORE)}
    def sub(s):
        for k in sorted(rep, key=len, reverse=True):
            s = s.replace(k, rep[k])
        return s
    kit_src = sub(SRC_KIT)
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    kit_code = bytes(ks.asm(kit_src, CODE)[0])
    kit_code += b'\x00\xbf' * (len(kit_code) % 4 // 2)        # boot starts 4-aligned
    code = kit_code + bytes(ks.asm(sub(SRC_BOOT), CODE + len(kit_code))[0])
    boot_at = CODE + len(kit_code)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    ins = list(md.disasm(code, CODE))
    assert sum(i.size for i in ins) == len(code), 'code does not disassemble cleanly'
    starts = {i.address for i in ins}
    seq = [i for i in ins if i.address >= boot_at]           # labels found in the assembled code itself
    bx_r0 = [i for i in seq if i.mnemonic == 'bx' and i.op_str == 'r0']
    bx_lr = [i for i in seq if i.mnemonic == 'bx' and i.op_str == 'lr']
    stores = [i for i in seq if i.mnemonic == 'str' and i.op_str == 'r4, [r6]']
    assert len(bx_r0) == 1 and len(bx_lr) == 1 and len(stores) == 1
    copy_at = bx_r0[0].address + bx_r0[0].size
    load_at = bx_lr[0].address + bx_lr[0].size
    store_at = stores[0].address
    assert {copy_at, load_at, store_at} <= starts
    for i in ins:
        if i.mnemonic.startswith(('b', 'cb')) and i.mnemonic not in ('bic', 'bics', 'bx', 'blx', 'bfc', 'bfi'):
            t = int(i.op_str.split('#')[-1], 16)
            if i.mnemonic == 'bl':                 # keystone trap #2: a widened branch shifts later absolute calls
                assert t in EXTERNAL or t in (copy_at, store_at), 'bl at %#x lands on %#x' % (i.address, t)
            else:
                assert t in starts, 'branch at %#x' % i.address
        assert 'pc' not in i.op_str or i.mnemonic.startswith('pop'), 'pc use at %#x' % i.address
    assert sorted(int(i.op_str.split('#')[-1], 16) for i in ins if i.mnemonic == 'bl') == sorted(
        [copy_at, copy_at, store_at, MEM_LOAD, 0x60033098, 0x600330EC, 0x60033088])
    assert CODE + len(code) <= PATH_AT, 'code runs into the path (%d B, room %d)' % (len(code), PATH_AT - CODE)
    call = bytes(ks.asm('bl #%#x' % CODE, CALL_SITE)[0])
    c = list(md.disasm(call, CALL_SITE))
    assert len(c) == 1 and c[0].mnemonic == 'bl' and int(c[0].op_str.split('#')[-1], 16) == CODE
    loads = []
    for s in LOAD_SITES:
        b = bytes(ks.asm('bl #%#x' % load_at, s)[0])
        c = list(md.disasm(b, s))
        assert len(c) == 1 and c[0].mnemonic == 'bl' and int(c[0].op_str.split('#')[-1], 16) == load_at
        loads.append(b)
    return code, call, boot_at, load_at, loads


# ================================================================ PITCH: sounds stored at a lower rate
# The engine plays 1 stored sample per output sample (FUN_01014096 = reader {start, end, pos}, called per sample per
# voice by the fast-RAM render loop FUN_010140fe). Each voice (0x40 B at 0x2000b0b8) has an unused word at +4, zeroed
# at init (FUN_6005b7ec) and touched by nothing else: STEP = (step Q15 << 16) | interp flag (bit 15) | frac Q15.
# 0 = the stock path. NOTE-ON: the only voice start is `bl FUN_6005ba84` at 0x6005b832 (r0 = wav, r1 = voice+8);
# NOTEON calls it, then sets the step from the WAV's own rate field (+24): 22050 -> 0x4000, 11025 -> 0x2000,
# >= 44100 -> 0; the byte-rate field (+28) != rate * 2 means interpolate. The fast reader runs from the fast-RAM gap
# (varispeed's MPU region 7, 0x01016000-0x01018000 RW+X; varispeed's part ends <= 0x01016944; the gap holds only power-on
# leftovers) and is copied there by NOTEON on first use, guarded by a marker = a fingerprint of THIS
# build's reader. FUN_01014096's first instruction -> b.w FAST_RUN (patched in its image copy at 0x60193bda).
NOTE_SITE = 0x6005B832
BA84 = 0x6005BA84
POCKET_A = (0x60052C38, 0x60052CB0)             # 120 B (4-aligned start), dead: end of the varispeed region, not used by
                                                # it; holds the fast reader's SOURCE (copied as words)
POCKET_B = (0x6005358A, 0x60053674)             # 234 B, dead (end of the CC layer's region): NOTEON
FAST_RUN = 0x01017D00                           # in MPU region 7, above varispeed (<= 0x01016944), below .data 0x01017e00
READER = 0x01014096
READER_IMG = 0x6017FE44 + READER - 0x01000300   # = 0x60193bda: where the boot copy takes it from
READER_ORIG = bytes.fromhex('03688268 9a420ad3')    # ldr r3,[r0]; ldr r2,[r0,#8]; cmp r2,r3; blo 

SRC_FAST = r"""
reader:
    ldr     r12, [r0, #-4]
    ldr     r3, [r0]
    ldr     r2, [r0, #8]
    cmp     r2, r3
    blo     r_end
    ldr     r3, [r0, #4]
    cmp     r2, r3
    bhs     r_end
    cmp     r12, #0
    bne     r_pitch
    ldrsh.w r3, [r2]
    str     r3, [r1]
    adds    r2, #2
    str     r2, [r0, #8]
    movs    r0, #1
    bx      lr
r_pitch:
    push    {r4, r5, r6}
    ldrsh.w r4, [r2]
    ubfx    r5, r12, #0, #15
    tst     r12, #0x8000
    beq     r_hold
    adds    r6, r2, #2
    cmp     r6, r3
    bhs     r_hold
    ldrsh.w r6, [r2, #2]
    subs    r6, r6, r4
    muls    r6, r5, r6
    add.w   r4, r4, r6, asr #15
r_hold:
    str     r4, [r1]
    add.w   r5, r5, r12, lsr #16
    lsrs    r6, r5, #15
    add.w   r2, r2, r6, lsl #1
    str     r2, [r0, #8]
    bfi     r12, r5, #0, #15
    str     r12, [r0, #-4]
    pop     {r4, r5, r6}
    movs    r0, #1
    bx      lr
r_end:
    movs    r0, #0
    str     r0, [r1]
    subs    r0, #1
    bx      lr
"""

SRC_NOTEON = r"""
noteon:
    push    {r4, r5, r6, lr}
    mov     r5, r0
    mov     r6, r1
    movw    r2, #MK_LO
    movt    r2, #MK_HI
    ldr     r3, [r2]
    movw    r12, #MG2_LO
    movt    r12, #MG2_HI
    cmp     r3, r12
    beq     n_ready
    movw    r0, #SRC_LO
    movt    r0, #SRC_HI
    movw    r1, #RUN_LO
    movt    r1, #RUN_HI
    movs    r3, #NWORDS
n_cp:
    ldr     r4, [r0], #4
    str     r4, [r1], #4
    subs    r3, #1
    bne     n_cp
    str     r12, [r2]
    dsb     sy
    isb     sy
n_ready:
    mov     r0, r5
    mov     r1, r6
    bl      #0x6005ba84
    movs    r1, #0
    cmp     r0, #0
    blt     n_set
    ldr     r2, [r5, #24]
    movw    r3, #44100
    cmp     r2, r3
    bhs     n_set
    movw    r3, #48696
    mul     r12, r2, r3
    lsrs    r12, r12, #16
    cmp     r12, #0
    beq     n_set
    lsls    r1, r12, #16
    ldr     r3, [r5, #28]
    cmp.w   r3, r2, lsl #1
    it      ne
    orrne   r1, r1, #0x8000
n_set:
    str     r1, [r6, #-4]
    pop     {r4, r5, r6, pc}
"""


def pitch_parts():
    """-> (fast reader bytes at FAST_RUN, its marker, noteon bytes at POCKET_A, entry patch at READER)."""
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    fast = bytes(ks.asm(SRC_FAST, FAST_RUN)[0])
    fast += b'\x00\xbf' * (len(fast) % 4 // 2)
    ins = list(md.disasm(fast, FAST_RUN))
    assert sum(i.size for i in ins) == len(fast), 'fast reader does not disassemble cleanly'
    starts = {i.address for i in ins}
    for i in ins:
        assert i.mnemonic not in ('bl', 'blx'), 'the fast reader must not call anything'
        if i.mnemonic.startswith(('b', 'cb')) and i.mnemonic not in ('bic', 'bics', 'bx', 'bfc', 'bfi'):
            assert int(i.op_str.split('#')[-1], 16) in starts, 'fast branch at %#x' % i.address
        assert 'pc' not in i.op_str or i.mnemonic.startswith('pop'), 'pc use at %#x' % i.address
    mark = FAST_RUN + len(fast)
    assert mark + 4 <= 0x01017E00
    magic = (zlib.crc32(fast) | 1) & 0xFFFFFFFF            # this build's reader only; never 0
    assert len(fast) <= POCKET_A[1] - POCKET_A[0], 'fast reader does not fit pocket A (%d B)' % len(fast)
    rep = {'MK_LO': lo(mark), 'MK_HI': hi(mark), 'MG2_LO': lo(magic), 'MG2_HI': hi(magic), 'SRC_LO': lo(POCKET_A[0]),
           'SRC_HI': hi(POCKET_A[0]), 'RUN_LO': lo(FAST_RUN), 'RUN_HI': hi(FAST_RUN), 'NWORDS': '#%d' % (len(fast) // 4)}
    src = SRC_NOTEON
    for k in sorted(rep, key=len, reverse=True):
        src = src.replace(k, rep[k])
    src = src.replace('##', '#')
    note_at = POCKET_B[0]
    note = bytes(ks.asm(src, note_at)[0])
    assert note_at + len(note) <= POCKET_B[1], 'noteon does not fit pocket B (%d B)' % len(note)
    nins = list(md.disasm(note, note_at))
    assert sum(i.size for i in nins) == len(note)
    nst = {i.address for i in nins}
    for i in nins:
        if i.mnemonic.startswith(('b', 'cb')) and i.mnemonic not in ('bic', 'bics', 'bx', 'bfc', 'bfi'):
            t = int(i.op_str.split('#')[-1], 16)
            assert (t == BA84) if i.mnemonic == 'bl' else (t in nst), 'noteon branch at %#x' % i.address
    assert [i.mnemonic for i in nins if i.mnemonic == 'bl'] == ['bl']
    assert [i.mnemonic for i in nins if i.mnemonic in ('dsb', 'isb')] == ['dsb', 'isb']
    entry = bytes(ks.asm('b.w #%#x' % FAST_RUN, READER)[0])
    e = list(md.disasm(entry, READER))
    assert len(e) == 1 and e[0].mnemonic == 'b.w' and int(e[0].op_str.split('#')[-1], 16) == FAST_RUN
    call = bytes(ks.asm('bl #%#x' % note_at, NOTE_SITE)[0])
    c = list(md.disasm(call, NOTE_SITE))
    assert len(c) == 1 and c[0].mnemonic == 'bl' and int(c[0].op_str.split('#')[-1], 16) == note_at
    return fast, mark, magic, note, entry, call


def pitch_apply(p, stock):
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    c = list(md.disasm(bytes(p[NOTE_SITE - B:NOTE_SITE - B + 4]), NOTE_SITE))
    assert len(c) == 1 and c[0].mnemonic == 'bl' and int(c[0].op_str.split('#')[-1], 16) == BA84, 'note site not stock'
    assert bytes(p[READER_IMG - B:READER_IMG - B + 8]) == READER_ORIG, 'fast reader not stock in the image'
    for a, b in (POCKET_A, POCKET_B):
        assert p[a - B:b - B] == stock[a - B:b - B], 'pocket %#x already used' % a
    fast, mark, magic, note, entry, call = pitch_parts()
    p[POCKET_A[0] - B:POCKET_A[0] - B + len(fast)] = fast
    p[POCKET_B[0] - B:POCKET_B[0] - B + len(note)] = note
    p[READER_IMG - B:READER_IMG - B + 4] = entry
    p[NOTE_SITE - B:NOTE_SITE - B + 4] = call
    return fast, note


def apply(plain, stock, cc, tail):
    """plain = image with varispeed already in it, stock = the untouched image, tail = the erased flash offset BOOT looks at.
    -> (image, code bytes). Refuses if any place it writes is not still Roland's code."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    p = bytearray(plain)
    mailbox = struct.unpack_from('<I', p, MAILBOX_LIT - B)[0]
    assert mailbox == 0x63DEABDC, 'CC mailbox literal moved'
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    c = list(md.disasm(bytes(p[CALL_SITE - B:CALL_SITE - B + 4]), CALL_SITE))
    assert len(c) == 1 and c[0].mnemonic == 'bl' and int(c[0].op_str.split('#')[-1], 16) == BB74, 'call site not stock'
    assert struct.unpack_from('<I', p, ENTRY_LIT - B)[0] == MAIN, 'entry literal not stock'
    assert p[REGION_LO - B:REGION_HI - B] == stock[REGION_LO - B:REGION_HI - B], 'cave region already used'
    for s in LOAD_SITES:
        c = list(md.disasm(bytes(p[s - B:s - B + 4]), s))
        assert len(c) == 1 and c[0].mnemonic == 'bl' and int(c[0].op_str.split('#')[-1], 16) == MEM_LOAD, \
            'load site %#x not stock' % s
    assert bytes(p[0x60008330 - B:0x60008333 - B]) == b'rb\0', 'fopen mode string moved'
    code, call, boot, load_at, loads = assemble(mailbox, cc, tail)
    p[CALL_SITE - B:CALL_SITE - B + 4] = call
    struct.pack_into('<I', p, ENTRY_LIT - B, boot | 1)
    for s, b in zip(LOAD_SITES, loads):
        p[s - B:s - B + 4] = b
    p[REGION_LO - B:REGION_HI - B] = b'\0' * (REGION_HI - REGION_LO)
    p[CODE - B:CODE - B + len(code)] = code
    assert len(PATH) <= STATE - PATH_AT
    p[PATH_AT - B:PATH_AT - B + len(PATH)] = PATH
    pitch_apply(p, stock)
    return bytes(p), code


def patch_ranges():
    """[(start, end)] of every address this patch may change (for the verifier)."""
    return [(a, a + 4) for a in (CALL_SITE, ENTRY_LIT, NOTE_SITE, READER_IMG) + LOAD_SITES] + [
        (REGION_LO, REGION_HI), POCKET_A, POCKET_B]
