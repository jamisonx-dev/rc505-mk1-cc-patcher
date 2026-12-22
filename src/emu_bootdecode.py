"""Run the RC-505 BOOTLOADER's own LZSS routine (0x010006a6) in Unicorn on an Appli block.

The bootloader is taken from the firmware file itself: it is the first 0x2000 bytes of RC505PRG.BIN (raw, not compressed). Stubs only the two hardware touches: the DMA refill helper 0x01000650 (skipped) and the busy-poll
via [0x020030f0] (returns 0). The source pointer is parked in plain RAM away from the buffer-wrap addresses the routine compares against.

Usage: py -I emu_bootdecode.py RC505PRG.BIN [more.bin ...]   -> decodes the Appli block of each and compares to the stock decode.
Import: run(fw) -> (decoded bytes, compressed bytes consumed, compressed size in the header)
"""
import struct
import sys
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UcError
from unicorn.arm_const import *

BOOT_LEN = 0x2000
ENTRY = 0x010006A6
SKIP = 0x01000650
SENT = 0x01005000        # return sentinel
SRC = 0x30000000
DST = 0x50000000


def run(fw):
    h = fw[0x40000:0x40040]
    load, hl, csz, chk, load2, usz = struct.unpack_from('<6I', h, 0x28)
    stream = fw[0x40040:0x40040 + csz] + b'\xff' * 64      # flash after the block is erased (0xFF)
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(0x01000000, 0x20000)
    uc.mem_write(0x01000000, fw[:BOOT_LEN])
    uc.mem_write(0x01004000, bytes.fromhex('00207047'))    # movs r0,#0 ; bx lr
    uc.mem_map(0x02000000, 0x10000)
    uc.mem_write(0x020030F0, struct.pack('<I', 0x01004001))
    uc.mem_map(0x20000000, 0x10000)
    uc.mem_map(SRC, 0x200000)
    uc.mem_write(SRC, stream)
    uc.mem_map(DST, 0x200000)
    uc.mem_write(0x0101001C, struct.pack('<I', SRC))       # [0x01010018 + 4] = current source pointer
    uc.reg_write(UC_ARM_REG_SP, 0x20008000)
    uc.reg_write(UC_ARM_REG_R0, 0)
    uc.reg_write(UC_ARM_REG_R1, DST)
    uc.reg_write(UC_ARM_REG_R2, usz)
    uc.reg_write(UC_ARM_REG_LR, SENT | 1)

    def hook(uc_, addr, size, ud):
        if addr == SKIP:
            uc_.reg_write(UC_ARM_REG_PC, uc_.reg_read(UC_ARM_REG_LR))

    uc.hook_add(UC_HOOK_CODE, hook, begin=SKIP, end=SKIP)
    uc.emu_start(ENTRY | 1, SENT, count=400_000_000)
    out = bytes(uc.mem_read(DST, usz))
    ptr = struct.unpack('<I', bytes(uc.mem_read(0x0101001C, 4)))[0]
    return out, ptr - SRC, csz


def main():
    import rc505_env as env
    import rc505_repack as rp
    _, _, _, usz, comp = rp.read_block(env.load_stock(), rp.APPLI)
    stock = bytes(rp.model_decode(comp, usz)[0])
    for path in sys.argv[1:]:
        fw = open(path, 'rb').read()
        try:
            out, consumed, csz = run(fw)
        except UcError as e:
            print(path, 'EMULATION ERROR', e)
            continue
        print('%s: compressed %d, source bytes read by the real routine %d, output %d bytes, identical to stock decode: %s'
              % (path, csz, consumed, len(out), out == stock))


if __name__ == '__main__':
    main()
