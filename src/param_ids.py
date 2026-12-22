import struct, sys
# Writes a tab-separated id table for the memory/system files (groups 0, 1, 2) and prints a summary.
d = open(sys.argv[1], 'rb').read()
out = sys.argv[2]
base = 0x60000000
def w(a):
    return struct.unpack_from('<I', d, a - base)[0]
def ok(p):
    return base <= p < base + len(d)
def s(p, n):
    return d[p - base:p - base + n].decode('latin1').strip().replace('\n', '')

blocks_pool = {0: 0x60014f20, 1: 0x60014f24, 2: 0x60014f28}
fields_pool = {0: 0x60014f34, 1: 0x60014f38, 2: 0x60014f3c}
counts = {}
for g in range(3):
    gid, cnt, stride = [w(0x600c3118 + g * 12 + k * 4) for k in range(3)]
    counts[gid] = cnt
rows = []
for gid in (0, 1, 2):
    bt = w(blocks_pool[gid]); ft = w(fields_pool[gid])
    for j in range(counts[gid]):
        optr, olen, cptr, clen = struct.unpack_from('<4I', d, bt + j * 16 - base)
        tag = s(optr, olen)
        ftp, nf, first = struct.unpack_from('<3I', d, ft + j * 12 - base)
        for i in range(nf):
            fo, fl, fc, fcl = struct.unpack_from('<4I', d, ftp + i * 16 - base)
            rows.append((first + i, gid, tag, s(fo, fl)))
rows.sort()
with open(out, 'w', encoding='utf-8') as f:
    f.write('id_hex\tid_dec\tgroup\tblock\ttag\n')
    for r in rows:
        f.write('0x%03x\t%d\t%d\t%s\t%s\n' % (r[0], r[0], r[1], r[2], r[3]))
print(len(rows), 'rows; groups:', {g: counts[g] for g in counts})
print('id range', hex(rows[0][0]), hex(rows[-1][0]))
# duplicates across groups (group 0 vs 1 should not overlap in ids)
seen = {}
dup = 0
for r in rows:
    if r[0] in seen and seen[r[0]] != r[1:]:
        dup += 1
    seen[r[0]] = r[1:]
print('conflicting duplicate ids:', dup)
