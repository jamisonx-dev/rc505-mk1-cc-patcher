"""Check an RC505PRG.BIN the way the Updater does (see FINDINGS.md), and diff it against the stock file.
Usage: py -I check_update_file.py NEW.BIN STOCK.BIN ROMINFO.TXT          Import: run(new, stock, info, say) -> True / False"""
import struct
import sys


def run(new, stock, info, say=print):
    """new / stock = RC505PRG.BIN bytes, info = ROMINFO.TXT bytes. True when every test passes."""
    ok = True

    def check(label, cond):
        nonlocal ok
        say(('PASS ' if cond else 'FAIL ') + label)
        ok = ok and bool(cond)

    first, last, size = [int(x) for x in info[:14].decode().split(',')]
    say('ROMINFO.TXT: first=%d last=%d size=%d -> flash %#x..%#x' % (first, last, size, first * size, (last + 1) * size))
    check('ROMINFO well formed (size != 0, first <= last)', size != 0 and first <= last)
    check('file is at least (last+1)*size bytes', len(new) >= (last + 1) * size)
    check('file size equals stock (%#x)' % len(stock), len(new) == len(stock))
    check('16-byte name at first*size is BSSESC2:Appli', new[first * size:first * size + 16] == b'BSSESC2:Appli   ')
    for name, off, label in ((b'BSSESC2:Updater ', 0x2000, 'Updater'), (b'BSSESC2:Appli   ', 0x40000, 'Appli')):
        h = new[off:off + 0x40]
        csz = struct.unpack_from('<I', h, 0x30)[0]
        chk = struct.unpack_from('<I', h, 0x34)[0]
        data = new[off + 0x40:off + 0x40 + csz]
        check('%s: name ok' % label, h[:16] == name)
        check('%s: byte sum of %#x bytes == header %#x' % (label, csz, chk), sum(data) & 0xFFFFFFFF == chk)
    end = 0x40040 + struct.unpack_from('<I', new, 0x40030)[0]
    check('Appli block ends (%#x) inside the image' % end, end <= len(new))
    check('everything after the Appli block is 0xFF', set(new[end:]) <= {0xFF})
    check('bytes 0x0-0x3FFFF (bootloader + Updater) identical to stock', new[:0x40000] == stock[:0x40000])
    diff = [i for i in range(0x40000, 0x40040) if new[i] != stock[i]]
    check('only the compressed size (0x30-0x33) and checksum (0x34-0x37) words differ in the header',
          all(0x30 <= i - 0x40000 < 0x38 for i in diff))
    check('uncompressed size and load address unchanged',
          new[0x40028:0x4002C] == stock[0x40028:0x4002C] and new[0x4003C:0x40040] == stock[0x4003C:0x40040])
    say('ALL PASS' if ok else 'SOMETHING FAILED')
    return ok


if __name__ == '__main__':
    sys.exit(0 if run(open(sys.argv[1], 'rb').read(), open(sys.argv[2], 'rb').read(), open(sys.argv[3], 'rb').read()) else 1)
