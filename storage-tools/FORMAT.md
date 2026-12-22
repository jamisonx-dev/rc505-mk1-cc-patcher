# RC-505 mk1 data-file format (`MEMORY.RC0` / `SYSTEM.RC0`)

How the RC-505 mk1 stores its memories and system settings on its USB storage drive.

Where each fact comes from:
- `[westlicht]`: from the source of [westlicht/rc505-editor](https://github.com/westlicht/rc505-editor) (GPL v3, by Simon
  Kallweit), whose sample `MEMORY.RC0` is byte-identical to a factory unit's.
- `[unit-verified]`: written to a real unit and read back on its screen. Checked that way: Src 16 = CC 1, SrcMod 0 =
  MOMENT, Tgt 35 = ALL START/STOP, and that the unit accepts an edited file. Min / Max show as dashes for trigger targets;
  they only matter for continuous ones (levels, pan, FX control).
- `[firmware]`: read from the display lists in firmware v2.01.

## Files (in the `ROLAND/` folder on the RC's USB storage)
- `MEMORY.RC0` — XML. Root `<database name="RC-505" revision="2">`, then
  `<mem id="0">` … `<mem id="98">` (99 memories). Big (~1.7 MB) because it holds
  every memory's full config. Loop audio is separate WAVs under `ROLAND/WAVE/…`.
- `SYSTEM.RC0` — XML. Global system settings (MIDI Rx/Tx/Sync/PC-out, etc.).

## `<mem>` block children (per memory)
`<NAME>` (`<C01>`…`<C16>` = ASCII codes, e.g. 73,78,73,84 = "INIT"),
`<TRACK1..5>`, `<RHYTHM>`, `<MASTER>` (`<Lvl>` 0-100, `<Tmp>` = BPM×10, e.g.
1200=120.0), `<REC_OPTION>`, `<PLAY_OPTION>`, `<ASSIGN1..16>`, `<INPUT_FX>`,
`<TRACK_FX>`, `<BEAT_FX1..3>`, `<INPUT_FX1..3>`, `<TRACK_FX1..3>`.

## ASSIGN block
```xml
<ASSIGN1>
	<Sw>1</Sw>       <!-- 0=off, 1=on -->
	<Src>0</Src>     <!-- index into SourceNames (below) -->
	<SrcMod>0</SrcMod><!-- 0=MOMENT, 1=TOGGLE  [westlicht, verify] -->
	<Tgt>79</Tgt>    <!-- index into TargetNames (below) -->
	<TgtMin>0</TgtMin>
	<TgtMax>100</TgtMax>
</ASSIGN1>
```
(Sample above is a factory-ish default: EXP PEDAL → INPUT LEVEL, 0..100.)
Indentation is TAB-based; match the existing file's formatting when writing.

## `<Src>` = index into SourceNames (0-78)
```
0 EXP PEDAL   1 CTL1 PEDAL   2 CTL2 PEDAL   3 INPUT FX KNOB   4 TRACK FX KNOB
5-9   TR1..TR5 REC/DUB
10-14 TR1..TR5 PLAY/STOP
15    SYNC START/STOP
16-46 = MIDI #CC 1 .. #CC 31      ->  Src(cc) = 15 + cc      (cc 1..31)
47-78 = MIDI #CC 64 .. #CC 95     ->  Src(cc) = cc - 17      (cc 64..95)
```
**Only CC 1-31 and 64-95 are valid MIDI sources** (matches the manual).

