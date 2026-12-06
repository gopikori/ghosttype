#!/bin/bash
# update_fs.sh - update GhostType files on a Pico that is in BOOTSEL mode,
# keeping settings.toml (Wi-Fi credentials, hostname, token).
#
#   tools/update_fs.sh --dev     copy firmware + create ghosttype_dev marker
#                                (USB drive + serial console stay on)
#   tools/update_fs.sh --prod    copy firmware + remove the marker (HID only)
#   tools/update_fs.sh --backup  only save a full flash backup
#
# Needs: picotool (brew install picotool), the Pico in BOOTSEL mode (hold
# BOOTSEL while plugging in), CircuitPython 10.x already on the board.
# The flash backup contains the Wi-Fi password in plain text: it is written
# to a private temp dir (mode 700) and its path is printed. Delete it after.
set -euo pipefail

MODE="${1:-}"
case "$MODE" in --dev|--prod|--backup) ;; *) echo "usage: $0 --dev|--prod|--backup" >&2; exit 2;; esac

ROOT=$(cd "$(dirname "$0")/.." && pwd)
FW="$ROOT/firmware"
BUNDLE=$(ls -d "$ROOT"/lib/adafruit-bundle-10x/*/lib 2>/dev/null | head -1 || true)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/ghosttype-fs.XXXXXX")
chmod 700 "$WORK"

info=$(picotool info -a 2>&1) || { echo "$info" >&2; echo "Is the Pico in BOOTSEL mode?" >&2; exit 1; }
# CircuitPython reports its FAT filesystem as an "embedded drive" entry, as
# flash offsets (0x00181000-0x00200000) or absolute XIP addresses (0x1...).
read -r FS_START FS_END < <(echo "$info" | grep -i "embedded drive" | grep -oE '0x[0-9a-fA-F]+' | head -2 | tr '\n' ' '; echo)
[ -n "${FS_START:-}" ] && [ -n "${FS_END:-}" ] || { echo "cannot find the CircuitPython filesystem (embedded drive) in picotool info" >&2; exit 1; }
if [ $(( FS_START )) -lt $(( 0x10000000 )) ]; then FS_START=$(printf '0x%x' $(( FS_START + 0x10000000 ))); fi
if [ $(( FS_END )) -lt $(( 0x10000000 )) ]; then FS_END=$(printf '0x%x' $(( FS_END + 0x10000000 ))); fi
echo "filesystem: $FS_START - $FS_END"

picotool save -r 0x10000000 "$FS_END" "$WORK/flash-backup.bin" >/dev/null
echo "flash backup: $WORK/flash-backup.bin  (contains Wi-Fi password - delete after use)"
[ "$MODE" = "--backup" ] && exit 0

OFF=$(( FS_START - 0x10000000 ))
dd if="$WORK/flash-backup.bin" of="$WORK/fs.img" bs=4096 skip=$(( OFF / 4096 )) status=none
mkdir "$WORK/fs"
hdiutil attach -quiet -nobrowse -imagekey diskimage-class=CRawDiskImage -mountpoint "$WORK/fs" "$WORK/fs.img"
trap 'hdiutil detach -quiet "$WORK/fs" 2>/dev/null || true' EXIT

[ -f "$WORK/fs/settings.toml" ] || echo "WARNING: no settings.toml on the board (Wi-Fi will not connect)" >&2
cp "$FW/code.py" "$FW/boot.py" "$FW/index.html" "$WORK/fs/"
mkdir -p "$WORK/fs/lib"
if [ -n "$BUNDLE" ]; then
  rm -rf "$WORK/fs/lib/adafruit_hid"
  cp -R "$BUNDLE/adafruit_hid" "$WORK/fs/lib/"
fi
[ -d "$WORK/fs/lib/adafruit_hid" ] || { echo "adafruit_hid missing on the board and no bundle in lib/" >&2; exit 1; }
if [ "$MODE" = "--dev" ]; then : > "$WORK/fs/ghosttype_dev"; else rm -f "$WORK/fs/ghosttype_dev"; fi
rm -f "$WORK/fs/boot.py.off"
sync
hdiutil detach -quiet "$WORK/fs"
trap - EXIT

picotool load -o "$FS_START" "$WORK/fs.img" -t bin >/dev/null
picotool reboot >/dev/null
rm -f "$WORK/fs.img"
echo "done ($MODE). Board rebooted. Backup kept at $WORK/flash-backup.bin"
