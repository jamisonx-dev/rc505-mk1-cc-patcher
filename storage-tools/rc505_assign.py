#!/usr/bin/env python3
"""
rc505_assign.py -- author ASSIGN settings across ALL (or selected) memories of a
Boss RC-505 mk1 MEMORY.RC0 file, on the computer, in USB STORAGE mode.

Bypasses the per-memory 16-assign menu hell: define a template once, stamp it into
every memory. Byte-clean edits (only the digits inside the six assign tags change;
all other bytes preserved) -- the exact edit shape the unit accepted 2026-09-08.

Format + verification: see FORMAT.md in this folder. Enum tables lifted verbatim
from westlicht/rc505-editor and checked on a real unit (Src CC1=16,
SrcMod 0=MOMENT, Tgt 35=ALL START/STOP; min/max are dashes/ignored for trigger
targets, meaningful only for continuous ones).

Usage (produces MEMORY.RC0.new next to the input; NEVER writes the device itself):
    python3 rc505_assign.py MEMORY.RC0 template.json          # apply + summary
    python3 rc505_assign.py MEMORY.RC0 template.json --dry     # show diff, no write
    python3 rc505_assign.py --list-targets                     # print target names
    python3 rc505_assign.py --list-sources                     # print source names

template.json:
    { "mem_ids": "all",            # or [0,1,2] (0-based; unit shows mem N as "N+1")
      "clear_others": true,        # set every non-listed slot Sw=0 (recommended)
      "assigns": [
        {"slot":1,"src":{"cc":1},"srcmod":"MOMENT","tgt":"ALL START/STOP","min":0,"max":127},
        {"slot":2,"src":{"cc":2},"srcmod":"MOMENT","tgt":"TR1 REC/PLAY"},
        ...
      ] }
"""
import re, sys, json, copy

# ---- verified enum tables (index == integer stored in the XML) -----------------
SOURCE_NAMES = ["EXP PEDAL","CTL1 PEDAL","CTL2 PEDAL","INPUT FX KNOB","TRACK FX KNOB",
    "TR1 REC/DUB","TR2 REC/DUB","TR3 REC/DUB","TR4 REC/DUB","TR5 REC/DUB",
    "TR1 PLAY/STOP","TR2 PLAY/STOP","TR3 PLAY/STOP","TR4 PLAY/STOP","TR5 PLAY/STOP",
    "SYNC START/STOP"] + [f"#CC {n}" for n in range(1,32)] + [f"#CC {n}" for n in range(64,96)]

TARGET_NAMES = ["TR1 REC/PLAY","TR2 REC/PLAY","TR3 REC/PLAY","TR4 REC/PLAY","TR5 REC/PLAY",
    "TR1 PLAY/STOP","TR2 PLAY/STOP","TR3 PLAY/STOP","TR4 PLAY/STOP","TR5 PLAY/STOP",
    "TR1 CLEAR","TR2 CLEAR","TR3 CLEAR","TR4 CLEAR","TR5 CLEAR",
    "TR1 UNDO/REDO","TR2 UNDO/REDO","TR3 UNDO/REDO","TR4 UNDO/REDO","TR5 UNDO/REDO",
    "TR1 PLAY LEVEL","TR2 PLAY LEVEL","TR3 PLAY LEVEL","TR4 PLAY LEVEL","TR5 PLAY LEVEL",
    "TR1 PAN","TR2 PAN","TR3 PAN","TR4 PAN","TR5 PAN",
    "TGT TR REC/PLAY","TGT TR STOP","TGT TR CLEAR","TGT TR UNDO/REDO","TGT TR PLAY LEV",
    "ALL START/STOP","ALL CLEAR","UNDO/REDO","RHYTHM LEVEL","RHYYHM PATTERN","MEMORY LEVEL",
    "TEMPO (TAP)","MASTER COMP","MASTER REVERB","OVERDUB MODE","INPUT FX ON/OFF","TRACK FX ON/OFF",
    "INPUT FX A CONTROL","INPUT FX B CONTROL","INPUT FX C CONTROL",
    "TRACK FX A CONTROL","TRACK FX B CONTROL","TRACK FX C CONTROL",
    "INPUT FX A TYP INC","INPUT FX A TYP DEC","INPUT FX B TYP INC","INPUT FX B TYP DEC",
    "INPUT FX C TYP INC","INPUT FX C TYP DEC","TRACK FX A TYP INC","TRACK FX A TYP DEC",
    "TRACK FX B TYP INC","TRACK FX B TYP DEC","TRACK FX C TYP INC","TRACK FX C TYP DEC",
    "INPUT FX CONTROL","TRACK FX CONTROL","INPUT FX TYP INC","INPUT FX TYP DEC",
    "TRACK FX TYP INC","TRACK FX TYP DEC","INPUT FX INC","INPUT FX DEC","TRACK FX INC","TRACK FX DEC",
    "TARGET TRACK INC","TARGET TRACK DEC","MEMORY INC","MEMORY DEC","INPUT LEVEL"
    ] + [f"#CC {n}" for n in range(1,32)] + [f"#CC {n}" for n in range(64,96)]

# tolerate the source's "RHYYHM" typo when a caller says "RHYTHM PATTERN"
_TGT_ALIAS = {"RHYTHM PATTERN": "RHYYHM PATTERN"}

