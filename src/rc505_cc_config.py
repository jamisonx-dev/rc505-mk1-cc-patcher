"""RC-505 CC layer: configuration utility.   Start:  "RC-505 CC Config.exe"  (packaged)  or  py rc505_cc_config.py

A small local server (http://127.0.0.1:5505, this PC only) plus its page (cc_config.html), opened in its own window.
The page edits the CC map, builds + checks the firmware (rc505_cc_build / rc505_cc_verify, in this process), puts the
files on the unit's update drive, and sends test CCs to the unit, through whichever link is chosen on the Setup tab
(rc505_link: the unit on this PC, or on a Raspberry Pi over ssh). It never starts a firmware write: that is the WRITE
button on the unit. The program ends by itself a little after its window is closed.
"""
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rc505_cc_build as build
import rc505_cc_verify as verify
import rc505_env as env
import rc505_link as link_mod
import rc505_paramdb as pdb

PORT = 5505
URL = 'http://127.0.0.1:%d' % PORT
MAP_PATH = os.path.join(env.DATA, 'cc_map.json')
SETTINGS_PATH = os.path.join(env.DATA, 'settings.json')
OUT_DIR = os.path.join(env.DATA, 'cc_layer_build')
STATUS_PATH = os.path.join(OUT_DIR, 'status.json')
SET_GAP = 0.03                                      # s between two parameter sets (the unit keeps only the last value per CC)
SELECT_LEAD = 0.015                                 # s between the "remembered" CCs and the CC that acts on them
IDLE_EXIT = 40                                      # s without a ping from the page before the program ends
DB = pdb.load()
last_ping = [time.time()]


def load_json(path, default):
    try:
        return json.load(open(path, encoding='utf-8'))
    except (OSError, ValueError):
        return default


def load_map():
    if not os.path.exists(MAP_PATH):
        shutil.copy(os.path.join(env.RES, 'cc_map_default.json'), MAP_PATH)
    return load_json(MAP_PATH, {'cc': {}})


def load_settings():
    s = {'link': 'pc', 'pi_host': 'pi@raspberrypi.local', 'midi_out': ''}
    s.update(load_json(SETTINGS_PATH, {}))
    return s


the_link = [link_mod.make(load_settings())]


def map_md5(cfg):
    """Fingerprint of what a map MEANS (so "33": "TRACK1/PlyLvl" and "33": {"param": "TRACK1/PlyLvl"} are the same map)."""
    try:
        adr, entries = build.check_map(cfg, DB)
    except (build.MapError, KeyError, ValueError, TypeError):
        return 'invalid'
    feats = [bool(cfg.get(k, d)) for k, d in sorted(build.FEATURE_DEFAULTS.items())]
    canon = [sorted(adr.items()), bool(cfg.get('redraw', True)), feats, build.varispeed_cc(cfg), build.drum_kits_cc(cfg),
             sorted((cc, p['key'] if p['id'] is None else p['id'], mode, lo, hi) for cc, (p, mode, lo, hi) in entries.items())]
    return hashlib.md5(json.dumps(canon).encode()).hexdigest()


def load_status():
    return load_json(STATUS_PATH, {})


def save_status(**kw):
    st = load_status()
    st.update(kw)
    os.makedirs(OUT_DIR, exist_ok=True)
    json.dump(st, open(STATUS_PATH, 'w'), indent=1)


# ---- background job (build / copy): one at a time, the page polls its log -----------------------------------------------------------
job = {'name': '', 'running': False, 'ok': None, 'log': []}
job_lock = threading.Lock()


def start_job(name, fn):
    with job_lock:
        if job['running']:
            return False
        job.update(name=name, running=True, ok=None, log=[])

    def say(line):
        job['log'].append(str(line))

    def run():
        try:
            ok = fn(say)
        except Exception as e:                       # shown to the user, not swallowed
            say('ERROR: %s' % (e if isinstance(e, (env.StockError, build.MapError, link_mod.LinkError)) else repr(e)))
            ok = False
        job.update(running=False, ok=bool(ok))

    threading.Thread(target=run, daemon=True).start()
    return True


