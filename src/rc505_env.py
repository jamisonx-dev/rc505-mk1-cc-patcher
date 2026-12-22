"""Where things live, for both ways of running: from this folder with `py`, or as a packaged Windows program (PyInstaller).

  RES   read-only files that ship with the tools (parameter list, the page, the self-test map)
  DATA  files the user owns: cc_map.json, settings.json, the build folder, and their copy of Roland's stock firmware

Roland's firmware file is never shipped: the user supplies RC505PRG.BIN (or the rc505_sys_v201.zip it comes in) from Roland's
own download, and it is checked by md5 to be System Program v2.01, the only version this patch was made for.
"""
import hashlib
import io
import os
import sys
import zipfile

FROZEN = bool(getattr(sys, 'frozen', False))
HERE = os.path.dirname(os.path.abspath(__file__))
RES = getattr(sys, '_MEIPASS', HERE) if FROZEN else HERE
DATA = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else HERE
STOCK_MD5 = 'ada3495cd6a57f296fd3f5e5279908ba'          # RC505PRG.BIN of Roland's RC-505 System Program Ver.2.01
STOCK_NAME = 'RC505PRG.BIN'
ROMINFO = b'0064,0511,4096\n'                            # the update's info file: flash sectors 64..511 x 4096 bytes


class StockError(Exception):
    pass


def stock_candidates():
    return [os.path.join(DATA, 'stock firmware', STOCK_NAME), os.path.join(DATA, STOCK_NAME)]


def check_stock(data):
    if len(data) != 0x200000:
        raise StockError('That is not an RC-505 firmware file (it should be exactly 2,097,152 bytes).')
    md5 = hashlib.md5(data).hexdigest()
    if md5 != STOCK_MD5:
        raise StockError('That is an RC-505 firmware file, but not the untouched System Program Ver.2.01 '
                         '(md5 %s, wanted %s). Use RC505PRG.BIN from Roland\'s rc505_sys_v201 download.' % (md5, STOCK_MD5))
    return data


def read_stock_file(path):
    """Read Roland's stock firmware from a .BIN, or from the .zip it is distributed in. Raises StockError with a plain message."""
    try:
        raw = open(path, 'rb').read()
    except OSError as e:
        raise StockError('Cannot read %s: %s' % (path, e))
    return stock_from_bytes(raw)


def stock_from_bytes(raw):
    if raw[:2] == b'PK':
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
            names = [n for n in z.namelist() if n.upper().endswith(STOCK_NAME)]
            if not names:
                raise StockError('There is no RC505PRG.BIN inside that zip.')
            raw = z.read(names[0])
        except zipfile.BadZipFile:
            raise StockError('That zip file cannot be opened.')
    return check_stock(raw)


def load_stock():
    for p in stock_candidates():
        if os.path.exists(p):
            return check_stock(open(p, 'rb').read())
    raise StockError('Roland\'s stock firmware has not been given to this tool yet.')


def have_stock():
    try:
        load_stock()
        return True
    except StockError:
        return False


def save_stock(data):
    check_stock(data)
    p = stock_candidates()[0]
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, 'wb').write(data)
    return p