def src_index(spec):
    """spec: {"cc": n} | int (already an index) | a source-name string."""
    if isinstance(spec, dict) and "cc" in spec:
        cc = int(spec["cc"])
        if not (1 <= cc <= 31 or 64 <= cc <= 95):
            raise ValueError(f"CC {cc} invalid as RC-505 source (only 1-31, 64-95)")
        return SOURCE_NAMES.index(f"#CC {cc}")
    if isinstance(spec, int):
        return spec
    return SOURCE_NAMES.index(spec)

def tgt_index(spec):
    """spec: {"cc": n} | int | a target-name string."""
    if isinstance(spec, dict) and "cc" in spec:
        return TARGET_NAMES.index(f"#CC {int(spec['cc'])}")
    if isinstance(spec, int):
        return spec
    return TARGET_NAMES.index(_TGT_ALIAS.get(spec, spec))

def srcmod_index(spec):
    if isinstance(spec, int): return spec
    return {"MOMENT": 0, "TOGGLE": 1}[str(spec).upper()]

# ---- byte-clean assign editing -------------------------------------------------
def _mem_spans(data):
    """Return [(mem_id, start, end)] byte spans, end = next mem start or </database>."""
    starts = [(int(m.group(1)), m.start()) for m in re.finditer(rb'<mem id="(\d+)">', data)]
    spans = []
    for k, (mid, s) in enumerate(starts):
        e = starts[k+1][1] if k+1 < len(starts) else data.find(b'</database>')
        if e < 0: e = len(data)
        spans.append((mid, s, e))
    return spans

def _assign_re(slot):
    s = str(slot).encode()
    return re.compile(
        rb'(<ASSIGN' + s + rb'>\n\t<Sw>)(-?\d+)(</Sw>\n\t<Src>)(-?\d+)'
        rb'(</Src>\n\t<SrcMod>)(-?\d+)(</SrcMod>\n\t<Tgt>)(-?\d+)'
        rb'(</Tgt>\n\t<TgtMin>)(-?\d+)(</TgtMin>\n\t<TgtMax>)(-?\d+)'
        rb'(</TgtMax>\n</ASSIGN' + s + rb'>)')

def set_assign(data, slot, *, sw=1, src=0, srcmod=0, tgt=0, tmin=0, tmax=127, mem_ids=None):
    """Set ASSIGN<slot> in the given mems (None=all). Returns (data, n_changed)."""
    si, mi, ti = src_index(src), srcmod_index(srcmod), tgt_index(tgt)
    repl_vals = (int(sw), si, mi, ti, int(tmin), int(tmax))
    rx = _assign_re(slot)
    def sub(m):
        g = list(m.groups())
        for slot_idx, val in zip((1,3,5,7,9,11), repl_vals):
            g[slot_idx] = str(val).encode()
        return b''.join(g)
    n = 0
    out = bytearray()
    last = 0
    for (mid, s, e) in _mem_spans(data):
        if mem_ids is not None and mid not in mem_ids:
            continue
        seg = data[s:e]
        newseg, c = rx.subn(sub, seg, count=1)
        if c:
            out += data[last:s] + newseg
            last = e
            n += c
    out += data[last:]
    return bytes(out), n

def apply_template(data, tmpl):
    mem_ids = None if tmpl.get("mem_ids","all") == "all" else list(tmpl["mem_ids"])
    summary = []
    if tmpl.get("clear_others"):
        used = {a["slot"] for a in tmpl["assigns"]}
        for slot in range(1,17):
            if slot not in used:
                data, n = set_assign(data, slot, sw=0, src=0, srcmod=0, tgt=79,
                                     tmin=0, tmax=100, mem_ids=mem_ids)
                summary.append((slot, "OFF", n))
    for a in tmpl["assigns"]:
        data, n = set_assign(data, a["slot"], sw=a.get("sw",1), src=a["src"],
                             srcmod=a.get("srcmod","MOMENT"), tgt=a["tgt"],
                             tmin=a.get("min",0), tmax=a.get("max",127), mem_ids=mem_ids)
        summary.append((a["slot"],
                        f"CC{a['src']['cc']}->{a['tgt']}" if isinstance(a["src"],dict) else f"{a['src']}->{a['tgt']}",
                        n))
    return data, summary

def main(argv):
    if "--list-targets" in argv:
        for i,n in enumerate(TARGET_NAMES): print(f"{i:3} {n}")
        return
    if "--list-sources" in argv:
        for i,n in enumerate(SOURCE_NAMES): print(f"{i:3} {n}")
        return
    args = [a for a in argv if not a.startswith("--")]
    if len(args) < 2:
        print(__doc__); return
    src_path, tmpl_path = args[0], args[1]
    dry = "--dry" in argv
    data = open(src_path,"rb").read()
    tmpl = json.load(open(tmpl_path))
    out, summary = apply_template(data, tmpl)
    print(f"input {src_path}: {len(data)} bytes, {len(_mem_spans(data))} mems")
    for slot, desc, n in summary:
        print(f"  ASSIGN{slot:<2} {desc:<32} -> {n} mem(s)")
    print(f"output size {len(out)} (delta {len(out)-len(data)})")
    if dry:
        print("[--dry] not written"); return
    open(src_path+".new","wb").write(out)
    print(f"wrote {src_path}.new  (copy onto ROLAND/DATA/MEMORY.RC0 in storage mode)")

if __name__ == "__main__":
    main(sys.argv[1:])
