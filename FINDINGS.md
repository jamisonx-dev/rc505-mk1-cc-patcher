# How the RC-505 mk1 firmware works (System Program 2.01)

Notes from reading and patching `RC505PRG.BIN` out of `rc505_sys_v201.zip` (dated 2020-08-24). Addresses are in the unpacked main
program, which runs at 0x60000000. **[unit]** = seen or measured on a real RC-505. Everything else was read from the code.

## The update file

- 0x000000: bootloader (raw Thumb-2, runs at 0x01000000). 0x002000: the Updater. 0x040000: the main program ("Appli").
- Both programs have a 0x40-byte header: name / date / version text, then at +0x28 load address, 0x40, compressed size,
  checksum, load address, unpacked size. The checksum is the 32-bit sum of the compressed bytes.
- Compression is Okumura's LZSS: 4096-byte window filled with zeros, start position 4078, flag bits lowest first, 1 = literal.
- No signature. The Updater checks the block names, the byte sums, and that each flash sector reads back as written.
- `ROMINFO.TXT` holds `first sector, last sector, sector size` = `0064,0511,4096`, so an update writes flash
  0x040000-0x1FFFFF. The bootloader and the Updater are never rewritten.
- The Updater starts with TAP TEMPO + RHYTHM START/STOP held at power-on **[unit]**. The bootloader checks those keys before it
  starts the main program.

## From a MIDI CC to an action

1. The channel filter (0x60007160) lets a CC through if Omni is on or the channel matches.
2. The CC goes into a mailbox with one slot per CC number (0x6002a7ee). Only the latest value is kept, and the channel is
   thrown away here.
3. A task empties the mailbox in CC-number order and posts one event per CC.
4. The event handler (0x60021a72) turns CC 1-31 and 64-95 into assign sources. **Every other CC is dropped.**
5. The assign slots listening to that source read, scale and set their parameter.

The patch hooks step 4 at 0x60021aa0, where the other CCs were dropped. It looks the CC up in its own table and sets the parameter
with the same calls the assigns use, so no file format or menu changes.

## The parameter store

- 808 parameters are saved, ids 0x000-0x327. An id is the position of the field in the unit's XML files. The full list
  with ranges is `src/rc505_params.json`; `src/unpack_stock.py` rebuilds it from the firmware.

| ids | what |
|---|---|
| 0x000-0x04f | TRACK1-5, 16 each |
| 0x050-0x057 | RHYTHM |
| 0x058-0x063 | memory name |
| 0x064-0x069 | MASTER |
| 0x06a-0x074 | REC_OPTION, PLAY_OPTION |
| 0x075-0x0d4 | ASSIGN1-16, 6 each |
| 0x0d5-0x0ff | INPUT_FX, TRACK_FX and BEAT_FX selection |
| 0x100-0x30f | the six FX slots, 88 each |
| 0x310-0x327 | system settings, USB, MIDI |

- Descriptor table at 0x600b5e60, 0x20 bytes per id: min, max, default, group.
- The firmware scales a CC with `min + (cc * (max - min + 1)) >> 7`. The patch does the same.
- Groups 0 and 1 (per memory) open with 0x6004c5a4, group 2 (system) with 0x6004c600. Using the first one for a system
  parameter stops the unit with SYSTEM ERROR **[unit]**.
- The setter (0x60027eae) also stops the unit for 17 ids: track MEASURE (three ids per track) and PLAY OPTION loop length
  (two ids). Those belong to the looper, and the menu changes them by sending it a message. The patch refuses the ids and
  offers separate "looper" targets that send the message.
- A few FX ids are only valid in one Track FX mode. The patch checks the mode before setting them.

## Varispeed

- The stock tempo change is slicing, not pitch shifting. Playback is cut into steps, and each step replays its slice of the
  original from the start, cut short or stretched out with jumps and crossfades.
- At power-on the unit copies code from image 0x6017fe44 to fast RAM at 0x01000300. The copier for each track's blocks
  (0x0100b878) runs there.
- The patch keeps the slice schedule, so sync and lengths do not change, but plays each slice at the speed that fills its new
  length.
- The loop has to run from fast RAM. From the main RAM it cost about 27 cycles per instruction **[unit]**, too slow for five
  tracks. The gap it uses is made writable by one more memory-protection region at boot.
- A time budget switches varispeed off if it ever takes too long three calls in a row.
- `src/rc505_varispeed.py` has the details and the status words it writes.

## AUTO measures

0x0100f8c6 settles the length of every new recording. On a track set to AUTO it returns the first loop's measure count, which is
why longer parts get cut off. The doubling option changes only that branch: twice the longest other AUTO loop, at most 16 times
the first. A non-zero count is a fixed length, so an early press does not end the recording **[unit]**.

## Drum kits

- The 22 rhythm sounds are complete WAV files inside the main program (mono, 16-bit, 44.1 kHz). Base 0x600c4720, offsets at
  0x60110358. 0x6005bb54 turns a sound number into an address; the patch changes the base there.
- RAM from 0x63dec000 up to the memory pool at 0x63ff0000 is unused and plays cleanly **[unit]**. That is the 2 MB limit.
- The unit has ordinary file functions: open 0x60033098, read 0x600330ec, close 0x60033088. The patch hooks the two places that
  load `MEMORY.RC0` (power-on, and leaving storage mode) and then reads `ROLAND\KITS.BIN` **[unit]**.
- `KITS.BIN`: `KIT1`, total size, number of kits, offset of the memory table (0 = none), then 22 addresses per kit (0 = Roland's
  sound), the optional table (99 bytes, one per memory: 0 = Roland's, 255 = keep the current kit), then the WAV files.
- The loader checks every address and size before using the file. A bad file is ignored.
- The current memory is parameter 0x310, counted from 0 **[unit]**.
- Lower rates: each voice has one unused word. The patch stores the playback step there at note-on, and a small sample reader in
  fast RAM steps through the sound, holding or interpolating **[unit]**.
- Limit: leaving storage mode while a kit sound is still ringing may give a burst of noise.

## The hidden SysEx port to the sound chip

- Read: `F0 41 10 3C 11 <4-byte address> <4-byte size> <checksum> F7`. Write: the same with `12` and data. 7 bits per byte, highest
  first. The address counts half-bytes and must be a multiple of 8; the size is 8 to 64.
- Normally it does not answer **[unit]**. A hidden page opens it, until power-off **[unit]**. The patch option "Open the DSP port"
  changes one byte so it is open at every power-on **[unit]**.
- It reaches the sound chip's memory, not the looper's parameters. A bad write can make noise or stop the sound until you
  power-cycle, so turn the volume down first.

## Things that do not work

- **MIDI channels as extra banks of CCs.** The channel is gone before the hook.
- **Playing samples straight from flash.** It works for a few minutes, then stops the unit with SYSTEM ERROR **[unit]**.
- **Code that looks unused may not be.** C++ constructors are listed in a table of relative offsets at 0x60134078, and fast RAM
  reaches main code through small jump stubs. A search for plain addresses misses both.
