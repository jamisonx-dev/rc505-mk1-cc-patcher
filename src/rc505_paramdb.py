"""RC-505 mk1 v2.01 parameter database: every parameter id with a plain label, its real range and whether the CC layer may set it.

Where each fact comes from (2026-11-15):
  * id <-> BLOCK/tag : rc505_param_ids.tsv (parsed out of the firmware's XML writer tables by param_ids.py).
  * min / max / default / group : the firmware's static descriptor table at 0x600b5e60 (0x20 bytes per id: min, max,
    default, group, slot, ...). Checked: MASTER/Tmp reads 400..2500 default 1200, INPUT_OUTPUT/InNsThrs default 40 (as in
    a real unit's SYSTEM.RC0), group column = 0 / 1 / 2 exactly on the id ranges the XML tables give.
  * blocked ids : read from FUN_60027eae (the setter) (see FINDINGS.md) plus ids this layer has no
    business writing (assign slots, memory name, recorded-wave bookkeeping, memory number, USB mode).
  * values : what the unit's screen shows for each stored value, from the firmware's own lists (value_names.py ->
    value_names.json, 2026-11-16); FX names as the screen writes them.
  * labels : the tag abbreviations spelled out. "shows" hints are only given where known: [unit] = seen on a unit's
    screen, [manual] = the Boss manual's range for that control. Everything else shows the stored number.

Import:  db = load()   -> list of dicts, index = id.
To rebuild rc505_params.json from your own copy of the firmware:  py unpack_stock.py  (it runs every step)
"""
import json
import os
import re
import struct

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = os.path.join(HERE, 'rc505_v201_app_60000000.bin')
TSV = os.path.join(HERE, 'rc505_param_ids.tsv')
BASE = 0x60000000
DESC_TABLE = 0x600B5E60
MAX_ID = 0x327

# ids FUN_60027eae sends straight to the assert handler (unit halts with SYSTEM ERROR)
ASSERTS = {0x70, 0x08, 0x09, 0x0A, 0x18, 0x19, 0x1A, 0x28, 0x29, 0x2A, 0x38, 0x39, 0x3A, 0x48, 0x49, 0x4A, 0x6F}
# ids with their own set routine inside FUN_60027eae. Read 2026-11-15: none of them can assert on a
# value inside the id's own range EXCEPT the four below, which assert when TRACK FX is in the other mode. The patch reads
# TRACK_FX/Mod (id 0xe0; 0 = MULTI, 1 = SINGLE, from the firmware's own assert texts) and drops the set in the wrong mode.
COUPLED = {0x53, 0x311, 0xE0, 0xE3, 0xE4, 0xE5, 0xE6, 0xE8, 0xEB, 0xED, 0xEF, 0xF2, 0xF4, 0xF6, 0xF9, 0xFB, 0xFD}
TRACK_FX_MODE = 0xE0
NEEDS_SINGLE = {0xE4, 0xE5, 0xE6}                     # TRACK_FX Typ1-3
NEEDS_MULTI = {0xE8}                                  # TRACK_FX MltTyp1
SIDE_NOTES = {0x53: 'changing it also puts the rhythm pattern back to its default',
              0xE0: '0 = multi, 1 = single',
              0xE4: 'only acts while Track FX mode is single', 0xE5: 'only acts while Track FX mode is single',
              0xE6: 'only acts while Track FX mode is single', 0xE8: 'only acts while Track FX mode is multi'}

FX_TYPES = ['Filter', 'Phaser', 'Flanger', 'Synth', 'LoFi', 'RingMod', 'GuitarToBass', 'SlowGear', 'Transpose', 'PitchBend',
            'Robot', 'VocalDist', 'Vocoder', 'Dynamics', 'Eq', 'Isolator', 'Octave', 'Pan', 'Tremolo', 'Slicer', 'Delay',
            'PanningDelay', 'TapeEcho', 'GranularDelay', 'Roll', 'Chorus', 'Reverb', 'BeatRepeat', 'BeatShift', 'BeatScatter',
            'VinylFlick']

