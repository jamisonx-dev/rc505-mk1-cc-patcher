"""RC-505 CC Patcher: drag-and-drop firmware patcher.   "RC-505 CC Patcher.exe"  (packaged)  or  py rc505_cc_patcher.py [files]

Drop Roland's rc505_sys_v201.zip (or the RC505PRG.BIN from it) onto the program. Optionally drop a CC map (.json, as
saved by RC-505 CC Config) with it. Double-clicking with nothing dropped asks for the file.

What it does: checks the file is the untouched System Program 2.01, adds the CC layer with the map (the dropped one, else
cc_map.json next to the program, else the built-in starter map), runs every offline check (rc505_cc_verify), and writes

    RC-505 CC firmware\\RC505PRG.BIN + ROMINFO.TXT + CC map.txt + HOW TO INSTALL.txt

next to the file that was dropped. It also keeps a copy of the stock file beside itself for RC-505 CC Config and for the
way back. It never touches the unit.
"""
import ctypes
import json
import os
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rc505_cc_build as build
import rc505_cc_verify as verify
import rc505_env as env
import rc505_paramdb as pdb

OUT_NAME = 'RC-505 CC firmware'
HOWTO = """HOW TO PUT THIS ON THE RC-505 (mk1)

This folder holds an update for the RC-505, made from Roland's System Program 2.01 with the CC layer added
(plus varispeed and the open DSP port unless the map turns them off). "CC map.txt" lists what is in it and what each CC does. It is unofficial firmware: use it at your own risk.

 1. Power the RC-505 off. Hold TAP TEMPO + the RHYTHM START/STOP button (not ALL START/STOP) and power on.
    The screen says "RC-505 Updater".
 2. Connect its USB cable to the computer. The screen says "Connected." and a drive named RC505_UPD appears.
 3. Copy RC505PRG.BIN and ROMINFO.TXT (the two files, not the folder) onto that drive.
 4. Eject the drive in Windows, then unplug the USB cable. The screen says "[WRITE] to start".
 5. Press WRITE. Wait for "Completed." Do not power off before that. Use the unit's own power adapter.
 6. Power off and on.

THE WAY BACK: the same steps with the RC505PRG.BIN and ROMINFO.TXT from Roland's own rc505_sys_v201.zip.
The update mode is separate from the main firmware, so it stays reachable even if the main firmware misbehaves.

If this firmware has drum kits in it (see "CC map.txt"): make the kits with RC-505 Drum Kits and copy them to the unit's card.

RC-505 CC Config (the program next to the patcher) can do steps 3-4 for you and has sliders to try every parameter.
"""


def cheat_sheet(man, db):
    a = man['address']
    lines = ['RC-505 CC LAYER: WHAT EACH CC DOES', '',
             'Works in every memory. Any MIDI channel while the unit\'s Omni is on (factory setting), else its receive channel.',
             'CC 1-31 and 64-95 still belong to the unit\'s own ASSIGN system.', '',
             'ALSO IN THIS FIRMWARE',
             'Varispeed (loops change pitch with the tempo, like tape): %s' % ('YES, on at every power-on' if man.get('varispeed') else 'no'),
             'AUTO tracks double (each new MEASURE AUTO loop = 2 x the longest AUTO loop already there): %s' % (
                 'YES' if man.get('auto_double') else 'no, Roland\'s way (every AUTO track = the first loop\'s length)'),
             ] + (['Varispeed on / off: CC %d, value 64-127 = on, 0-63 = off (Roland\'s stretch), from the next loop pass' % man['varispeed_cc']]
                  if man.get('varispeed') and man.get('varispeed_cc') is not None else []) + ['Drum kits from ROLAND/KITS.BIN on the card: %s' % (
                 'YES, CC %d picks the kit (0 = Roland\'s sounds)' % man['drum_kits']['cc'] if man.get('drum_kits') else 'no')] + [
             'DSP port open at power-on (hidden SysEx port; raspberry-pi/vs_mail.py uses it): %s' % ('YES' if man.get('dsp_port_open') else 'no'), '',
             'FIXED MAP', '%-7s %-44s %-7s %s' % ('CC', 'parameter', 'mode', 'stored range covered')]
    for cc, e in sorted(man['cc'].items(), key=lambda kv: int(kv[0])):
        if e['mode'] == 'looper':
            name = lambda x: ('AUTO' if x == -7 else 'FREE' if x == -6 else 'beat loop %d' % (x + 6) if x <= 0 else '%d meas' % x) \
                if e['key'] != 'LOOPER/loop_length' else ('AUTO (off)' if x == 0 else '%d meas' % x)
            lines.append('%-7s %-44s %-7s %s to %s, within what the looper allows (steps like the menu knob)' % (
                'CC ' + cc, e['label'], 'looper', name(e['from']), name(e['to'])))
            continue
        v = db[e['id']].get('values')
        lo, hi = e['from'] - db[e['id']]['min'], e['to'] - db[e['id']]['min']
        shows = '   (shows %s to %s)' % (v[lo], v[hi]) if v and (v[lo], v[hi]) != (str(e['from']), str(e['to'])) else ''
        lines.append('%-7s %-44s %-7s %d to %d%s' % ('CC ' + cc, e['label'], e['mode'], e['from'], e['to'], shows))
    if not man['cc']:
        lines.append('(nothing mapped)')
    lines += ['', 'ANY PARAMETER BY NUMBER',
              'CC %d = parameter number / 128 (whole part)      CC %d = parameter number, remainder of 128' % (a['select_hi'], a['select_lo']),
              'then  CC %d = 0-127 spread over the parameter\'s whole range' % a['set_scaled'],
              'or    CC %d = exact value / 128, then CC %d = exact value, remainder of 128' % (a['value_hi'], a['set_exact']),
              'Leave about 20 ms between two sets: the unit keeps only the latest value of each CC.', '',
              'PARAMETER NUMBERS (stored range; "blocked" ones are refused by the unit)',
              '%-5s %-46s %-12s %s' % ('no.', 'parameter', 'range', 'notes')]
    for p in db:
        v = p.get('values')
        shows = '' if not v else ('shows ' + ' / '.join(v)) if len(v) <= 4 else 'shows %s ... %s' % (v[0], v[-1])
        if shows == 'shows %d ... %d' % (p['min'], p['max']):
            shows = ''
        note = ('BLOCKED: ' + p['blocked']) if p['blocked'] else '; '.join(x for x in (shows, p['hint']) if x)
        lines.append('%-5d %-46s %-12s %s' % (p['id'], p['label'], '%d-%d' % (p['min'], p['max']), note))
    return '\r\n'.join(lines) + '\r\n'


