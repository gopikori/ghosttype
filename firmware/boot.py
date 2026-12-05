"""
GhostType - boot.py
Configures the Pico 2W to appear as a USB keyboard + mouse only.

WARNING: This disables the CIRCUITPY USB drive and serial console.
To regain file access, hold BOOTSEL and re-flash CircuitPython.
"""

import usb_hid
import usb_cdc
import usb_midi
import storage

# Disable USB drive, serial console, and MIDI to free endpoints
usb_cdc.disable()
usb_midi.disable()
storage.disable_usb_drive()

# Enable only the keyboard and mouse HID devices (one composite device).
# boot_device must be 0: BIOS boot protocol allows a single device only.
usb_hid.enable(
    (usb_hid.Device.KEYBOARD, usb_hid.Device.MOUSE),
    boot_device=0,
)
