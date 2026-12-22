"""Rebuild rc505_params.json (the parameter list) from YOUR copy of Roland's firmware, to check it or to study the firmware.

    py unpack_stock.py [rc505_sys_v201.zip or RC505PRG.BIN]

Unpacks the main program to rc505_v201_app_60000000.bin (Roland's code: git ignores it, do not share it), then runs
param_ids.py, value_names.py and rc505_paramdb.py, and says whether the result equals the shipped rc505_params.json.
"""
import json
import os
import subprocess
import sys

import rc505_env as env
import rc505_paramdb as pdb
import rc505_repack as rp

HERE = os.path.dirname(os.path.abspath(__file__))
stock = env.read_stock_file(sys.argv[1]) if len(sys.argv) > 1 else env.load_stock()
_, _, _, usz, comp = rp.read_block(stock, rp.APPLI)
open(pdb.IMAGE, 'wb').write(rp.model_decode(comp, usz)[0])
subprocess.run([sys.executable, os.path.join(HERE, 'param_ids.py'), pdb.IMAGE, pdb.TSV], check=True)
subprocess.run([sys.executable, os.path.join(HERE, 'value_names.py')], check=True)
shipped = json.load(open(os.path.join(HERE, 'rc505_params.json'), encoding='utf-8'))
fresh = json.loads(json.dumps(pdb.derive()))
print('%d parameters; identical to the shipped rc505_params.json: %s' % (len(fresh), fresh == shipped))
sys.exit(0 if fresh == shipped else 1)