# FX names as the RC-505's screen writes them (its own FX-type list = value_names.json, id 0xe4 TRACK_FX/Typ1), in
# title case for the page. Same order as FX_TYPES (checked in derive()).
FX_SCREEN = ['FILTER', 'PHASER', 'FLANGER', 'SYNTH', 'LO-FI', 'RING MODULATOR', 'GUITAR TO BASS', 'SLOW GEAR', 'TRANSPOSE',
             'PITCH BEND', 'ROBOT', 'VOCAL DIST', 'VOCODER', 'DYNAMICS', 'EQ', 'ISOLATOR', 'OCTAVE', 'PAN', 'TREMOLO',
             'SLICER', 'DELAY', 'PANNING DELAY', 'TAPE ECHO', 'GRANULAR DELAY', 'ROLL', 'CHORUS', 'REVERB', 'BEAT REPEAT',
             'BEAT SHIFT', 'BEAT SCATTER', 'VINYL FLICK']
FX_NICE = {code: ('EQ' if scr == 'EQ' else 'Lo-Fi' if scr == 'LO-FI' else scr.title().replace(' To ', ' to '))
           for code, scr in zip(FX_TYPES, FX_SCREEN)}
VALUE_NAMES = os.path.join(HERE, 'value_names.json')


# field position inside an FX slot -> FX type (from the XML field tables)
FX_FIELDS = [('Filter', 0, 5), ('Phaser', 6, 10), ('Flanger', 11, 15), ('Synth', 16, 19), ('LoFi', 20, 22), ('RingMod', 23, 24),
             ('GuitarToBass', 25, 25), ('SlowGear', 26, 28), ('Transpose', 29, 29), ('PitchBend', 30, 31), ('Robot', 32, 33),
             ('VocalDist', 34, 36), ('Vocoder', 37, 40), ('Dynamics', 41, 42), ('Eq', 43, 47), ('Isolator', 48, 52),
             ('Octave', 53, 54), ('Pan', 55, 59), ('Tremolo', 60, 62), ('Slicer', 63, 65), ('Delay', 66, 68),
             ('PanningDelay', 69, 71), ('TapeEcho', 72, 74), ('GranularDelay', 75, 77), ('Roll', 78, 81), ('Chorus', 82, 84),
             ('Reverb', 85, 87)]

