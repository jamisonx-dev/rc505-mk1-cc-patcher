"""RC-505 mk1 firmware repack: LZSS encoder + a bit-exact model of the BOOTLOADER's decoder + file builder.

2026-11-15. Everything here was derived from rc505_v201_boot_01000000.bin (boot.asm 0x010006a6-0x01000826) and from the
Updater (see FINDINGS.md). Files packed this way have been installed on a unit many times.

Decoder facts used (read from the bootloader):
  * ring buffer of 4096 bytes; only the first 0xFEE (4078) slots are zeroed at start, the write pointer starts at 4078,
    so slots 4078..4095 hold UNDEFINED bytes until the first 18 output bytes have been written;
  * flags: one byte per 8 items, LSB first, bit 1 = literal, bit 0 = match;
  * match = 2 bytes a,b: slot = a | ((b & 0xF0) << 4), length = (b & 0x0F) + 3;
  * it stops only when it processes a LITERAL item after the output is full (matches past the end are skipped silently
    and it keeps reading), so a stream must end with a literal item.

Usage:
  py -I rc505_repack.py noop RC505PRG.BIN out_dir        # repack the Appli block unchanged -> out_dir/RC505PRG.BIN
  py -I rc505_repack.py selftest RC505PRG.BIN
"""
import os
import struct
import sys

APPLI = 0x40000
HDR = 0x40
RING = 4096
START = 4078


def model_decode(src, outlen, strict=True):
    """Bit-exact model of the bootloader decoder. Returns (output, bytes_consumed).
    strict=True raises if a match reads a ring slot that the real decoder leaves undefined."""
    win = bytearray(RING)
    defined = bytearray(RING)
    for i in range(START):
        defined[i] = 1          # memset(win, 0, 0xFEE)
    r = START
    out = bytearray()
    i = 0
    flags = 0
    ff = b'\xff' * 8            # what the flash holds after the block
    n = len(src)

    def rd(k):
        return src[k] if k < n else 0xFF

    while True:
        flags >>= 1
        if not flags & 0x100:
            flags = rd(i) | 0xFF00
            i += 1
        if flags & 1:
            c = rd(i)
            i += 1
            if len(out) >= outlen:
                return bytes(out), i
            out.append(c)
            win[r] = c
            defined[r] = 1
            r = (r + 1) & 0xFFF
        else:
            a = rd(i)
            b = rd(i + 1)
            i += 2
            off = a | ((b & 0xF0) << 4)
            ln = (b & 0x0F) + 3
            for k in range(ln):
                if len(out) >= outlen:
                    continue
                s = (off + k) & 0xFFF
                if strict and not defined[s]:
                    raise ValueError('match reads undefined ring slot %d at output %d' % (s, len(out)))
                c = win[s]
                out.append(c)
                win[r] = c
                defined[r] = 1
                r = (r + 1) & 0xFFF


def encode(data):
    """Greedy LZSS in the bootloader's format. Ends with a literal item so the decoder stops."""
    n = len(data)
    V = bytes(START) + data          # V index q  <->  ring slot q & 0xFFF
    out = bytearray()
    flag_pos = None
    flag_bit = 8
    flag_val = 0

    def start_group():
        nonlocal flag_pos, flag_bit, flag_val
        flag_pos = len(out)
        out.append(0)
        flag_bit = 0
        flag_val = 0

    def put(is_literal, payload):
        nonlocal flag_bit, flag_val
        if flag_bit == 8:
            start_group()
        if is_literal:
            flag_val |= 1 << flag_bit
        flag_bit += 1
        out.extend(payload)
        out[flag_pos] = flag_val

    j = 0
    while j < n:
        p = START + j
        best_len = 0
        best_q = 0
        rem = n - j
        if rem >= 3:
            key = V[p:p + 3]
            lo = max(0, p - 4095)
            end = p + 2
            tries = 0
            while tries < 40:
                q = V.rfind(key, lo, end)
                if q < 0:
                    break
                L = 3
                maxl = 18 if rem > 18 else rem
                while L < maxl and V[q + L] == V[p + L]:
                    L += 1
                if L > best_len:
                    best_len, best_q = L, q
                    if L == maxl:
                        break
                end = q + 2
                tries += 1
        if best_len >= 3:
            off = best_q & 0xFFF
            put(False, bytes((off & 0xFF, ((off >> 4) & 0xF0) | (best_len - 3))))
            j += best_len
        else:
            put(True, bytes((data[j],)))
            j += 1
    # ending: next item must be a literal; give it one dummy byte
    put(True, b'\x00')
    # remaining unused flag bits -> literal (1) so nothing odd follows
    while flag_bit < 8:
        flag_val |= 1 << flag_bit
        flag_bit += 1
    out[flag_pos] = flag_val
    return bytes(out)


def read_block(fw, off):
    h = fw[off:off + HDR]
    load, hl, csz, chk, load2, usz = struct.unpack_from('<6I', h, 0x28)
    return h, csz, chk, usz, fw[off + HDR:off + HDR + csz]


def build(fw, new_comp, usz):
    h = bytearray(fw[APPLI:APPLI + HDR])
    struct.pack_into('<I', h, 0x30, len(new_comp))
    struct.pack_into('<I', h, 0x34, sum(new_comp) & 0xFFFFFFFF)
    struct.pack_into('<I', h, 0x3C, usz)
    blk = bytes(h) + new_comp
    out = bytearray(fw[:APPLI]) + blk
    out += b'\xff' * (len(fw) - len(out))
    assert len(out) == len(fw), 'new block does not fit in the 2 MB image'
    return bytes(out)


def selftest(fw):
    h, csz, chk, usz, comp = read_block(fw, APPLI)
    print('Appli: compressed %#x, uncompressed %#x, byte sum %#x' % (csz, usz, chk))
    assert sum(comp) & 0xFFFFFFFF == chk
    plain, used = model_decode(comp, usz)
    print('model decode of the ORIGINAL stream: %d bytes, consumed %d of %d' % (len(plain), used, csz))
    return plain


def main():
    mode = sys.argv[1]
    fw = open(sys.argv[2], 'rb').read()
    if mode == 'selftest':
        selftest(fw)
        return
    assert mode == 'noop'
    outdir = sys.argv[3]
    plain = selftest(fw)
    ref = os.path.join(os.path.dirname(os.path.abspath(sys.argv[2])), 'rc505_v201_app_60000000.bin')
    if os.path.exists(ref):
        print('model output == rc505_v201_app_60000000.bin (our earlier decode):', plain == open(ref, 'rb').read())
    comp = encode(plain)
    print('re-encoded: %#x bytes (original %#x)' % (len(comp), read_block(fw, APPLI)[1]))
    back, used = model_decode(comp, len(plain))
    print('model decode of the NEW stream identical to original output:', back == plain, '(consumed %d of %d)' % (used, len(comp)))
    assert back == plain
    new_fw = build(fw, comp, len(plain))
    os.makedirs(outdir, exist_ok=True)
    open(os.path.join(outdir, 'RC505PRG.BIN'), 'wb').write(new_fw)
    print('wrote', os.path.join(outdir, 'RC505PRG.BIN'), len(new_fw), 'bytes')


if __name__ == '__main__':
    main()
