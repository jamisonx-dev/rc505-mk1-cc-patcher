#!/usr/bin/env bash
# rc505_write.sh -- push a config file to the RC-505 in USB STORAGE mode, safely.
# mount -> backup -> apply config -> byte-clean verify -> write -> md5 verify -> unmount.
# Usage:  bash rc505_write.sh config.json     (RC must be in STORAGE mode, power-cycled)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
CFG="${1:?usage: bash rc505_write.sh config.json   (start from a copy of example_config.json)}"
MNT=/mnt/rc505
STAGE=/tmp/rc505_stage
BK="$HOME/rc505_backups/$(date +%Y%m%d_%H%M%S)"

# 1. storage mode present?
# Found by its USB id, never by a fixed name: on many machines /dev/sda1 is the system disk.
DEV=""
for d in /dev/sd?1; do
  [ -b "$d" ] || continue
  p=$(udevadm info -q property -n "$d")
  if grep -qx "ID_VENDOR_ID=0582" <<<"$p" && grep -qx "ID_MODEL_ID=0170" <<<"$p"; then DEV="$d"; break; fi
done
if [ -z "$DEV" ]; then
  echo "RC-505 is NOT in USB STORAGE mode (no drive with USB id 0582:0170)."
  echo "On the unit:  SYSTEM -> Sys:USB Mode -> STORAGE,  then power-cycle it,  then re-run."
  exit 1
fi
echo "config: $CFG"

sudo mkdir -p "$MNT"; mkdir -p "$STAGE" "$BK"
sudo mount -o rw,uid="$(id -u)",gid="$(id -g)" "$DEV" "$MNT"
trap 'sync; sudo umount "$MNT" 2>/dev/null || true' EXIT

# 2. backup untouched originals
cp "$MNT/ROLAND/DATA/MEMORY.RC0" "$MNT/ROLAND/DATA/SYSTEM.RC0" "$BK"/
echo "backup -> $BK"

# 3. stage current device files, apply config on top of them
cp "$MNT/ROLAND/DATA/MEMORY.RC0" "$STAGE/MEMORY.RC0"
cp "$MNT/ROLAND/DATA/SYSTEM.RC0" "$STAGE/SYSTEM.RC0"
rm -f "$STAGE"/*.RC0.new
echo "-- applying config --"
python3 "$HERE/rc505_apply.py" "$CFG" "$STAGE/MEMORY.RC0" "$STAGE/SYSTEM.RC0"

# 4. byte-clean guard: every differing line must be a <Tag>int</Tag> value line
for f in MEMORY SYSTEM; do
  [ -f "$STAGE/$f.RC0.new" ] || { echo "$f: unchanged"; continue; }
  bad=$(diff "$STAGE/$f.RC0" "$STAGE/$f.RC0.new" | grep '^[<>]' \
        | grep -vcE '<[A-Za-z0-9_]+>-?[0-9]+</[A-Za-z0-9_]+>|^[<>] *$' || true)
  [ "$bad" = "0" ] || { echo "ABORT: $f edit touched $bad non-value line(s)"; exit 2; }
  echo "$f: byte-clean OK"
done

# 5. write back + md5 verify
for f in MEMORY SYSTEM; do
  if [ -f "$STAGE/$f.RC0.new" ]; then
    cp "$STAGE/$f.RC0.new" "$MNT/ROLAND/DATA/$f.RC0"; sync
    a=$(md5sum "$MNT/ROLAND/DATA/$f.RC0" | cut -d' ' -f1)
    b=$(md5sum "$STAGE/$f.RC0.new"       | cut -d' ' -f1)
    [ "$a" = "$b" ] && echo "$f: written + md5 OK" || { echo "ABORT: $f md5 mismatch"; exit 3; }
  fi
done

echo
echo "DONE. Power-cycle the RC-505 to load the new config."
