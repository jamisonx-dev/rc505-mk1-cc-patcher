"""Package the three Windows programs with PyInstaller.   py make_windows_tools.py     (needs: pip install pyinstaller)

Writes  ..\\dist\\RC-505 CC Patcher.exe,  RC-505 CC Config.exe  and  RC-505 Drum Kits.exe  (one file each, no Python needed to run them)
plus README.txt. Roland's firmware is NOT put in the programs; the user gives their own copy.
"""
import os
import shutil
import subprocess
import sys
import tempfile

import pe_cfg

HERE = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(os.path.dirname(HERE), 'dist')
DATA = ['cc_config.html', 'rc505_params.json', 'cc_map_selftest.json', 'cc_map_default.json']
README = """RC-505 CC TOOLS  (for the Boss RC-505 mk1, System Program 2.01)

Unofficial, not made or endorsed by Boss / Roland. Use at your own risk. Full guide, source code and what has and has not
been tested: https://github.com/jamisonx-dev/rc505-mk1-cc-patcher

YOU NEED Roland's own update file, rc505_sys_v201.zip, from the Boss support site (RC-505, Updates & Drivers).
These programs do not contain Roland's firmware; they patch your copy.

RC-505 CC Config.exe
  Choose what every CC does, see and try every parameter with sliders, build + check the firmware, put it on the unit's
  update drive, and go back to Roland's original. It opens in its own window and ends when you close it.

RC-505 CC Patcher.exe
  The quick way: drop rc505_sys_v201.zip onto it. It writes a folder "RC-505 CC firmware" next to the file you dropped, with
  the two update files, the CC list and install steps. Uses the starter map, or cc_map.json next to the program (saved by
  RC-505 CC Config), or a .json map dropped with it.

RC-505 Drum Kits.exe
  Put your own sounds on the unit's rhythm section: drop sounds on a kit, press Copy, done. The unit needs firmware built
  with "Drum kits" ticked in RC-505 CC Config; after that, changing kits never needs flashing. Keep the programs in the
  same folder: this one reads which CC you chose from the map saved there.

Never power the unit off while it says "Writing...". Back up the unit first.

LICENSE: GNU GPL version 2 (LICENSE.txt). The programs include Keystone and Unicorn (GPL v2) and Capstone (BSD), unmodified,
from the Python packages named in requirements.txt in the source repository. RC-505 Drum Kits includes NumPy (BSD),
python-soundfile (BSD) and libsndfile (LGPL 2.1 or later, https://github.com/libsndfile/libsndfile), unmodified.
"""


def main():
    work = tempfile.mkdtemp(prefix='rc505_pyi_')
    common = [sys.executable, '-m', 'PyInstaller', '--onefile', '--noconfirm', '--clean', '--log-level', 'WARN',
              '--paths', HERE, '--workpath', os.path.join(work, 'work'), '--specpath', work, '--distpath', os.path.join(work, 'dist')]
    add = lambda files: [x for f in files for x in ('--add-data', os.path.join(HERE, f) + os.pathsep + '.')]
    cc = [x for mod in ('unicorn', 'keystone', 'capstone') for x in ('--collect-all', mod)] + add(DATA)
    kit = ['--collect-all', 'soundfile'] + add(['kit_tool.html'])      # no emulator or assembler: it never builds firmware
    for mod in ('unicorn', 'keystone', 'capstone', 'scipy', 'matplotlib', 'PIL', 'tkinter'):
        kit += ['--exclude-module', mod]
    for name, script, flag, extra in (('RC-505 CC Patcher', 'rc505_cc_patcher.py', '--console', cc),
                                      ('RC-505 CC Config', 'rc505_cc_config.py', '--noconsole', cc),
                                      ('RC-505 Drum Kits', 'rc505_drum_kits.py', '--noconsole', kit)):
        print('packaging', name, '...')
        subprocess.run(common + extra + [flag, '--name', name, os.path.join(HERE, script)], check=True)
    os.makedirs(DIST, exist_ok=True)
    for name in ('RC-505 CC Patcher.exe', 'RC-505 CC Config.exe', 'RC-505 Drum Kits.exe'):
        shutil.copy(os.path.join(work, 'dist', name), os.path.join(DIST, name))
        pe_cfg.clear_cfg(os.path.join(DIST, name))          # or the emulator checks die inside the .exe: see pe_cfg.py
        assert not pe_cfg.has_cfg(os.path.join(DIST, name))
        print('  %s  %.1f MB' % (name, os.path.getsize(os.path.join(DIST, name)) / 1e6))
    open(os.path.join(DIST, 'README.txt'), 'w', encoding='utf-8', newline='\r\n').write(README)
    shutil.copy(os.path.join(os.path.dirname(HERE), 'LICENSE'), os.path.join(DIST, 'LICENSE.txt'))
    shutil.rmtree(work, ignore_errors=True)
    print('wrote', DIST)


if __name__ == '__main__':
    main()