def ask_file():
    try:
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        path = filedialog.askopenfilename(title='Choose Roland\'s rc505_sys_v201.zip or RC505PRG.BIN',
                                          filetypes=[('RC-505 firmware', '*.zip *.bin *.BIN'), ('All files', '*.*')])
        root.destroy()
        return path
    except Exception:
        return ''


def box(text, title='RC-505 CC Patcher', icon=0x40):
    if os.name == 'nt':
        ctypes.windll.user32.MessageBoxW(None, text, title, icon)


def patch(args, say=print):
    """-> output folder. Raises StockError / MapError with plain messages."""
    args = [a for a in args if not a.startswith('--')]
    maps = [a for a in args if a.lower().endswith('.json')]
    fws = [a for a in args if not a.lower().endswith('.json')]
    stock = None
    src = ''
    if fws:
        src = fws[0]
        stock = env.read_stock_file(src)
    elif env.have_stock():
        stock = env.load_stock()
        say('Using the stock firmware kept beside this program.')
    else:
        src = ask_file()
        if not src:
            raise env.StockError('No file chosen. Drop Roland\'s rc505_sys_v201.zip (or the RC505PRG.BIN from it) onto this program.')
        stock = env.read_stock_file(src)
    say('Stock firmware: Roland RC-505 System Program 2.01, untouched (md5 %s)' % env.STOCK_MD5)
    try:
        env.save_stock(stock)
    except OSError:
        pass                                             # a read-only program folder is fine; the patch does not need the copy
    own = os.path.join(env.DATA, 'cc_map.json')
    map_path = maps[0] if maps else own if os.path.exists(own) else os.path.join(env.RES, 'cc_map_default.json')
    say('CC map: %s' % map_path)
    try:
        cfg = json.load(open(map_path, encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise build.MapError('cannot read the map file %s (%s)' % (map_path, e))
    tmp = tempfile.mkdtemp(prefix='rc505cc_')
    say('Adding the CC layer (%d CCs in the fixed map)%s%s ...' % (len(cfg.get('cc') or {}),
        ' + varispeed' if cfg.get('varispeed', build.FEATURE_DEFAULTS['varispeed']) else '',
        (' + DSP port open' if cfg.get('dsp_port_open', build.FEATURE_DEFAULTS['dsp_port_open']) else '')
        + (' + drum kits' if build.drum_kits_cc(cfg) is not None else '')))
    man = build.build(cfg, tmp, stock)
    say('Checking the result (about two minutes, about seven with varispeed): the real boot code and the patch are run in an emulator ...')
    if not verify.run_all(tmp, say, stock):
        raise build.MapError('a check failed, so no firmware was written. Please report the lines above.')
    out = os.path.join(os.path.dirname(os.path.abspath(src)) if src else env.DATA, OUT_NAME)
    os.makedirs(out, exist_ok=True)
    for f in ('RC505PRG.BIN', 'ROMINFO.TXT'):
        shutil.copy(os.path.join(tmp, f), os.path.join(out, f))
    open(os.path.join(out, 'CC map.txt'), 'w', encoding='utf-8', newline='').write(cheat_sheet(man, pdb.load()))
    open(os.path.join(out, 'HOW TO INSTALL.txt'), 'w', encoding='utf-8', newline='').write(HOWTO.replace('\n', '\r\n'))
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)      # progress shows at once, also when the output is redirected
    except (AttributeError, ValueError):
        pass
    print('RC-505 CC Patcher\n')
    try:
        out = patch(sys.argv[1:])
    except (env.StockError, build.MapError) as e:
        print('\nNOT PATCHED: %s' % e)
        box('Not patched.\n\n%s' % e, icon=0x30)
        return 1
    except Exception:
        traceback.print_exc()
        box('Something unexpected went wrong; the details are in the black window.', icon=0x10)
        input('\nPress Enter to close.')
        return 2
    print('\nDONE. The update files are in:\n  %s' % out)
    if os.name == 'nt' and '--no-open' not in sys.argv:
        os.startfile(out)
        box('Patched and checked.\n\nThe update files are in:\n%s\n\nHOW TO INSTALL.txt in that folder has the steps.' % out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
