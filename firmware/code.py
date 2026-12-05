"""
GhostType - Wi-Fi controlled USB keyboard + mouse emulator
Main application: REST API server for sending keystrokes and mouse input over HTTP.

Runs on Raspberry Pi Pico 2W with CircuitPython.
"""

import os
import board
import digitalio
import wifi
import socketpool
import mdns
import usb_hid
import json
import time

from adafruit_hid.keyboard import Keyboard
from adafruit_hid.keyboard_layout_us import KeyboardLayoutUS
from adafruit_hid.keycode import Keycode
from adafruit_hid.mouse import Mouse
from adafruit_httpserver import Server, Request, Response, POST

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
}

# --- USB HID keyboard setup ---
kbd = Keyboard(usb_hid.devices)
layout = KeyboardLayoutUS(kbd)

# --- USB HID mouse setup (relative pointer, 5 buttons, vertical wheel) ---
mouse = Mouse(usb_hid.devices)
MOUSE_BUTTONS = {
    "left": Mouse.LEFT_BUTTON,
    "right": Mouse.RIGHT_BUTTON,
    "middle": Mouse.MIDDLE_BUTTON,
    "back": Mouse.BACK_BUTTON,
    "forward": Mouse.FORWARD_BUTTON,
}

# --- Wi-Fi connection (must happen before LED setup on Pico 2W) ---
ssid = os.getenv("CIRCUITPY_WIFI_SSID")
print("Connecting to Wi-Fi: " + ssid)
wifi.radio.connect(ssid, os.getenv("CIRCUITPY_WIFI_PASSWORD"))
# Keep the radio always-on (set after connect, which can reset it):
# power-save mode drops multicast frames, making mDNS (pico-kbd.local)
# resolution unreliable.
wifi.radio.power_management = wifi.PowerManagement.NONE
ip = str(wifi.radio.ipv4_address)
print("Connected! IP: " + ip)

# --- Onboard LED setup (after Wi-Fi, since LED is on the CYW43439 chip) ---
led = digitalio.DigitalInOut(board.LED)
led.direction = digitalio.Direction.OUTPUT
led.value = False

LED_FLASH_DURATION = 0.05  # seconds


def flash_led():
    """Briefly flash the onboard LED to indicate a keystroke."""
    led.value = True
    time.sleep(LED_FLASH_DURATION)
    led.value = False

# --- mDNS ---
# Hostname is configurable via settings.toml (MDNS_HOSTNAME) so multiple
# keyboards can share this firmware without colliding on the network.
# Defaults to "pico-kbd" to preserve the original single-device behaviour.
hostname = os.getenv("MDNS_HOSTNAME") or "pico-kbd"
mdns_server = mdns.Server(wifi.radio)
mdns_server.hostname = hostname
mdns_server.advertise_service(service_type="_http", protocol="_tcp", port=80)
print("Reachable at: http://" + hostname + ".local")

# --- HTTP server ---
pool = socketpool.SocketPool(wifi.radio)
server = Server(pool)


def cors_response(request, body="OK", status=None):
    if status:
        return Response(request, body, headers=CORS_HEADERS, status=status)
    return Response(request, body, headers=CORS_HEADERS)


# --- Control page (served over Wi-Fi; the USB side stays keyboard + mouse only) ---
# The page lives on the Pico's flash. boot.py hides the USB drive from the
# host, but CircuitPython can still read its own files to serve them.
try:
    with open("index.html", "r") as f:
        INDEX_HTML = f.read()
except OSError:
    INDEX_HTML = "<h1>GhostType</h1><p>index.html missing on device.</p>"


@server.route("/", ["GET", "OPTIONS"])
def handle_root(request: Request):
    """Serve the browser control page. Open http://<host>/ on any device."""
    if request.method == "OPTIONS":
        return cors_response(request, "")
    return Response(request, INDEX_HTML, content_type="text/html", headers=CORS_HEADERS)


@server.route("/status", ["GET", "OPTIONS"])
def handle_status(request: Request):
    """Plain-text health check used by the control page's status line."""
    if request.method == "OPTIONS":
        return cors_response(request, "")
    return cors_response(request, "GhostType Ready - IP: " + ip)


@server.route("/type", [POST, "OPTIONS"])
def handle_type(request: Request):
    """Type a string as keyboard input."""
    if request.method == "OPTIONS":
        return cors_response(request, "")
    body = json.loads(request.body)
    text = body.get("text", "")
    if text:
        layout.write(text)
        flash_led()
    return cors_response(request, "OK: typed " + str(len(text)) + " chars")


@server.route("/keypress", [POST, "OPTIONS"])
def handle_keypress(request: Request):
    """Press a single key by name (e.g. ENTER, TAB, ESCAPE)."""
    if request.method == "OPTIONS":
        return cors_response(request, "")
    body = json.loads(request.body)
    key_name = body.get("key", "").upper()
    keycode = getattr(Keycode, key_name, None)
    if keycode is not None:
        kbd.send(keycode)
        flash_led()
        return cors_response(request, "OK: " + key_name)
    return cors_response(request, "Unknown key: " + key_name, status=(400, "Bad Request"))