ONOFF = '0 = off, 1 = on'
LBL = {
    # tracks
    'Rev': ('Reverse', ONOFF), 'PlyLvl': ('Play level', 'shows 0-200 = stored x2 [manual]'),
    'Pan': ('Pan', '0 = L50, 50 = centre, 100 = R50'), 'One': ('One-shot', ONOFF), 'TrkFx': ('Track FX on this track', ONOFF),
    'PlyMod': ('Play mode', ''), 'StrtMod': ('Start mode', ''), 'StpMod': ('Stop mode', ''), 'MeasMod': ('Measure mode', ''),
    'MeasLen': ('Measure length', ''), 'MeasBtLp': ('Measure beat/loop', ''), 'LpSync': ('Loop sync', ONOFF),
    'TmpSync': ('Tempo sync', ONOFF), 'RecTmp': ('Recorded tempo', 'BPM x10'), 'WavStat': ('Wave status', ''),
    'WavLen': ('Wave length', ''),
    # rhythm
    'Sw': ('On/off', ''), 'Lvl': ('Level', ''), 'Ptn': ('Pattern', ''), 'Bt': ('Beat', ''), 'LineOut': ('To line out', ONOFF),
    'RecCnt': ('Rec count-in', ''), 'PlyCnt': ('Play count-in', ''), 'Stp': ('Stop mode', ''),
    # master / options
    'Tmp': ('Tempo', 'BPM x10 (1200 = 120.0) [unit]'), 'Cs': ('Compressor', 'shows stored - 20 dB [unit]'),
    'Rv': ('Reverb', 'shows 0-100, 1:1 [unit]'), 'PhOut': ('Phones out', '0 = main, 1 = monitor'),
    'PhOutTr': ('Phones out tracks', 'bit per track'), 'DubMod': ('Overdub mode', ''), 'RecAct': ('Rec action', ''),
    'RecQtz': ('Rec quantize', ''), 'SinglePlyChg': ('Single-play change', ''), 'LpQtz': ('Loop quantize', ''),
    'LpMod': ('Loop mode', ''), 'LpLen': ('Loop length', ''), 'AllStrt': ('All-start tracks', 'bit per track'),
    'AllStp': ('All-stop tracks', 'bit per track'), 'FadeTim': ('Fade time', ''), 'TgtTr': ('Target track', '0-4 = track 1-5'),
    # fx banks
    'Mod': ('Mode', ''), 'MltMod': ('Multi mode', ''), 'Sel': ('Selected slot', '0/1/2 = A/B/C'),
    'Typ1': ('Slot A FX type', 'fxtype'), 'Typ2': ('Slot B FX type', 'fxtype'), 'Typ3': ('Slot C FX type', 'fxtype'),
    'MltSw': ('Multi switches', ''), 'MltTyp1': ('Multi slot A type', ''), 'MltTyp2': ('Multi slot B type', ''),
    'MltTyp3': ('Multi slot C type', ''),
    # beat fx
    'RepTyp': ('Beat Repeat type', ''), 'RepLen': ('Beat Repeat length', ''), 'ShftTyp': ('Beat Shift type', ''),
    'ShftShft': ('Beat Shift shift', ''), 'ScatTyp': ('Beat Scatter type', ''), 'ScatLen': ('Beat Scatter length', ''),
    'Flick': ('Vinyl Flick', ''),
    # fx slot parameters
    'FilTyp': ('Type', '0 = LPF, 1 = BPF, 2 = HPF'), 'FilRat': ('Rate', 'rate'), 'FilDep': ('Depth', ''),
    'FilReso': ('Resonance', ''), 'FilCut': ('Cutoff', ''), 'FilStpRat': ('Step rate', ''),
    'PhRat': ('Rate', 'rate'), 'PhDep': ('Depth', ''), 'PhReso': ('Resonance', ''), 'PhStpRat': ('Step rate', ''),
    'PhLvl': ('Level', ''), 'FlRat': ('Rate', 'rate'), 'FlDep': ('Depth', ''), 'FlReso': ('Resonance', ''),
    'FlStpRat': ('Step rate', ''), 'FlLvl': ('Level', ''), 'SynFreq': ('Frequency', ''), 'SynReso': ('Resonance', ''),
    'SynDecay': ('Decay', ''), 'SynBal': ('Balance', ''), 'LoFiDep': ('Bit depth', ''), 'LoFiSmpl': ('Sample rate', ''),
    'LoFiBal': ('Balance', ''), 'RmFreq': ('Frequency', ''), 'RmBal': ('Balance', ''), 'GToB': ('Balance', ''),
    'SgSens': ('Sensitivity', ''), 'SgRisTim': ('Rise time', ''), 'SgLvl': ('Level', ''), 'Trans': ('Transpose', 'semitones'),
    'PbPit': ('Pitch', ''), 'PbBnd': ('Bend', ''), 'RoboNote': ('Note', ''), 'RoboGen': ('Gender', ''),
    'DistDist': ('Distortion', ''), 'DistTon': ('Tone', ''), 'DistLvl': ('Level', ''), 'VocoCar': ('Carrier', ''),
    'VocoSens': ('Mod sensitivity', ''), 'VocoAtck': ('Attack', ''), 'VocoBal': ('Balance', ''), 'DynmTyp': ('Type', ''),
    'DynmDynm': ('Amount', ''), 'EqLo': ('Low', 'shows stored - 20 dB'),
    'EqLoMd': ('Low-mid', 'shows stored - 20 dB'), 'EqHiMd': ('High-mid', 'shows stored - 20 dB'),
    'EqHi': ('High', 'shows stored - 20 dB'), 'EqLvl': ('Level', 'shows stored - 20 dB'), 'IsoBnd': ('Band', ''),
    'IsoRat': ('Rate', 'rate'), 'IsoDep': ('Depth', ''), 'IsoStpRat': ('Step rate', ''), 'IsoLvl': ('Band level', ''),
    'OctMod': ('Mode', ''), 'OctLvl': ('Octave level', ''), 'PanTyp': ('Type', ''), 'PanRat': ('Rate', 'rate'),
    'PanDep': ('Depth', ''), 'PanStpRat': ('Step rate', ''), 'PanPos': ('Position', '50 = centre'),
    'TrRat': ('Rate', 'rate'), 'TrDep': ('Depth', ''), 'TrLvl': ('Level', ''), 'SlPat': ('Pattern', ''),
    'SlRat': ('Rate', 'rate'), 'SlDep': ('Depth', ''), 'DlyTim': ('Time', ''), 'DlyFb': ('Feedback', ''),
    'DlyLvl': ('Level', ''), 'PanDlyTim': ('Time', ''), 'PanDlyFb': ('Feedback', ''), 'PanDlyLvl': ('Level', ''),
    'EchRat': ('Repeat rate', ''), 'EchInt': ('Intensity', ''), 'EchLvl': ('Level', ''), 'GraTim': ('Time', ''),
    'GraFb': ('Feedback', ''), 'GraLvl': ('Level', ''), 'RllTim': ('Time', ''), 'RllMod': ('Mode', ''),
    'RllFb': ('Feedback', ''), 'RllLvl': ('Level', ''), 'ChoRat': ('Rate', 'rate'), 'ChoDep': ('Depth', ''),
    'ChoLvl': ('Level', ''), 'RevTim': ('Time', ''), 'RevLvl': ('Level', ''), 'RevDLvl': ('Dry level', ''),
    # system
    'MemNum': ('Memory number', ''), 'LcdContrast': ('LCD contrast', ''), 'PhantomPwr': ('Phantom power', ONOFF + ' [unit]'),
    'DispMod': ('Display mode', ''), 'IndMod': ('Indicator mode', ''), 'AutoOff': ('Auto power-off', ONOFF),
    'AllClr': ('All clear enabled', ''), 'QuickClr': ('Quick clear enabled', ''), 'KnobMod': ('Knob mode', ''),
    'InNsThrs': ('Input noise gate threshold', 'shows 0-100, 1:1 [unit]'),
    'LineOutLvl': ('Line out level', 'shows 0-200 = stored x2 [manual]'), 'InSrc': ('Input source', '0 = mono, 1 = stereo [unit]'),
    'InLineOut': ('Input to line out', ONOFF), 'OutLvlSel': ('Output level knob controls', '0 = line + phones, 1 = phones'),
    'AuRouting': ('USB audio routing', ''), 'InLvl': ('USB in level', 'shows 0-200 = stored x2 [manual]'),
    'OutLvl': ('USB out level', 'shows 0-200 = stored x2 [manual]'), 'RxCh': ('MIDI receive channel', '0-15 = ch 1-16'),
    'Omni': ('MIDI omni', ONOFF + ' [unit]'), 'TxCh': ('MIDI transmit channel', '16 = same as receive'),
    'Sync': ('MIDI sync', '0 = auto'), 'InSel': ('MIDI sync source', '0 = USB (auto), 1 = MIDI [unit]'),
    'PcOut': ('Program change out', ONOFF),
}
BLOCK_LBL = {'RHYTHM': 'Rhythm', 'NAME': 'Memory name', 'MASTER': 'Master', 'REC_OPTION': 'Rec option',
             'PLAY_OPTION': 'Play option', 'INPUT_FX': 'Input FX', 'TRACK_FX': 'Track FX', 'SETUP': 'System',
             'INPUT_OUTPUT': 'System in/out', 'USB': 'System USB', 'MIDI': 'System MIDI'}
