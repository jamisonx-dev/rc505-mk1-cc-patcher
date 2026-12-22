#!/usr/bin/env python3
"""
rc505_params.py -- author arbitrary deep parameters (master comp/reverb, noise
gate, FX params, EQ, ...) into a Boss RC-505 mk1 MEMORY.RC0 / SYSTEM.RC0, on the
computer, in USB STORAGE mode. Companion to rc505_assign.py (which does ASSIGNs).

Every deep param is a flat <Tag>int</Tag> inside a block. This does byte-clean
edits: only the digits inside the targeted <Tag> change; all other bytes are
preserved (the edit shape the unit accepts -- see FORMAT.md, Rosetta-verified).

Blocks (MEMORY.RC0, one set per <mem id="N">):
    MASTER      -> Lvl, Tmp, Cs(comp), Rv(reverb), PhOut, PhOutTr
    INPUT_FX    -> bank cfg: Sw(on/off), Sel(0/1/2=A/B/C), Typ1/Typ2/Typ3(type idx)
    INPUT_FX1/2/3 -> slot A/B/C params for ALL fx types (active Typ selects which)
    TRACK_FX / TRACK_FX1/2/3 / BEAT_FX1/2/3  -> same idea for track/beat fx
Blocks (SYSTEM.RC0): INPUT_OUTPUT (InNsThrs gate, InSrc, LineOutLvl), MIDI, USB, ...

Value encodings (stored int -> what the unit shows) -- Rosetta-verify before trust:
    DefaultType   stored == shown, 0..100            (reverb Rv, most fx depths)
    ThresholdType shown = stored-20 dB, stored 0..40  (comp Cs, EQ bands, dynamics; 20=0dB)
    LevelType     shown = stored*2, stored 0..100      (levels, NS gate InNsThrs)
    TempoType     shown = stored*0.1 BPM, stored 400..2500
    PanType       shown = stored-50, stored 0..100      (50=CENTER)
    RateType      0..100 (+ 101..113 = note values)
Helpers below convert human units -> stored.

CLI:
    python3 rc505_params.py MEMORY.RC0 --mem all --block MASTER --set Cs=<db+20> Rv=<0..100>
    python3 rc505_params.py SYSTEM.RC0 --sys --block INPUT_OUTPUT --set InNsThrs=<0..100>
    (append --dry to preview; writes <file>.new otherwise)
"""
import re, sys

# ---- value-encoding helpers (human -> stored) ---------------------------------
def comp_db(db):    return max(0, min(40, int(round(db)) + 20))     # ThresholdType, -20..+20 dB
def eq_db(db):      return comp_db(db)
def level(shown):   return max(0, min(100, int(round(shown))))     # unit shows 1:1 (NS gate verified 1:1)
def gate(shown):    return max(0, min(100, int(round(shown))))     # InNsThrs stored==shown, 0..100 [unit-verified 2026-09-08]
def tempo_bpm(bpm): return max(400, min(2500, int(round(bpm*10)))) # TempoType
def pan(shown):     return max(0, min(100, int(round(shown))+50))  # PanType, shown -50..+50

# ---- byte-clean editing --------------------------------------------------------
def _mem_spans(data):
    starts = [(int(m.group(1)), m.start()) for m in re.finditer(rb'<mem id="(\d+)">', data)]
    out = []
    for k, (mid, s) in enumerate(starts):
        e = starts[k+1][1] if k+1 < len(starts) else (data.find(b'</database>') if data.find(b'</database>')>=0 else len(data))
        out.append((mid, s, e))
    return out

def _set_in_region(region, tag, value):
    t = tag.encode()
    rx = re.compile(rb'(<' + re.escape(t) + rb'>)(-?\d+)(</' + re.escape(t) + rb'>)')
    n = [0]
    def sub(m):
        n[0] += 1
        return m.group(1) + str(int(value)).encode() + m.group(3)
    return rx.sub(sub, region, count=1), n[0]

def _block_span(region, block):
    if block is None:
        return 0, len(region)
    b = block.encode()
    a = region.find(b'<' + b + b'>')
    if a < 0: return None
    e = region.find(b'</' + b + b'>', a)
    if e < 0: return None
    return a, e + len(b'</' + b + b'>')

def set_param_memory(data, block, tag, value, mem_ids=None):
    """Set <tag>=value inside <block> of each targeted mem (None=all). -> (data, n)."""
    out = bytearray(); last = 0; total = 0
    for (mid, s, e) in _mem_spans(data):
        if mem_ids is not None and mid not in mem_ids:
            continue
        region = data[s:e]
        bs = _block_span(region, block)
        if bs is None:
            continue
        ba, be = bs
        newblock, n = _set_in_region(region[ba:be], tag, value)
        if n:
            newregion = region[:ba] + newblock + region[be:]
            out += data[last:s] + newregion
            last = e; total += n
    out += data[last:]
    return bytes(out), total

def set_param_system(data, block, tag, value):
    """Set <tag>=value inside <block> of a SYSTEM.RC0 (single section). -> (data, n)."""
    bs = _block_span(data, block)
    if bs is None:
        return data, 0
    ba, be = bs
    newblock, n = _set_in_region(data[ba:be], tag, value)
    return data[:ba] + newblock + data[be:], n

# ---- CLI -----------------------------------------------------------------------
def main(argv):
    if len(argv) < 1 or argv[0].startswith("--"):
        print(__doc__); return
    path = argv[0]
    sysmode = "--sys" in argv
    dry = "--dry" in argv
    block = None
    if "--block" in argv: block = argv[argv.index("--block")+1]
    mem_ids = None
    if "--mem" in argv:
        v = argv[argv.index("--mem")+1]
        mem_ids = None if v == "all" else [int(x) for x in v.split(",")]
    sets = []
    if "--set" in argv:
        for kv in argv[argv.index("--set")+1:]:
            if kv.startswith("--"): break
            k, val = kv.split("="); sets.append((k, int(val)))
    data = open(path, "rb").read()
    total = 0
    for tag, val in sets:
        if sysmode:
            data, n = set_param_system(data, block, tag, val)
        else:
            data, n = set_param_memory(data, block, tag, val, mem_ids)
        print(f"  {block}/{tag} = {val}  -> {n} location(s)")
        total += n
    if total == 0:
        print("no matches -- check block/tag names"); return
    if dry:
        print("[--dry] not written"); return
    open(path+".new", "wb").write(data)
    print(f"wrote {path}.new")

if __name__ == "__main__":
    main(sys.argv[1:])
