# RC-505 mk1 CC Patcher

<!-- INTRO: the owner's own words go here -->

Unofficial firmware patch and tools for the **original Boss RC-505** (mk1, System Program 2.01). **Not for the RC-505mkII.**

## What it adds

- **MIDI control of nearly everything.** The stock unit only listens to CC 1-31 and 64-95, through 16 assigns that you set up
  again in every memory. With the patch, any other free CC can drive any of 666 parameters, the same in all 99 memories.
  The unit's own assigns keep working as before.
- **Any parameter by number.** Five CCs (115-119 to start with) let software set any of those parameters without mapping
  them first.
- **Varispeed.** When the tempo changes, the loops change pitch with it, like tape. The stock unit keeps the pitch and
  re-slices the loop.
- **Optional: AUTO tracks double.** Each new track on MEASURE AUTO gets twice the length of the longest AUTO loop so far.
  Off by default.

## The mapping utility

**RC-505 CC Config** is where you set it all up:

- pick a parameter for each CC, knob or toggle, with your own range (it can run backwards)
- try every parameter live with a slider, once the patch is on the unit
- build the firmware and run all the checks
- copy it to the unit, or put Roland's original back
- print a cheat sheet

**RC-505 CC Patcher** is the quick way: drop Roland's zip on it and get a patched update with a starter map.

## You need Roland's update file

Roland's firmware is not in this repository or in the programs. Download `rc505_sys_v201.zip` from the Boss support site
(RC-505, Updates & Drivers). The tools check that it is the untouched 2.01 file, then patch your copy.

## Install

1. **Back up the unit**: USB storage mode, copy the whole `ROLAND` folder to your computer.
2. Run `RC-505 CC Config.exe` from the [Releases page](https://github.com/jamisonx-dev/rc505-mk1-cc-patcher/releases) (or `py src/rc505_cc_config.py`) and give it Roland's zip on the Setup tab.
3. Choose your CCs on the CC map tab and save.
4. On the Build tab, build. The checks take several minutes.
5. Power the RC-505 off. Hold **TAP TEMPO** + the **RHYTHM START/STOP** button (not ALL START/STOP) and power on. The screen
   says "RC-505 Updater".
6. Connect USB. Copy the files with the button on the Build tab, or copy `RC505PRG.BIN` and `ROMINFO.TXT` onto the
   `RC505_UPD` drive yourself.
7. Eject the drive, unplug USB, press **WRITE**, and wait for "Completed." Never power off before that.
8. Power off and on.

**The way back:** the same steps with the two files from Roland's own zip.

## Read this before you flash

**This is unofficial firmware. You use it at your own risk, with no warranty.** An update rewrites only the main program. The
updater is a separate program that the patch leaves alone, and it has been used on the test unit many times to go from one
build to another. Losing power during a write has not been tested.

If something goes wrong while playing, the unit can show SYSTEM ERROR or freeze until you power-cycle it. Early builds did
that; the ones known to cause it are fixed.

### What has been tested

Everything below comes from **one RC-505**, always installed through a Raspberry Pi.

| | On a real unit | Only in an emulator |
|---|---|---|
| Parameters by number (one or more from each group) | yes | all 666 |
| CC layer code in its current form | yes, in a build that also had AUTO doubling on | |
| Varispeed | yes, long sessions, beat FX included | |
| AUTO tracks double | yes. The length is fixed: pressing early does not end the loop | |
| CC to switch varispeed on / off (off by default) | **no** | yes |
| CCs for track MEASURE and LOOP LENGTH | **no** | yes |
| The exact file the starter map produces | **no** | yes |
| Test sliders and copying from a Windows PC | **no** | |
| Running the Python source on macOS or Linux | **no** | |

If you try one of the "no" rows, please open an issue and say how it went.

If all you want is for AUTO to stop cutting off later tracks, try setting those tracks to **MEASURE = FREE** first. That is a
stock setting and needs no patch.

## What is in here

| Folder | What |
|---|---|
| `src/` | The patcher, the mapping utility, and every check |
| `storage-tools/` | Separate scripts that edit the 16 stock assigns and other settings in all 99 memories at once, over USB storage. No firmware patch needed. GPL v3, see its README |
| `raspberry-pi/` | Optional scripts for a unit plugged into a Raspberry Pi |
| `FINDINGS.md` | How the firmware works, as far as it is known |

## Run from source

Python 3.12 is what it was built and tested with.

```
pip install -r requirements.txt
py src/rc505_cc_config.py                          # the mapping utility
py src/rc505_cc_patcher.py rc505_sys_v201.zip      # the quick patcher
py src/make_windows_tools.py                       # builds the two .exe files (needs pyinstaller)
py src/unpack_stock.py rc505_sys_v201.zip          # rebuilds the parameter list from the firmware
```

## License and credits

GPL v2 (see `LICENSE`), because the patcher uses [Keystone](https://www.keystone-engine.org/) and
[Unicorn](https://www.unicorn-engine.org/), which are GPL v2. It also uses [Capstone](https://www.capstone-engine.org/) (BSD).
`storage-tools/` is separate and GPL v3: its name lists come from
[westlicht/rc505-editor](https://github.com/westlicht/rc505-editor) by Simon Kallweit.

BOSS, Roland and RC-505 are trademarks of Roland Corporation. This project is independent and is not affiliated with or
endorsed by Roland.

The text and code in this repository were written with Claude.