# block-specific overrides for tags that mean different things in different blocks
SPECIAL = {('MASTER', 'Lvl'): ('Memory level', ''),
           ('RHYTHM', 'Lvl'): ('Level', 'shows 0-200 = stored x2 [manual]'),
           ('RHYTHM', 'Sw'): ('On/off', '0 = off; 1 and 2 = two on states (the firmware lights the RHYTHM button '
                                        'differently for each); which is which is not confirmed'),
           ('INPUT_FX', 'Sw'): ('On/off', ONOFF), ('TRACK_FX', 'Sw'): ('On/off', ONOFF),
           ('INPUT_FX', 'MltMod'): ('Multi routing', 'two settings that rewire slots A-C inside the DSP; not in the '
                                    'manual, what you hear is not confirmed'),
           ('TRACK_FX', 'MltMod'): ('Multi routing', 'two settings that rewire slots A-C inside the DSP; not in the '
                                    'manual, what you hear is not confirmed'),
           ('USB', 'Mod'): ('USB mode', '')}

# Value names the firmware has no list for, built from what its code does (2026-11-17):
#  * MltSw: in multi mode pressing FX slot n flips bit n (FUN_60036e10: 1 << slot ^ MltSw), so 1 = A, 2 = B, 4 = C.
#    Shown the way the unit's own "Sys:Display FX" screen marks them: * = on, - = off.
#  * AllStrt / AllStp / PhOutTr: five tracks, shown as the manual prints the screen ("- o - o o", track 1 first).
#    Track 1 = bit 0 is ASSUMED (the FX switches above use bit 0 = first slot); not yet seen on the unit.
TRACK_BITS_HINT = 'track 1 first; track 1 = lowest bit is assumed, not yet seen on the unit'
TRACK_BITS = [' '.join('o' if v >> t & 1 else '-' for t in range(5)) for v in range(32)]
SLOT_BITS = ['A%s B%s C%s' % tuple('*' if v >> s & 1 else '-' for s in range(3)) for v in range(8)]


