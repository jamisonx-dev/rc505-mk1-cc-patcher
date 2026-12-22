"""Show / clear the Control Flow Guard flag of a Windows .exe.     py -I pe_cfg.py show|clear FILE.exe [...]

Why (found 2026-11-15): PyInstaller's launcher .exe is built with Control Flow Guard on. In a CFG process Windows kills
any guarded indirect call into memory that was not registered as a call target, and the Unicorn emulator's DLL makes
exactly such calls into the machine code it generates, so every packaged program died on its first emulator call with
exit code 0xC0000409 (python.exe is not a CFG image, which is why the same code ran from source). Clearing the one flag
bit IMAGE_DLLCHARACTERISTICS_GUARD_CF (0x4000) in the .exe header turns enforcement off for that process.
"""
import struct
import sys

GUARD_CF = 0x4000


def flag_offset(data):
    pe = struct.unpack_from('<I', data, 0x3C)[0]
    assert data[pe:pe + 4] == b'PE\0\0', 'not a PE file'
    return pe + 24 + 70                                 # optional header starts at pe+24; DllCharacteristics is at +70 (PE32 and PE32+)


def has_cfg(path):
    data = open(path, 'rb').read(4096)
    return bool(struct.unpack_from('<H', data, flag_offset(data))[0] & GUARD_CF)


def clear_cfg(path):
    with open(path, 'r+b') as f:
        data = f.read(4096)
        off = flag_offset(data)
        val = struct.unpack_from('<H', data, off)[0]
        f.seek(off)
        f.write(struct.pack('<H', val & ~GUARD_CF))
    return bool(val & GUARD_CF)


if __name__ == '__main__':
    for p in sys.argv[2:]:
        if sys.argv[1] == 'clear':
            print('%s: CFG was %s, now off' % (p, 'on' if clear_cfg(p) else 'off'))
        else:
            print('%s: CFG %s' % (p, 'on' if has_cfg(p) else 'off'))
