# GhostType - notes for AI agents

Read [README.md](README.md) sections "Pointer model", "API reference",
"Guide for AI agents" and "Gotchas and limits" before driving a board.

Short version:
- `GET /info` first: check `hostname`, `version` (2.x) and `usb_ready`.
- Pointer is ABSOLUTE: device units 0..32767 on the display the pointer is on,
  no acceleration. Always set a position before clicking (batch: abs + click).
- Use `client/ghosttype.py` (adds request ids so retries never type twice).
- Only US-keyboard characters can be typed; `400` means nothing was typed.
- Look at the screen after each important action; GhostType is blind.
- `POST /reset` releases stuck keys/buttons; `POST /reboot` restarts firmware.

Working on this repo:
- Firmware: `firmware/code.py`, `firmware/boot.py` (CircuitPython 10.x, Pico 2 W).
- Test on a board plugged into this Mac: `python3 tests/test_device.py --host IP`.
- Update a production board: BOOTSEL + `tools/update_fs.sh --prod`.