def job_build(say):
    cfg = load_map()
    stock = env.load_stock()
    say('building from the saved map (%d CCs mapped)%s%s ...' % (len(cfg.get('cc') or {}),
        ' + varispeed' if cfg.get('varispeed', build.FEATURE_DEFAULTS['varispeed']) else '',
        ' + DSP port open' if cfg.get('dsp_port_open', build.FEATURE_DEFAULTS['dsp_port_open']) else '')
        + (' + AUTO doubling' if cfg.get('auto_double', build.FEATURE_DEFAULTS['auto_double']) else '')
        + (' + drum kits' if build.drum_kits_cc(cfg) is not None else ''))
    save_status(built_map='', verified=False, staged_dir='', bin_md5='')
    man = build.build(cfg, OUT_DIR, stock)
    say('patch: %d bytes of code + tables = %d of %d bytes in the unused region' % (man['code_bytes'], man['blob_bytes'], build.CAVE_END - build.CAVE))
    say('running the offline checks (about two minutes, about seven with varispeed) ...')
    ok = verify.run_all(OUT_DIR, say, stock)
    md5 = hashlib.md5(open(os.path.join(OUT_DIR, 'RC505PRG.BIN'), 'rb').read()).hexdigest()
    staged = 'this PC' if ok and the_link[0].kind == 'pc' else ''
    save_status(built_map=map_md5(cfg), verified=bool(ok), bin_md5=md5, built_at=time.strftime('%Y-%m-%d %H:%M'), staged_dir=staged)
    if ok:
        say('The update files are in: %s' % OUT_DIR)
    return ok


def job_stage(say):
    if not load_status().get('verified'):
        say('Build and check first: the last build did not pass (or the map changed since).')
        return False
    name = the_link[0].stage(OUT_DIR, say)
    save_status(staged_dir=name)
    return bool(name)


def job_copy(which):
    def fn(say):
        st = load_status()
        say('This only copies the files onto the unit\'s update drive. Nothing is written to the unit until you press WRITE on it.')
        if which == 'stock':
            good = the_link[0].copy_to_unit('stock', '', say, env.load_stock() if the_link[0].kind == 'pc' else None)
        else:
            if not st.get('verified'):
                say('Build and check first.')
                return False
            good = the_link[0].copy_to_unit(OUT_DIR, st.get('staged_dir', ''), say)
        if good:
            say('')
            say('NOW: unplug the USB cable from the RC-505 -> the screen says "[WRITE] to start" -> press WRITE ->')
            say('wait for "Completed." (do not power off before) -> power off and on -> plug the USB cable back in.')
            save_status(last_copy='%s, %s' % ('STOCK v2.01' if which == 'stock' else 'custom firmware ' + st.get('bin_md5', '')[:6],
                                              time.strftime('%Y-%m-%d %H:%M')))
        return good
    return fn


# ---- live CC sender -----------------------------------------------------------------------------------------------------------------
class Sender:
    def __init__(self):
        self.q = queue.Queue()
        self.pending = {}
        self.lock = threading.Lock()
        self.error = ''
        self.sent = 0
        threading.Thread(target=self.loop, daemon=True).start()

    def put(self, key, steps):
        """steps = list of ('cc', number, value) / ('wait', seconds). A newer request with the same key replaces a waiting one."""
        with self.lock:
            fresh = key not in self.pending
            self.pending[key] = steps
        if fresh:
            self.q.put(key)

    def loop(self):
        while True:
            key = self.q.get()
            with self.lock:
                steps = self.pending.pop(key)
            try:
                for st in steps:
                    if st[0] == 'wait':
                        time.sleep(st[1])
                    else:
                        the_link[0].send_cc(st[1], st[2])
                        self.sent += 1
                self.error = getattr(the_link[0], 'note', '')
            except link_mod.LinkError as e:
                self.error = str(e)
            except Exception as e:
                self.error = repr(e)
            time.sleep(SET_GAP)