def _block_info(block):
    """-> (group label for the picker, short prefix for the parameter label, fx slot info)"""
    m = re.match(r'TRACK(\d)$', block)
    if m:
        return 'Tracks', 'Track %s' % m.group(1)
    m = re.match(r'ASSIGN(\d+)$', block)
    if m:
        return 'Assign slots', 'Assign %s' % m.group(1)
    m = re.match(r'BEAT_FX(\d)$', block)
    if m:
        return 'Beat FX', 'Beat FX %s' % 'ABC'[int(m.group(1)) - 1]
    m = re.match(r'(INPUT|TRACK)_FX(\d)$', block)
    if m:
        side = m.group(1).capitalize()
        return '%s FX slot %s' % (side, 'ABC'[int(m.group(2)) - 1]), '%s FX %s' % (side, 'ABC'[int(m.group(2)) - 1])
    lbl = BLOCK_LBL.get(block, block)
    grp = 'System' if lbl.startswith('System') else 'Memory name' if block == 'NAME' else \
        'FX on/off + type' if block in ('INPUT_FX', 'TRACK_FX') else 'Memory + options' if block in ('MASTER', 'REC_OPTION', 'PLAY_OPTION') else lbl
    return grp, lbl


def load():
    """The parameter list. Reads the shipped rc505_params.json when it is there (the packaged tools have no firmware image
    to derive it from); derive() rebuilds it from the image + tsv."""
    import rc505_env as env
    p = os.path.join(env.RES, 'rc505_params.json')
    if os.path.exists(p):
        db = json.load(open(p, encoding='utf-8'))
        assert [x['id'] for x in db] == list(range(MAX_ID + 1))
        return db
    return derive()


