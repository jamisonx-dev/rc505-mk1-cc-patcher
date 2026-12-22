#!/bin/bash
# Run ON THE PI (or any Linux machine). Waits for the RC-505 in UPDATER mode (drive labelled RC505_UPD), copies RC505PRG.BIN + ROMINFO.TXT
# into its root, then re-reads them from the device and compares checksums before unmounting.
# It never starts the update: that is the WRITE button on the unit.
#
#   rc505_updater_copy.sh DIR        DIR holds RC505PRG.BIN and ROMINFO.TXT
set -u
DIR=${1:?usage: rc505_updater_copy.sh DIR}
MNT=/mnt/rc505upd
for f in RC505PRG.BIN ROMINFO.TXT; do
  [ -f "$DIR/$f" ] || { echo "missing $DIR/$f"; exit 2; }
done
echo "files to copy:"; md5sum "$DIR/RC505PRG.BIN" "$DIR/ROMINFO.TXT"
echo "waiting up to 180 s for a drive labelled RC505_UPD (put the unit in updater mode and plug USB in)..."
DEV=""
for i in $(seq 1 180); do
  DEV=$(lsblk -nrpo NAME,LABEL | awk '$2=="RC505_UPD"{print $1; exit}')
  [ -n "$DEV" ] && break
  sleep 1
done
if [ -z "$DEV" ]; then
  echo "NOT FOUND. Block devices now:"; lsblk -o NAME,LABEL,SIZE,TRAN; lsusb | grep -i -E "0582|roland"
  exit 1
fi
echo "found $DEV"
sudo mkdir -p "$MNT"
sudo mount -o rw,sync "$DEV" "$MNT" || { echo "mount failed"; exit 3; }
echo "files already on the drive:"; ls -la "$MNT"
sudo cp "$DIR/RC505PRG.BIN" "$DIR/ROMINFO.TXT" "$MNT"/ || { echo "copy failed"; sudo umount "$MNT"; exit 4; }
sync
sudo umount "$MNT" || { echo "umount failed"; exit 5; }
# remount read-only so the check reads the device, not the page cache
sudo mount -o ro "$DEV" "$MNT" || { echo "remount failed"; exit 6; }
echo "read back from the device:"
( cd "$MNT" && md5sum RC505PRG.BIN ROMINFO.TXT )
OK=1
for f in RC505PRG.BIN ROMINFO.TXT; do
  a=$(md5sum < "$DIR/$f" | cut -d' ' -f1); b=$(md5sum < "$MNT/$f" | cut -d' ' -f1)
  [ "$a" = "$b" ] || { echo "MISMATCH $f"; OK=0; }
done
sudo umount "$MNT"
if [ "$OK" = 1 ]; then
  echo "COPY VERIFIED. Now unplug the USB cable from the RC-505; the screen should say [WRITE] to start."
else
  echo "COPY NOT VERIFIED - do not press WRITE."; exit 7
fi