sender = Sender()


def send_request(body):
    cfg = load_map()
    adr = dict(build.DEFAULT_ADDRESS)
    adr.update(cfg.get('address') or {})
    if 'cc' in body:
        cc, v = int(body['cc']), int(body['value'])
        if not (0 <= cc <= 127 and 0 <= v <= 127):
            return 'CC and value must be 0-127'
        sender.put('cc%d' % cc, [('cc', cc, v)])
        return ''
    pid = int(body['id'])
    if not 0 <= pid <= pdb.MAX_ID or DB[pid]['blocked']:
        return 'that parameter is blocked'
    steps = [('cc', adr['select_hi'], pid >> 7), ('cc', adr['select_lo'], pid & 127)]
    if 'exact' in body:
        v = int(body['exact'])
        if not DB[pid]['min'] <= v <= DB[pid]['max']:
            return 'value outside %d..%d' % (DB[pid]['min'], DB[pid]['max'])
        steps += [('cc', adr['value_hi'], v >> 7), ('wait', SELECT_LEAD), ('cc', adr['set_exact'], v & 127)]
    else:
        v = int(body['scaled'])
        if not 0 <= v <= 127:
            return 'value must be 0-127'
        steps += [('wait', SELECT_LEAD), ('cc', adr['set_scaled'], v)]
    sender.put('id%d' % pid, steps)
    return ''


