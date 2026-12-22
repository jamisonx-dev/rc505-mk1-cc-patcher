#!/usr/bin/env python3
"""
rc505_apply.py -- apply a declarative config (assigns + deep params) to a pair of
RC-505 data files. Pure file transform: reads MEMORY.RC0 / SYSTEM.RC0, writes
<file>.new. Driven by a config file. Used by rc505_write.sh (the storage-mode
wrapper); can also be run by hand for testing.

    python3 rc505_apply.py <config.json> <MEMORY.RC0> [SYSTEM.RC0]

Config schema (see example_config.json):
{
  "assigns": { "mem_ids":"all", "clear_others":true, "assigns":[ {slot,src,tgt,...} ] },
  "memory_params": [ { "block":"MASTER", "mem":"all", "set": {"Cs":0,"Rv":0} } ],
  "system_params": [ { "block":"INPUT_OUTPUT", "set": {"InNsThrs":40} } ]
}
Values are STORED integers (use FORMAT.md / the helpers in rc505_params.py to convert
human units: comp/EQ dB -> stored+20, gate/reverb/levels 1:1, tempo bpm*10, pan+50).
"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rc505_assign as A
import rc505_params as P

def apply(cfg, mem_path, sys_path=None):
    report = []
    # ---- MEMORY.RC0 ----
    mdata = open(mem_path, "rb").read(); m0 = mdata
    if cfg.get("assigns"):
        mdata, summary = A.apply_template(mdata, cfg["assigns"])
        report.append(("assigns applied", sum(n for _, _, n in summary)))
    for spec in cfg.get("memory_params", []):
        block = spec["block"]
        mem = spec.get("mem", "all")
        mem_ids = None if mem == "all" else ([int(x) for x in mem] if isinstance(mem, list) else [int(mem)])
        for tag, val in spec["set"].items():
            mdata, n = P.set_param_memory(mdata, block, tag, int(val), mem_ids)
            report.append((f"MEM {block}/{tag}={val} (mem {mem})", n))
    if mdata != m0:
        open(mem_path + ".new", "wb").write(mdata)
        report.append((f"-> {os.path.basename(mem_path)}.new", len(mdata)))
    # ---- SYSTEM.RC0 ----
    if sys_path and cfg.get("system_params"):
        sdata = open(sys_path, "rb").read(); s0 = sdata
        for spec in cfg["system_params"]:
            block = spec["block"]
            for tag, val in spec["set"].items():
                sdata, n = P.set_param_system(sdata, block, tag, int(val))
                report.append((f"SYS {block}/{tag}={val}", n))
        if sdata != s0:
            open(sys_path + ".new", "wb").write(sdata)
            report.append((f"-> {os.path.basename(sys_path)}.new", len(sdata)))
    return report

def main(argv):
    if len(argv) < 2:
        print(__doc__); return 1
    cfg = json.load(open(argv[0]))
    mem = argv[1]
    sysf = argv[2] if len(argv) > 2 else None
    report = apply(cfg, mem, sysf)
    for desc, n in report:
        print(f"  {desc:<42} {n}")
    if not report:
        print("  (nothing changed -- empty config?)")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
