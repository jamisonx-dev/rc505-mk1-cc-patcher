# Storage-mode tools

These edit the RC-505's own settings files on its USB storage drive. They do not need or change the firmware patch.
Use them to stamp the same 16 assigns, or any other setting, into all 99 memories at once.

| File | What |
|---|---|
| `rc505_write.sh` | Linux: finds the unit, backs up, applies a config, checks it, writes it back |
| `rc505_apply.py` | Applies a config to `MEMORY.RC0` / `SYSTEM.RC0`. Any system. Writes new files, never touches the unit |
| `rc505_assign.py`, `rc505_params.py` | The assign and parameter editors it uses |
| `example_config.json` | **Replaces all 16 assigns in all 99 memories.** Copy it and edit the copy |
| `FORMAT.md` | The file format |

On the unit: SYSTEM > USB Mode > STORAGE, then power-cycle it. **Copy the whole `ROLAND` folder to your computer first.**

Linux: `bash rc505_write.sh my_config.json` (backups go to `~/rc505_backups/`).

Windows or macOS: copy `MEMORY.RC0` and `SYSTEM.RC0` from `ROLAND/DATA` to a folder, then run
`py rc505_apply.py my_config.json MEMORY.RC0 SYSTEM.RC0`. Rename the `.new` files over the copies and put those back on the unit.

The editing and write-back were used on a real unit from a Raspberry Pi. The part of `rc505_write.sh` that finds the drive was
rewritten for this release and has not been run with a unit yet.

License: GPL v3 (`LICENSE` in this folder). The source and target name lists come from
[westlicht/rc505-editor](https://github.com/westlicht/rc505-editor) by Simon Kallweit.