# ---- http ---------------------------------------------------------------------------------------------------------------------------
def state():
    cfg = load_map()
    st = load_status()
    cur = map_md5(cfg)
    match = st.get('built_map') == cur
    return {'params': DB, 'map': cfg, 'assign_ccs': sorted(build.ASSIGN_CCS), 'reserved_ccs': sorted(build.RESERVED_CCS),
            'default_address': build.DEFAULT_ADDRESS, 'default_varispeed_cc': build.VARISPEED_CC_DEFAULT,
            'default_drum_kits_cc': build.kits.KIT_CC_DEFAULT,
            'looper_targets': [dict(build.looper_info(n), name=n, picker='Looper (steps like the menu knob)') for n in build.LOOPER_TARGETS], 'fx_types': pdb.FX_TYPES, 'settings': load_settings(),
            'have_stock': env.have_stock(), 'midi_outs': link_mod.pc_midi_outs(), 'data_dir': env.DATA, 'out_dir': OUT_DIR,
            'status': {'built': match, 'verified': bool(st.get('verified')) and match,
                       'staged': st.get('staged_dir', '') if match else '', 'bin_md5': st.get('bin_md5', ''),
                       'built_at': st.get('built_at', ''), 'last_copy': st.get('last_copy', '')}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, obj, code=200, ctype='application/json'):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/':
            self.reply(open(os.path.join(env.RES, 'cc_config.html'), 'rb').read(), ctype='text/html; charset=utf-8')
        elif self.path == '/api/state':
            self.reply(state())
        elif self.path == '/api/job':
            last_ping[0] = time.time()
            self.reply(dict(job, sender_error=sender.error, sent=sender.sent))
        elif self.path == '/api/link':
            self.reply({'text': the_link[0].status()})
        else:
            self.reply({'error': 'not found'}, 404)

    def do_POST(self):
        if self.headers.get('Origin') not in (None, URL, 'http://localhost:%d' % PORT):
            return self.reply({'error': 'wrong origin'}, 403)
        raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if self.path == '/api/stock':                 # the user's own copy of Roland's firmware (.BIN or the .zip), as raw bytes
            try:
                env.save_stock(env.stock_from_bytes(raw))
            except env.StockError as e:
                return self.reply({'error': str(e)}, 400)
            return self.reply({'ok': True, 'state': state()})
        body = json.loads(raw or b'{}')
        if self.path == '/api/save':
            cfg = {'_note': load_map().get('_note', ''), 'address': body.get('address'), 'redraw': bool(body.get('redraw', True))}
            for k, d in build.FEATURE_DEFAULTS.items():          # varispeed / DSP port: kept, never dropped on a save
                cfg[k] = bool(body.get(k, load_map().get(k, d)))
            vs_cc = body['varispeed_cc'] if 'varispeed_cc' in body else load_map().get('varispeed_cc', build.VARISPEED_CC_DEFAULT)
            cfg['varispeed_cc'] = None if vs_cc is None or vs_cc is False or vs_cc == '' else int(vs_cc)
            kit_cc = body.get('drum_kits_cc', load_map().get('drum_kits_cc'))
            cfg['drum_kits_cc'] = build.kits.KIT_CC_DEFAULT if kit_cc in (None, '') else int(kit_cc)
            cfg['cc'] = body.get('cc') or {}
            try:
                build.check_map(cfg, DB)
            except (build.MapError, KeyError, ValueError, TypeError) as e:
                return self.reply({'error': str(e)}, 400)
            if os.path.exists(MAP_PATH):
                os.replace(MAP_PATH, os.path.join(env.DATA, 'cc_map.previous.json'))
            json.dump(cfg, open(MAP_PATH, 'w', encoding='utf-8'), indent=1)
            self.reply({'ok': True, 'state': state()})
        elif self.path == '/api/settings':
            s = load_settings()
            if body.get('link') in ('pc', 'pi'):
                s['link'] = body['link']
            for k in ('pi_host', 'midi_out'):
                if isinstance(body.get(k), str):
                    s[k] = body[k].strip()[:120]
            json.dump(s, open(SETTINGS_PATH, 'w', encoding='utf-8'), indent=1)
            the_link[0].close()
            the_link[0] = link_mod.make(s)
            sender.error = ''
            save_status(staged_dir='this PC' if s['link'] == 'pc' and load_status().get('verified') else '')
            self.reply({'ok': True, 'state': state()})
        elif self.path == '/api/send':
            err = send_request(body)
            self.reply({'ok': not err, 'error': err}, 200 if not err else 400)
        elif self.path in ('/api/build', '/api/stage', '/api/copy', '/api/copy_stock'):
            fn = {'/api/build': job_build, '/api/stage': job_stage, '/api/copy': job_copy('build'),
                  '/api/copy_stock': job_copy('stock')}[self.path]
            self.reply({'ok': start_job(self.path[5:], fn)})
        elif self.path == '/api/open_folder':
            if os.path.isdir(OUT_DIR) and os.name == 'nt':
                os.startfile(OUT_DIR)
            self.reply({'ok': True})
        else:
            self.reply({'error': 'not found'}, 404)


def open_window():
    """Its own window when Edge or Chrome is there (app mode), else a tab in the default browser."""
    for base in (os.environ.get('ProgramFiles(x86)', ''), os.environ.get('ProgramFiles', ''), os.environ.get('LOCALAPPDATA', '')):
        for rel in (r'Microsoft\Edge\Application\msedge.exe', r'Google\Chrome\Application\chrome.exe'):
            exe = os.path.join(base, rel)
            if base and os.path.exists(exe):
                subprocess.Popen([exe, '--app=' + URL, '--window-size=1280,900'])
                return
    webbrowser.open(URL)


def idle_watch(srv):
    while True:
        time.sleep(5)
        if time.time() - last_ping[0] > IDLE_EXIT and not job['running']:
            the_link[0].close()
            srv.shutdown()
            return


def main():
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    except OSError:                                   # already running: just show its window again
        try:
            urllib.request.urlopen(URL + '/api/job', timeout=3)
            open_window()
        except OSError:
            pass
        return
    load_map()
    if '--no-browser' not in sys.argv:
        threading.Timer(0.4, open_window).start()
        threading.Thread(target=idle_watch, args=(srv,), daemon=True).start()
    srv.serve_forever()


if __name__ == '__main__':
    main()