def derive():
    img = open(IMAGE, 'rb').read()
    rows = [l.split('\t') for l in open(TSV, encoding='utf-8').read().splitlines()[1:]]
    names = json.load(open(VALUE_NAMES))           # the unit's own value names (value_names.py)
    assert names[str(0xE4)] == FX_SCREEN, 'FX_SCREEN no longer matches the firmware list'
    db = []
    for idhex, _dec, _grp, block, tag in rows:
        pid = int(idhex, 16)
        block, tag = block.strip('<>'), tag.strip('<>')
        mn, mx, df, group = struct.unpack_from('<4i', img, DESC_TABLE - BASE + pid * 0x20)
        picker, prefix = _block_info(block)
        name, hint = SPECIAL.get((block, tag)) or LBL.get(tag) or (tag, '')
        fxtype = None
        m = re.match(r'(INPUT|TRACK)_FX(\d)$', block)
        if m:
            field = (pid - (0x100 if m.group(1) == 'INPUT' else 0x208)) % 0x58
            fxtype = next(t for t, a, b in FX_FIELDS if a <= field <= b)
            fx = FX_NICE[fxtype]
            # no doubled words: "Transpose Transpose" -> "Transpose", "Octave Octave level" -> "Octave level"
            label = '%s: %s' % (prefix, name) if name.lower().split()[0] == fx.lower().split()[0] else '%s: %s %s' % (prefix, fx, name)
        elif block == 'NAME':
            label = 'Memory name character %s' % tag[1:]
        else:
            label = '%s: %s' % (prefix, name)
        if hint == 'rate':
            hint = '0-100, then note values above 100'
        if hint == 'fxtype':
            hint = ''
        blocked = ''
        if pid in ASSERTS:
            blocked = 'the firmware halts if this is set this way'
        elif block.startswith('ASSIGN'):
            blocked = 'assign slot settings (the assign listeners would not follow a raw change)'
        elif block == 'NAME':
            blocked = 'memory name'
        elif tag in ('WavStat', 'WavLen', 'RecTmp'):
            blocked = 'recorded-loop bookkeeping, not a control'
        elif tag == 'MemNum':
            blocked = 'use Program Change to select a memory'
        elif (block, tag) == ('USB', 'Mod'):
            blocked = 'USB mode switch (needs a power cycle; would drop this MIDI link)'
        if pid in SIDE_NOTES:
            hint = (hint + '; ' if hint else '') + SIDE_NOTES[pid]
        values = names.get(str(pid))
        values_by = None
        if tag in ('AllStrt', 'AllStp', 'PhOutTr'):
            values, hint = TRACK_BITS, TRACK_BITS_HINT
        elif tag == 'MltSw':
            values, hint = SLOT_BITS, 'which of slots A-C are on in multi mode (from the code)'
        elif (block, tag) == ('RHYTHM', 'Ptn'):
            values_by = {'beat_id': 0x53, 'lists': names['rhythm_by_beat']}
            hint = 'the names depend on Rhythm: Beat; shown for 4/4, the default (58 patterns; other beats have 20-23)'
        if values:                                 # the value names say it better than these number hints
            hint = re.sub(r'^(0 = off, 1 = on|shows [^;]*|0-4 = track 1-5|0 = [^;]*|16 = same as receive|50 = centre'
                          r'|0-100, then note values above 100)(; |$)', '', hint)
        row = {'id': pid, 'key': '%s/%s' % (block, tag), 'block': block, 'tag': tag, 'picker': picker, 'label': label,
               'fxtype': fxtype and FX_NICE[fxtype], 'min': mn, 'max': mx, 'default': df, 'group': group, 'hint': hint,
               'values': values, 'blocked': blocked}
        if values_by:
            row['values_by'] = values_by
        db.append(row)
    assert [p['id'] for p in db] == list(range(MAX_ID + 1)), 'id list has a gap'
    assert all(0 <= p['min'] <= p['default'] <= p['max'] for p in db)
    assert all(p['group'] == (0 if p['id'] <= 0xFF else 1 if p['id'] <= 0x30F else 2) for p in db)
    return db


if __name__ == '__main__':
    db = derive()
    json.dump(db, open(os.path.join(HERE, 'rc505_params.json'), 'w'), indent=0)
    print('%d parameters, %d settable, %d blocked' % (len(db), sum(not p['blocked'] for p in db), sum(bool(p['blocked']) for p in db)))