@server.route("/combo", [POST, "OPTIONS"])
def handle_combo(request: Request):
    """Press a key combination (e.g. Ctrl+C, Alt+Tab)."""
    if request.method == "OPTIONS":
        return cors_response(request, "")
    body = json.loads(request.body)
    keys = body.get("keys", [])
    keycodes = []
    for k in keys:
        kc = getattr(Keycode, k.upper(), None)
        if kc is None:
            return cors_response(request, "Unknown key: " + k, status=(400, "Bad Request"))
        keycodes.append(kc)
    if keycodes:
        kbd.send(*keycodes)
        flash_led()
    return cors_response(request, "OK: combo " + "+".join(keys))


# --- Mouse API ---
# Movement is relative (HID mouse): x/y are offsets in mouse units, not
# screen pixels; OS pointer acceleration scales them. Large values are split
# into +/-127 steps by the library.

def read_body(request):
    """Parse the JSON body; an empty body means {}."""
    if not request.body:
        return {}
    body = json.loads(request.body)
    if not isinstance(body, dict):
        raise ValueError("JSON body must be an object")
    return body


def mouse_route(path):
    """Register a mouse handler: answers OPTIONS and turns bad input
    (invalid JSON, non-numeric values) into 400 instead of a dropped request."""
    def wrap(handler):
        def route(request: Request):
            if request.method == "OPTIONS":
                return cors_response(request, "")
            try:
                return handler(request)
            except (ValueError, TypeError) as e:
                return bad_request(request, "Bad request: " + str(e))
        return server.route(path, [POST, "OPTIONS"])(route)
    return wrap


def parse_button(body):
    """Return (button_mask, name) or (None, name) if the name is unknown."""
    name = str(body.get("button", "left")).lower()
    return MOUSE_BUTTONS.get(name), name


def bad_request(request, msg):
    return cors_response(request, msg, status=(400, "Bad Request"))


@mouse_route("/mouse/move")
def handle_mouse_move(request: Request):
    """Move the pointer by a relative offset: {"x": 10, "y": -5}."""
    body = read_body(request)
    x = int(body.get("x", 0))
    y = int(body.get("y", 0))
    mouse.move(x=x, y=y)
    return cors_response(request, "OK: moved " + str(x) + "," + str(y))


@mouse_route("/mouse/click")
def handle_mouse_click(request: Request):
    """Click a button: {"button": "left", "count": 2} (count 1-3)."""
    body = read_body(request)
    button, name = parse_button(body)
    if button is None:
        return bad_request(request, "Unknown button: " + name)
    count = max(1, min(3, int(body.get("count", 1))))
    for i in range(count):
        if i:
            time.sleep(0.05)  # gap so the OS sees separate clicks
        mouse.click(button)
    flash_led()
    return cors_response(request, "OK: " + name + " click x" + str(count))


@mouse_route("/mouse/press")
def handle_mouse_press(request: Request):
    """Hold a button down: {"button": "left"}."""
    button, name = parse_button(read_body(request))
    if button is None:
        return bad_request(request, "Unknown button: " + name)
    mouse.press(button)
    return cors_response(request, "OK: " + name + " pressed")


@mouse_route("/mouse/release")
def handle_mouse_release(request: Request):
    """Release one button ({"button": "left"}) or all buttons ({})."""
    body = read_body(request)
    if "button" not in body:
        mouse.release_all()
        return cors_response(request, "OK: released all")
    button, name = parse_button(body)
    if button is None:
        return bad_request(request, "Unknown button: " + name)
    mouse.release(button)
    return cors_response(request, "OK: " + name + " released")


@mouse_route("/mouse/scroll")
def handle_mouse_scroll(request: Request):
    """Scroll the wheel: {"amount": -3} (positive = up, negative = down; max 100 notches)."""
    amount = max(-100, min(100, int(read_body(request).get("amount", 0))))
    # One report per notch: macOS treats any non-zero wheel report as a
    # single notch, so a multi-notch value in one report is lost.
    step = 1 if amount > 0 else -1
    for i in range(abs(amount)):
        if i:
            time.sleep(0.01)
        mouse.move(wheel=step)
    return cors_response(request, "OK: scrolled " + str(amount))


@mouse_route("/mouse/drag")
def handle_mouse_drag(request: Request):
    """Press, move by offset, release: {"x": 100, "y": 0, "button": "left"}."""
    body = read_body(request)
    button, name = parse_button(body)
    if button is None:
        return bad_request(request, "Unknown button: " + name)
    x = int(body.get("x", 0))
    y = int(body.get("y", 0))
    mouse.press(button)
    try:
        time.sleep(0.05)
        mouse.move(x=x, y=y)
        time.sleep(0.05)
    finally:
        mouse.release(button)
    flash_led()
    return cors_response(request, "OK: dragged " + str(x) + "," + str(y) + " with " + name)


print("GhostType server starting on port 80...")
server.serve_forever(ip, port=80)