## `<Tgt>` = index into TargetNames (0-94)
```
0-4   TR1..TR5 REC/PLAY
5-9   TR1..TR5 PLAY/STOP
10-14 TR1..TR5 CLEAR
15-19 TR1..TR5 UNDO/REDO
20-24 TR1..TR5 PLAY LEVEL
25-29 TR1..TR5 PAN
30 TGT TR REC/PLAY   31 TGT TR STOP   32 TGT TR CLEAR   33 TGT TR UNDO/REDO
34 TGT TR PLAY LEV   35 ALL START/STOP   36 ALL CLEAR   37 UNDO/REDO
38 RHYTHM LEVEL   39 RHYTHM PATTERN (src typo "RHYYHM")   40 MEMORY LEVEL
41 TEMPO (TAP)   42 MASTER COMP   43 MASTER REVERB   44 OVERDUB MODE
45 INPUT FX ON/OFF   46 TRACK FX ON/OFF
47-52 INPUT FX A/B/C CONTROL, TRACK FX A/B/C CONTROL
53-64 INPUT FX A/B/C TYP INC/DEC, TRACK FX A/B/C TYP INC/DEC
65 INPUT FX CONTROL   66 TRACK FX CONTROL
67-70 INPUT/TRACK FX TYP INC/DEC   71-74 INPUT/TRACK FX INC/DEC
75 TARGET TRACK INC   76 TARGET TRACK DEC   77 MEMORY INC   78 MEMORY DEC
79 INPUT LEVEL
80-94 = #CC 1.. (MIDI-OUT targets; the RC re-transmits the CC from MIDI OUT)
```

## Deep parameters (FX / master comp+reverb / gate / stereo) -- `rc505_params.py`

All deep params are flat `<Tag>int</Tag>` inside a block. `rc505_params.py` sets any
of them byte-clean, scoped to a block, across all/selected mems (MEMORY) or a
SYSTEM section. Model + ranges from westlicht RC505.h/.cpp `[westlicht]`;
comp, reverb and the gate are `[unit-verified]`.

**Value encodings (stored int -> shown on unit):**
- DefaultType: stored==shown, 0..100  (reverb Rv, most FX depths/levels)
- ThresholdType: shown = stored-20 dB, stored 0..40 (20=0 dB)  (comp Cs, EQ bands, dynamics)
- LevelType, stored 0..100: the noise gate (InNsThrs) shows 1:1 `[unit-verified]`; track / memory / rhythm levels, line-out
  level and USB in / out levels show stored x 2 (0..200) `[firmware]`.
