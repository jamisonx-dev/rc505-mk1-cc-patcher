"""Every offline check on a firmware folder built by rc505_cc_build.py, in one go. Prints one PASS / FAIL line per check.

    py rc505_cc_verify.py <out_dir>          exit code 0 = all passed          Import: run_all(out_dir, say) -> True / False

  1. the Updater's own tests on the file (check_update_file: info file, block names, byte sums, bootloader + Updater
     bytes identical to stock)
  2. the REAL bootloader decompressor, run in an emulator on the file, gives back exactly the patched image
  3. the patched image differs from stock ONLY in the 4 hook bytes and inside the dead code region
  4. the behaviour test (test_cc_layer) on this build
  5. the same behaviour test on the feature self-test map (cc_map_selftest.json), so every feature is exercised even when
     this map does not use it
  6. when the build has varispeed: test_varispeed against the same build without it
  7. when the build has drum kits: test_drum_kits (the card file loader, the kit CC, kit per memory, pitch)
All in this process (the packaged Windows tools have no Python to start). These checks show the file is well formed and
the new code does what was meant, in an emulator; the unit itself is the last word.
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_update_file
import emu_bootdecode
import rc505_cc_build as b
import rc505_env as env
import rc505_kits as kits
import rc505_paramdb as pdb
import rc505_repack as rp
import rc505_varispeed as vs
import test_auto_double
import test_cc_layer
import test_drum_kits
import test_varispeed


def run_all(outdir, say=print, stock=None):
    ok = True
    stock = stock if stock is not None else env.load_stock()
    db = pdb.load()

    def check(label, cond, detail=''):
        nonlocal ok
        ok = ok and bool(cond)
        say(('PASS  ' if cond else 'FAIL  ') + label + (('   ' + detail) if detail else ''))

    def behaviour(label, plain, man):
        try:
            n, bad = test_cc_layer.run_tests(plain, man, db)
        except Exception as e:
            return check(label, False, repr(e))
        check(label, not bad, '%d checks' % n if not bad else '%d of %d failed, first: %s' % (len(bad), n, bad[0][:300]))

    fw = open(os.path.join(outdir, 'RC505PRG.BIN'), 'rb').read()
    info = open(os.path.join(outdir, 'ROMINFO.TXT'), 'rb').read()
    plain = open(os.path.join(outdir, 'patched_plain_60000000.bin'), 'rb').read()
    man = json.load(open(os.path.join(outdir, 'manifest.json')))
    h, csz, chk, usz, comp = rp.read_block(stock, rp.APPLI)
    stock_plain = rp.model_decode(comp, usz)[0]

    lines = []
    good = check_update_file.run(fw, stock, info, lines.append)
    check('update file passes the Updater\'s tests', good, '' if good else '; '.join(l for l in lines if l.startswith('FAIL')))
    check('info file is the standard one', info == env.ROMINFO)
    try:
        out, consumed, csz2 = emu_bootdecode.run(fw)
        check('real bootloader decompressor reproduces the patched image', out == plain and consumed in (csz2, csz2 + 4),
              'read %d of %d compressed bytes' % (consumed, csz2))
    except Exception as e:
        check('real bootloader decompressor reproduces the patched image', False, repr(e))
    diff = [i for i in range(len(stock_plain)) if plain[i] != stock_plain[i]] if len(plain) == len(stock_plain) else None
    lo, hi = b.HOOK - b.BASE, b.CAVE - b.BASE
    port = b.DSP_PORT_SITE - b.BASE   # the optional 1-byte "DSP port always open" patch (rc505_cc_build.py)
    allowed = [(lo, lo + 4), (hi, b.CAVE_END - b.BASE), (port, port + 1)]
    if man.get('varispeed'):          # varispeed: 8 hook bytes, 8 MPU-setup bytes, its two caves (rc505_varispeed.py)
        allowed += [(vs.HOOK_IMG - vs.BASE, vs.HOOK_IMG - vs.BASE + 8), (vs.MPU_SITE - vs.BASE, vs.MPU_SITE - vs.BASE + 8),
                    (vs.CAVE - vs.BASE, vs.CAVE_END - vs.BASE), (vs.CAVE_B - vs.BASE, vs.CAVE_B_END - vs.BASE)]
    if man.get('auto_double'):        # auto_double: its 16-byte fast-RAM site (its code sits in the CC region)
        s = b.AD_IMG - b.BASE + (b.AD_SITE - b.AD_RUN)
        allowed += [(s, s + 16)]
    if man.get('drum_kits'):
        allowed += [(a - b.BASE, z - b.BASE) for a, z in kits.patch_ranges()]
    check('image changed only where the patches go',
          diff is not None and all(any(a <= i < z for a, z in allowed) for i in diff), '%d bytes differ' % len(diff or []))
    behaviour('behaviour test, this map', plain, man)
    try:                              # the AUTO measure copy, real fast-RAM code: doubling when built in, Roland's value when not
        n, bad = test_auto_double.run_tests(plain, on=bool(man.get('auto_double')), stock=stock_plain)
        check('AUTO measure test (%s)' % ('doubling' if man.get('auto_double') else 'stock'), not bad,
              '%d checks' % n if not bad else '%d of %d failed, first: %s' % (len(bad), n, bad[0][:300]))
    except Exception as e:
        check('AUTO measure test', False, repr(e))
    if man.get('varispeed'):
        try:
            cfg = json.load(open(os.path.join(outdir, 'cc_map.json'), encoding='utf-8'))
            base = b.build_plain(dict(cfg, varispeed=False, drum_kits=False), db, stock)[0]
            n, fail, segs = test_varispeed.run_all(base, plain)
            check('varispeed test (stock behaviour when off, the model, pitch, MPU)', not fail,
                  '%d checks, %d stretched segments' % (n, segs) if not fail else '%d failed, first: %s' % (len(fail), fail[0][:300]))
        except Exception as e:
            check('varispeed test (stock behaviour when off, the model, pitch, MPU)', False, repr(e))
    if man.get('drum_kits'):
        try:
            n, bad = test_drum_kits.run_tests(plain, fw, man['drum_kits']['cc'])
            check('drum kit test (card file, kit CC, kit per memory, damaged files, pitch)', not bad,
                  '%d checks' % n if not bad else '%d of %d failed, first: %s' % (len(bad), n, bad[0][:300]))
        except Exception as e:
            check('drum kit test (card file, kit CC, kit per memory, damaged files, pitch)', False, repr(e))
    try:
        p2, man2, _ = b.build_plain(json.load(open(os.path.join(env.RES, 'cc_map_selftest.json'))), db, stock)
        behaviour('behaviour test, feature self-test map', p2, man2)
    except Exception as e:
        check('behaviour test, feature self-test map', False, repr(e))
    say('md5  RC505PRG.BIN %s' % hashlib.md5(fw).hexdigest())
    say('ALL CHECKS PASSED' if ok else 'SOMETHING FAILED - do not flash this build')
    return ok


if __name__ == '__main__':
    sys.exit(0 if run_all(sys.argv[1]) else 1)
