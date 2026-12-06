"""
GhostType - boot.py (runs once at power-on / hard reset)

USB identity of the Pico (one composite HID interface):
  - keyboard          (report id 1, standard keyboard)
  - absolute pointer  (report id 3: 5 buttons, x/y 0..32767, wheel, horizontal pan)

Why an ABSOLUTE pointer only (measured on macOS, Dec 2026):
  * No pointer acceleration: x/y map linearly onto the display the pointer is
    on, so an agent can click exact pixels without calibration curves.
  * A relative mouse next to it does not work: both share one HID interface
    and macOS then ends a held button on every absolute move (no drags), or
    ignores the relative mouse's buttons. CircuitPython cannot split them into
    separate interfaces. code.py emulates relative moves exactly instead.

Modes:
  - production (default): ONLY the HID devices above. No USB drive, no serial
    console, no MIDI. Endpoint-protection tools see a plain keyboard + mouse.
  - development: if a file named "ghosttype_dev" exists in the CIRCUITPY root,
    the USB drive and serial console stay enabled as well. Delete the file
    (tools/update_fs.sh --prod) and replug to go back to production.

Recovery: hold BOOTSEL while plugging in (see README, "Updating the firmware").
Keep this file small: an error here starts CircuitPython in safe mode.
"""

import os
import storage
import usb_cdc
import usb_hid
import usb_midi

# Absolute pointer, 7-byte report: buttons, x (u16 LE), y (u16 LE), wheel, pan.
ABS_MOUSE_DESCRIPTOR = bytes((
    0x05, 0x01,        # Usage Page (Generic Desktop)
    0x09, 0x02,        # Usage (Mouse)
    0xA1, 0x01,        # Collection (Application)
    0x85, 0x03,        #   Report ID (3)
    0x09, 0x01,        #   Usage (Pointer)
    0xA1, 0x00,        #   Collection (Physical)
    0x05, 0x09,        #     Usage Page (Button)
    0x19, 0x01,        #     Usage Minimum (1)
    0x29, 0x05,        #     Usage Maximum (5)
    0x15, 0x00,        #     Logical Minimum (0)
    0x25, 0x01,        #     Logical Maximum (1)
    0x95, 0x05,        #     Report Count (5)
    0x75, 0x01,        #     Report Size (1)
    0x81, 0x02,        #     Input (Data, Var, Abs)
    0x95, 0x01,        #     Report Count (1)
    0x75, 0x03,        #     Report Size (3)
    0x81, 0x03,        #     Input (Const) - padding
    0x05, 0x01,        #     Usage Page (Generic Desktop)
    0x09, 0x30,        #     Usage (X)
    0x09, 0x31,        #     Usage (Y)
    0x16, 0x00, 0x00,  #     Logical Minimum (0)
    0x26, 0xFF, 0x7F,  #     Logical Maximum (32767)
    0x75, 0x10,        #     Report Size (16)
    0x95, 0x02,        #     Report Count (2)
    0x81, 0x02,        #     Input (Data, Var, Abs)
    0x09, 0x38,        #     Usage (Wheel)
    0x15, 0x81,        #     Logical Minimum (-127)
    0x25, 0x7F,        #     Logical Maximum (127)
    0x75, 0x08,        #     Report Size (8)
    0x95, 0x01,        #     Report Count (1)
    0x81, 0x06,        #     Input (Data, Var, Rel)
    0x05, 0x0C,        #     Usage Page (Consumer)
    0x0A, 0x38, 0x02,  #     Usage (AC Pan)
    0x15, 0x81,        #     Logical Minimum (-127)
    0x25, 0x7F,        #     Logical Maximum (127)
    0x75, 0x08,        #     Report Size (8)
    0x95, 0x01,        #     Report Count (1)
    0x81, 0x06,        #     Input (Data, Var, Rel)
    0xC0,              #   End Collection
    0xC0,              # End Collection
))

ABS_MOUSE = usb_hid.Device(
    report_descriptor=ABS_MOUSE_DESCRIPTOR,
    usage_page=0x01, usage=0x02,
    report_ids=(3,), in_report_lengths=(7,), out_report_lengths=(0,),
)

try:
    DEV_MODE = "ghosttype_dev" in os.listdir("/")
except OSError:
    DEV_MODE = False

usb_midi.disable()
if not DEV_MODE:
    usb_cdc.disable()
    storage.disable_usb_drive()

# Order matters: code.py finds the devices by position in usb_hid.devices.
# boot_device must be 0: BIOS boot protocol allows a single device only.
usb_hid.enable((usb_hid.Device.KEYBOARD, ABS_MOUSE), boot_device=0)