- TempoType: shown = stored*0.1 BPM, stored 400..2500 (Tmp 1200 = 120.0)
- PanType: shown = stored-50, stored 0..100 (50=CENTER)
- RateType: 0..100, then 101..114 = 4MEAS, 2MEAS, 1MEAS, half, dotted quarter, half triplet, quarter, dotted eighth,
  quarter triplet, eighth, dotted 16th, eighth triplet, 16th, 32nd (westlicht's "101..113" was one short). Step rate:
  0 = OFF, then the same list shifted by one (1..101 = 0..100, 102..115 = the notes). [firmware list + v2.0 supplement, 2026-11-17]
- Delay / Panning Delay / Roll time: 1..1000 = ms, 1001..1011 = 32nd, 16th, eighth triplet, dotted 16th, eighth, quarter
  triplet, dotted eighth, quarter, half triplet, dotted quarter, half. [firmware list 0x600b4954 + v2.0 supplement]
- Beat FX lengths: RepLen 0..8 = THRU, whole, dotted half, half, dotted quarter, quarter, eighth, 16th, 32nd;
  ShftShft 0..7 = THRU, 16th, eighth, quarter, dotted quarter, half, dotted half, whole;
  ScatLen 0..5 = THRU, half, dotted quarter, quarter, eighth, 16th. [firmware lists, LCD note glyphs decoded]
- RecAct 0 = REC->OVERDUB, 1 = REC->PLAY. Rhythm pattern names depend on the beat (17 lists, 413 names, 58 for 4/4).
- Bitmasks: MltSw bit 0/1/2 = FX slot A/B/C (from the code). AllStrt / AllStp / PhOutTr = tracks 1-5, track 1 = bit 0
  ASSUMED (not seen on the unit yet).
- MidiType: 0..127 (assign min/max)

**MEMORY.RC0 blocks (per `<mem>`):**
- `MASTER`: `Lvl`(LevelType) `Tmp`(TempoType) **`Cs`=comp(ThresholdType, ±20dB)** **`Rv`=reverb(0..100)** `PhOut`(0=MAIN/1=MONITOR) `PhOutTr`(bitset)
- `INPUT_FX` / `TRACK_FX` = bank cfg: `Sw`(0/1 on) `Sel`(0/1/2 = slot A/B/C) `Typ1/Typ2/Typ3`(FX type index per slot, SINGLE) `MltSw`/`MltTyp1-3`(MULTI) `Mod`/`MltMod`
- `INPUT_FX1/2/3`, `TRACK_FX1/2/3`, `BEAT_FX1/2/3` = each slot holds EVERY fx type's params; the slot's `Typ` selects which are live.

**FX param tags by type** (set the slot's `Typ` first, then the tag in `INPUT_FXn`):
Filter `FilTyp`(0LPF/1BPF/2HPF)`FilRat FilDep FilReso FilCut FilStpRat` · Phaser `PhRat PhDep PhReso PhStpRat PhLvl` · Flanger `FlRat FlDep FlReso FlStpRat FlLvl` · Synth `SynFreq SynReso SynDecay SynBal` · LoFi `LoFiDep LoFiSmpl LoFiBal` · RingMod `RmFreq RmBal` · GuitarToBass `GToB` · SlowGear `SgSens SgRisTim SgLvl` · Transpose `Trans` · PitchBend `PbPit PbBnd` · Robot `RoboNote RoboGen` · VocalDist `DistDist DistTon DistLvl` · Vocoder `VocoCar VocoSens VocoAtck VocoBal` · Dynamics `DynmTyp`(19 comp/lim modes)`DynmDynm`(ThresholdType) · **Eq** `EqLo EqLoMd EqHiMd EqHi EqLvl`(all ThresholdType ±20dB) · Isolator `IsoBnd IsoRat IsoDep IsoStpRat IsoLvl` · Octave `OctMod OctLvl` · Pan `PanTyp PanRat PanDep PanStpRat PanPos` · Tremolo `TrRat TrDep TrLvl` · Slicer `SlPat SlRat SlDep` · Delay `DlyTim DlyFb DlyLvl` · PanningDelay `PanDlyTim PanDlyFb PanDlyLvl` · TapeEcho `EchRat EchInt EchLvl` · GranularDelay `GraTim GraFb GraLvl` · Roll `RllTim RllMod RllFb RllLvl` · Chorus `ChoRat ChoDep ChoLvl` · Reverb `RevTim RevLvl RevDLvl` · BeatRepeat `RepTyp RepLen` · BeatShift `ShftTyp ShftShft` · Scatter `ScatTyp ScatLen` · VinylFlick `Flick`
(⚠ EQ is an FX type placed in a slot -- there is NO separate master EQ.)

**FX type index** (value for `Typ1/2/3` / `MltTyp1-3`) -- full order, matches the
observed file (Typ2=4=LoFi, Typ3=17=Pan):
`0 Filter, 1 Phaser, 2 Flanger, 3 Synth, 4 LoFi, 5 RingMod, 6 GuitarToBass,
7 SlowGear, 8 Transpose, 9 PitchBend, 10 Robot, 11 VocalDist, 12 Vocoder,
13 Dynamics, 14 Eq, 15 Isolator, 16 Octave, 17 Pan, 18 Tremolo, 19 Slicer,
20 Delay, 21 PanningDelay, 22 TapeEcho, 23 GranularDelay, 24 Roll, 25 Chorus,
26 Reverb, 27 BeatRepeat, 28 BeatShift, 29 BeatScatter, 30 VinylFlick`
(BEAT FX slots use 27-30; input/track FX use the lower set. `[westlicht]`, self-
consistent with the file; screen-confirm one when convenient.)

**SYSTEM.RC0 blocks:**
- `INPUT_OUTPUT`: **`InNsThrs`=noise gate (LevelType)** `InSrc`(**0=MONO / 1=STEREO**) `InLineOut`(bool) `LineOutLvl`(LevelType) `OutLvlSel`(0=LINE+PHONES/1=PHONES)
- `MIDI`: `RxCh`(0-idx) `TxCh`(16=follow Rx) `Omni`(1=on) `Sync`(0=AUTO) `InSel`(**MIDI Sync Source: 0=USB(AUTO)/1=MIDI**) `PcOut`(1=on)
- `USB` (mode/routing), `SETUP` (MemNum, LcdContrast, KnobMod, AutoOff, PhantomPwr)
