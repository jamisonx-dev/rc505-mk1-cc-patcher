# RC-505 on a Raspberry Pi (optional)

RC-505 CC Config can reach a unit plugged into a Raspberry Pi over ssh. Setup, on the Pi:

1. ssh login with a key, no password, and `sudo` without a password (it mounts the update drive).
2. `sudo apt install alsa-utils python3-mido python3-rtmidi`
3. `mkdir -p ~/rc505_fw/stock_v201`, then put `rc505_updater_copy.sh` in `~/rc505_fw/` and run `chmod +x` on it.
4. Put `RC505PRG.BIN` and `ROMINFO.TXT` from Roland's zip in `~/rc505_fw/stock_v201/`, for the way back.

Then choose "A Raspberry Pi over the network" on the Setup tab and enter `user@host`.

| File | What |
|---|---|
| `rc505_updater_copy.sh` | Copies an update onto the unit in updater mode and reads it back. It never starts the write |
| `vs_mail.py` | Varispeed off / on and its status counters. Needs the DSP port option in the firmware |
| `rc505_rq1.py` | Reads the sound chip's memory through the hidden SysEx port. Read only |
