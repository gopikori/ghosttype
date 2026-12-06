"""
GhostType - Wi-Fi controlled USB keyboard + mouse (Raspberry Pi Pico 2 W, CircuitPython)

REST API over plain HTTP on port 80. See README.md "API reference" for every
endpoint. Design rules of this file:

  * The web server starts even if the USB host is not ready (sleeping host,
    macOS "Allow accessory" prompt). HID is set up lazily and retried; until
    then HID endpoints answer 503 and /info shows usb_ready=false.
  * Every reply is sent in ONE packet and the connection is closed: no Nagle
    / delayed-ACK stalls. Nothing in the request path sleeps for the LED.
  * Requests may carry "id". A repeated id is not executed again; the first
    reply is returned. This makes client retries safe for /type, clicks...
  * Any error inside an action releases all keys and buttons (no stuck keys).
  * A fatal error reloads code.py instead of leaving a dead device.

Pointer model: ONE absolute pointer (see boot.py). Positions are device units
0..32767 on each axis, mapped linearly by the host onto the display the
pointer is on. GhostType remembers where it last put the pointer (abs_pos);
every pointer report (move, click, scroll) is sent AT that position, so a
click after someone moved the real mouse first jumps back to abs_pos.
"Relative" moves are exact offsets from abs_pos - no OS acceleration.
"""

import gc
import json
import microcontroller
import os
import time

import board
import digitalio
import mdns
import socketpool
import supervisor
import usb_hid
import wifi

from adafruit_hid.keyboard import Keyboard
from adafruit_hid.keyboard_layout_us import KeyboardLayoutUS
from adafruit_hid.keycode import Keycode

# Never reload because a file on CIRCUITPY changed: with the USB drive mounted
# (development mode) macOS writes metadata files at random times, and a reload
# in the middle of /type leaves a key held down. Reload on purpose instead
# (Ctrl-D on the serial console, or unplug/replug).
supervisor.runtime.autoreload = False

VERSION = "2.0.0"
FEATURES = ["type", "keypress", "combo", "key_down_up", "mouse_abs", "mouse_move_exact",
            "mouse_pos", "hscroll", "drag", "batch", "idempotency", "reset", "reboot", "info", "token"]
ABS_MAX = 32767
MAX_BODY = 16384
HOSTNAME = os.getenv("MDNS_HOSTNAME") or "pico-kbd"
TOKEN = os.getenv("GHOSTTYPE_TOKEN") or ""

CORS = ("Access-Control-Allow-Origin: *\r\n"
        "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
        "Access-Control-Allow-Headers: Content-Type, X-Token\r\n")


class BadRequest(Exception):
    pass


class NotReady(Exception):
    pass


# --------------------------------------------------------------------------
# LED (non-blocking): on now, the main loop turns it off.
# Must be set up after Wi-Fi on the Pico 2 W (the LED is on the CYW43 chip).
# --------------------------------------------------------------------------
led = None
led_off_at = 0.0


def flash():
    global led_off_at
    if led is not None:
        led.value = True
        led_off_at = time.monotonic() + 0.05


def led_tick():
    global led_off_at
    if led_off_at and time.monotonic() >= led_off_at:
        led.value = False
        led_off_at = 0.0


# --------------------------------------------------------------------------
# HID: keyboard + absolute pointer (devices from boot.py)
# --------------------------------------------------------------------------
kbd = None
layout = None
ptr_dev = None
buttons = 0                      # current button mask
abs_pos = [ABS_MAX // 2, ABS_MAX // 2]  # where GhostType last put the pointer
ptr_buf = bytearray(7)
hid_error = ""

BUTTONS = {"left": 1, "right": 2, "middle": 4, "back": 8, "forward": 16}


def hid_setup():
    """Try to set up HID. Returns True when ready. Safe to call often."""
    global kbd, layout, ptr_dev, hid_error
    if kbd is not None:
        return True
    if not supervisor.runtime.usb_connected:
        hid_error = "USB host not connected"
        return False
    try:
        devs = usb_hid.devices
        if len(devs) < 2:
            hid_error = "boot.py HID devices missing (need keyboard + absolute pointer)"
            return False
        # Keyboard() sends an empty report and raises OSError if the host
        # has not configured the device yet.
        k = Keyboard(devs)
        ptr_dev = devs[1]  # order set in boot.py
        layout = KeyboardLayoutUS(k)
        kbd = k
        hid_error = ""
        print("HID ready")
        return True
    except OSError as e:
        hid_error = "USB host not ready: " + str(e)
        return False


def need_hid():
    if not hid_setup():
        raise NotReady(hid_error)


def send_ptr(wheel=0, pan=0):
    """One pointer report: buttons, absolute x/y (abs_pos), wheel, pan."""
    x, y = abs_pos
    ptr_buf[0] = buttons
    ptr_buf[1] = x & 0xFF
    ptr_buf[2] = (x >> 8) & 0x7F
    ptr_buf[3] = y & 0xFF
    ptr_buf[4] = (y >> 8) & 0x7F
    ptr_buf[5] = wheel & 0xFF
    ptr_buf[6] = pan & 0xFF
    ptr_dev.send_report(ptr_buf)


def release_all():
    """Release every key and button. Never raises."""
    global buttons
    try:
        if kbd is not None:
            kbd.release_all()
        if ptr_dev is not None:
            buttons = 0
            send_ptr()
    except Exception as e:  # noqa: BLE001 - safety path
        print("release_all:", e)


# --------------------------------------------------------------------------
# Input parsing
# --------------------------------------------------------------------------
KEY_ALIASES = {
    "CMD": "GUI", "COMMAND": "GUI", "WIN": "GUI", "WINDOWS": "GUI", "SUPER": "GUI",
    "META": "GUI", "CTRL": "CONTROL", "OPT": "ALT", "OPTION": "ALT", "ESC": "ESCAPE",
    "RETURN": "ENTER", "DEL": "DELETE", "BKSP": "BACKSPACE", "INS": "INSERT",
    "UP": "UP_ARROW", "DOWN": "DOWN_ARROW", "LEFT": "LEFT_ARROW", "RIGHT": "RIGHT_ARROW",
    "PGUP": "PAGE_UP", "PGDN": "PAGE_DOWN", "CAPSLOCK": "CAPS_LOCK",
    "0": "ZERO", "1": "ONE", "2": "TWO", "3": "THREE", "4": "FOUR", "5": "FIVE",
    "6": "SIX", "7": "SEVEN", "8": "EIGHT", "9": "NINE",
    "-": "MINUS", "=": "EQUALS", "[": "LEFT_BRACKET", "]": "RIGHT_BRACKET",
    "\\": "BACKSLASH", ";": "SEMICOLON", "'": "QUOTE", "`": "GRAVE_ACCENT",
    ",": "COMMA", ".": "PERIOD", "/": "FORWARD_SLASH", " ": "SPACE",
}


def keycode(name):
    if not isinstance(name, str) or not name:
        raise BadRequest("key name must be a non-empty string")
    n = name.strip().upper() or name
    n = KEY_ALIASES.get(n, n)
    code = getattr(Keycode, n, None)
    if not isinstance(code, int):
        raise BadRequest("Unknown key: " + name)
    return code


def keycodes(names):
    if isinstance(names, str):
        names = names.split("+") if len(names) > 1 else [names]
    if not isinstance(names, list) or not names:
        raise BadRequest("keys must be a list like [\"cmd\", \"c\"] or a string \"cmd+c\"")
    return [keycode(k) for k in names]


def button_mask(name):
    if name is None:
        return 1
    m = BUTTONS.get(str(name).lower())
    if m is None:
        raise BadRequest("Unknown button: " + str(name) + " (left, right, middle, back, forward)")
    return m


def num(v, name, lo=None, hi=None):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise BadRequest(name + " must be a number")
    v = int(v)
    if lo is not None and v < lo:
        raise BadRequest(name + " must be >= " + str(lo))
    if hi is not None and v > hi:
        raise BadRequest(name + " must be <= " + str(hi))
    return v


def check_text(text):
    if not isinstance(text, str):
        raise BadRequest("text must be a string")
    bad = []
    for ch in text:
        try:
            layout.keycodes(ch) if layout else None
        except ValueError:
            if ch not in bad:
                bad.append(ch)
    if bad:
        raise BadRequest("Cannot type with US layout: " + repr("".join(bad)) + " (nothing was typed)")


# --------------------------------------------------------------------------
# Actions (shared by the single endpoints and /batch)
# --------------------------------------------------------------------------
def act_type(text):
    need_hid()
    check_text(text)
    if text:
        layout.write(text)
        flash()
    return len(text)


def act_key(names):
    need_hid()
    codes = keycodes(names)
    kbd.send(*codes)
    flash()


def act_key_down(names):
    need_hid()
    kbd.press(*keycodes(names))


def act_key_up(names):
    need_hid()
    if names in (None, [], "", "all"):
        kbd.release_all()
    else:
        kbd.release(*keycodes(names))


def glide(x, y, steps=1, interval_ms=0):
    """Move the pointer from abs_pos to x, y (device units) in `steps` reports."""
    x = num(x, "x", 0, ABS_MAX)
    y = num(y, "y", 0, ABS_MAX)
    steps = num(steps, "steps", 1, 500)
    interval = num(interval_ms, "interval_ms", 0, 1000) / 1000
    x0, y0 = abs_pos
    for i in range(1, steps + 1):
        abs_pos[0] = x0 + (x - x0) * i // steps
        abs_pos[1] = y0 + (y - y0) * i // steps
        send_ptr()
        if interval and i < steps:
            time.sleep(interval)


def act_abs(x, y, steps=1, interval_ms=0):
    """Absolute move to x, y (0..32767 on the display the pointer is on)."""
    need_hid()
    glide(x, y, steps, interval_ms)


def act_move(dx, dy, steps=1, interval_ms=0):
    """Relative move by dx, dy DEVICE UNITS from where GhostType last put the
    pointer. Exact (no OS acceleration); clamped to the screen edge."""
    need_hid()
    dx = num(dx, "x", -ABS_MAX, ABS_MAX)
    dy = num(dy, "y", -ABS_MAX, ABS_MAX)
    glide(min(max(abs_pos[0] + dx, 0), ABS_MAX), min(max(abs_pos[1] + dy, 0), ABS_MAX), steps, interval_ms)


def act_press(button):
    global buttons
    need_hid()
    buttons |= button_mask(button)
    send_ptr()


def act_release(button=None):
    global buttons
    need_hid()
    buttons = 0 if button in (None, "all") else buttons & ~button_mask(button)
    send_ptr()


def act_click(button=None, count=1, mods=None, hold_ms=15):
    global buttons
    need_hid()
    mask = button_mask(button)
    count = num(count, "count", 1, 3)
    hold = num(hold_ms, "hold_ms", 0, 2000) / 1000
    codes = keycodes(mods) if mods else []
    if codes:
        kbd.press(*codes)
    try:
        for i in range(count):
            if i:
                time.sleep(0.06)
            buttons |= mask
            send_ptr()
            if hold:
                time.sleep(hold)
            buttons &= ~mask
            send_ptr()
    finally:
        if codes:
            kbd.release(*codes)
    flash()


def act_scroll(amount=0, pan=0):
    # One report per notch: macOS reads any non-zero wheel report as one notch.
    need_hid()
    amount = num(amount, "amount", -100, 100)
    pan = num(pan, "pan", -100, 100)
    for value, horizontal in ((amount, False), (pan, True)):
        s = 1 if value > 0 else -1
        for i in range(abs(value)):
            if i:
                time.sleep(0.01)
            if horizontal:
                send_ptr(pan=s)
            else:
                send_ptr(wheel=s)


def act_sleep(ms):
    time.sleep(num(ms, "ms", 0, 10000) / 1000)


def run_step(s):
    """Run one batch step: {"op": ..., ...}. Returns a short result."""
    op = s.get("op")
    if op == "type":
        return act_type(s.get("text", ""))
    if op == "key":
        return act_key(s.get("keys"))
    if op == "key_down":
        return act_key_down(s.get("keys"))
    if op == "key_up":
        return act_key_up(s.get("keys"))
    if op == "move":
        return act_move(s.get("x", 0), s.get("y", 0), s.get("steps", 1), s.get("interval_ms", 0))
    if op == "abs":
        return act_abs(s.get("x"), s.get("y"), s.get("steps", 1), s.get("interval_ms", 0))
    if op == "press":
        return act_press(s.get("button"))
    if op == "release":
        return act_release(s.get("button"))
    if op == "click":
        return act_click(s.get("button"), s.get("count", 1), s.get("mods"), s.get("hold_ms", 15))
    if op == "scroll":
        return act_scroll(s.get("amount", 0), s.get("pan", 0))
    if op == "sleep":
        return act_sleep(s.get("ms", 0))
    raise BadRequest("Unknown op: " + str(op))


BATCH_OPS = ("type", "key", "key_down", "key_up", "move", "abs", "press", "release",
             "click", "scroll", "sleep")


def validate_batch(steps):
    """Check the whole batch before running any step (no half-run batches)."""
    if not isinstance(steps, list) or not steps:
        raise BadRequest("steps must be a non-empty list")
    if len(steps) > 500:
        raise BadRequest("at most 500 steps per batch")
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or s.get("op") not in BATCH_OPS:
            raise BadRequest("step " + str(i) + ": op must be one of " + ", ".join(BATCH_OPS))
        try:
            if s["op"] == "type":
                check_text(s.get("text", ""))
            elif s["op"] in ("key", "key_down"):
                keycodes(s.get("keys"))
            elif s["op"] in ("press", "release", "click") and s.get("button") not in (None, "all"):
                button_mask(s.get("button"))
            elif s["op"] == "click" and s.get("mods"):
                keycodes(s.get("mods"))
            elif s["op"] == "abs":
                num(s.get("x"), "x", 0, ABS_MAX)
                num(s.get("y"), "y", 0, ABS_MAX)
        except BadRequest as e:
            raise BadRequest("step " + str(i) + ": " + str(e))


# --------------------------------------------------------------------------
# HTTP server: one request per connection, one packet per reply
# --------------------------------------------------------------------------
STATUS_TEXT = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found",
               413: "Payload Too Large", 500: "Internal Server Error", 503: "Service Unavailable"}

pending_reboot = ""  # "soft" | "hard": run after the reply is sent
recent = {}          # request id -> (status, ctype, body)
recent_order = []


def remember(rid, reply):
    if rid in recent:
        return
    recent[rid] = reply
    recent_order.append(rid)
    if len(recent_order) > 64:
        del recent[recent_order.pop(0)]


def send_all(conn, data):
    mv = memoryview(data)
    sent = 0
    while sent < len(data):
        try:
            n = conn.send(mv[sent:])
        except OSError as e:
            if e.errno == 11:  # EAGAIN
                time.sleep(0.001)
                continue
            raise
        if not n:
            raise OSError("send returned 0")
        sent += n


def reply(conn, status, body, ctype="text/plain", extra=""):
    if isinstance(body, str):
        body = body.encode()
    head = ("HTTP/1.1 " + str(status) + " " + STATUS_TEXT.get(status, "") + "\r\n"
            "Content-Type: " + ctype + "\r\nContent-Length: " + str(len(body)) + "\r\n"
            "Connection: close\r\n" + CORS + extra + "\r\n").encode()
    send_all(conn, head + body)


def jbody(obj):
    return json.dumps(obj)


req_buf = bytearray(MAX_BODY + 2048)


def read_request(conn):
    """Return (method, path, headers, body bytes) or None on a closed socket."""
    n = 0
    hdr_end = -1
    while hdr_end < 0:
        if n >= len(req_buf):
            raise BadRequest("request too large")
        got = conn.recv_into(memoryview(req_buf)[n:])
        if not got:
            return None
        n += got
        hdr_end = bytes(req_buf[:n]).find(b"\r\n\r\n")
    try:
        head = bytes(req_buf[:hdr_end]).decode()
    except UnicodeError:
        raise BadRequest("request head is not UTF-8")
    lines = head.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2:
        raise BadRequest("bad request line")
    method, path = parts[0], parts[1].split("?")[0]
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers[k.strip().lower()] = v.strip()
    try:
        length = int(headers.get("content-length", "0") or 0)
    except ValueError:
        raise BadRequest("bad Content-Length")
    if length > MAX_BODY:
        raise BadRequest("body too large (max " + str(MAX_BODY) + " bytes)")
    total = hdr_end + 4 + length
    while n < total:
        got = conn.recv_into(memoryview(req_buf)[n:total])
        if not got:
            break
        n += got
    return method, path, headers, bytes(req_buf[hdr_end + 4:min(n, total)])


def parse_json(body):
    if not body:
        return {}
    try:
        data = json.loads(body.decode())
    except ValueError:
        raise BadRequest("invalid JSON body")
    if not isinstance(data, dict):
        raise BadRequest("JSON body must be an object")
    return data


def info():
    gc.collect()
    return {
        "name": "GhostType", "version": VERSION, "hostname": HOSTNAME + ".local",
        "ip": str(wifi.radio.ipv4_address), "usb_ready": hid_setup(), "usb_error": hid_error,
        "abs_max": ABS_MAX, "pos": abs_pos, "features": FEATURES, "auth": bool(TOKEN),
        "uptime_s": int(time.monotonic()), "free_mem": gc.mem_free(),
    }


# Legacy text endpoints kept for client/ghosttype.html, keepalive.html, ghosttype.sh.
def handle(method, path, headers, body):
    """Return (status, content_type, body). Raises BadRequest / NotReady."""
    if method == "OPTIONS":
        return 200, "text/plain", ""
    if TOKEN and path not in ("/", "/status", "/info") and headers.get("x-token") != TOKEN:
        return 401, "text/plain", "Missing or wrong X-Token header"
    if method == "GET":
        if path == "/":
            return 200, "text/html", INDEX_HTML
        if path == "/status":
            ready = "ready" if hid_setup() else "not ready"
            return 200, "text/plain", "GhostType Ready - IP: " + str(wifi.radio.ipv4_address) + " - USB " + ready
        if path == "/info":
            return 200, "application/json", jbody(info())
        return 404, "text/plain", "Not found: " + path
    if method != "POST":
        return 404, "text/plain", "Not found"

    d = parse_json(body)
    if path == "/type":
        return 200, "text/plain", "OK: typed " + str(act_type(d.get("text", ""))) + " chars"
    if path == "/keypress":
        act_key([d.get("key", "")])
        return 200, "text/plain", "OK: " + str(d.get("key", "")).upper()
    if path == "/combo":
        keys = d.get("keys", [])
        act_key(keys)
        names = keys.split("+") if isinstance(keys, str) else keys
        return 200, "text/plain", "OK: combo " + "+".join(str(k).upper() for k in names)
    if path == "/key/down":
        act_key_down(d.get("keys"))
        return 200, "application/json", jbody({"ok": True})
    if path == "/key/up":
        act_key_up(d.get("keys"))
        return 200, "application/json", jbody({"ok": True})
    if path == "/mouse/move":
        x, y = d.get("x", 0), d.get("y", 0)
        act_move(x, y, d.get("steps", 1), d.get("interval_ms", 0))
        return 200, "text/plain", "OK: moved " + str(x) + "," + str(y)
    if path == "/mouse/abs":
        act_abs(d.get("x"), d.get("y"), d.get("steps", 1), d.get("interval_ms", 0))
        return 200, "application/json", jbody({"ok": True, "pos": abs_pos})
    if path == "/mouse/pos":
        return 200, "application/json", jbody({"ok": True, "pos": abs_pos})
    if path == "/mouse/click":
        act_click(d.get("button"), d.get("count", 1), d.get("mods"), d.get("hold_ms", 15))
        return 200, "text/plain", "OK: " + str(d.get("button", "left")) + " click x" + str(d.get("count", 1))
    if path == "/mouse/press":
        act_press(d.get("button"))
        return 200, "text/plain", "OK: " + str(d.get("button", "left")) + " pressed"
    if path == "/mouse/release":
        act_release(d.get("button"))
        return 200, "text/plain", "OK: released " + str(d.get("button", "all"))
    if path == "/mouse/scroll":
        act_scroll(d.get("amount", 0), d.get("pan", 0))
        return 200, "text/plain", "OK: scrolled " + str(d.get("amount", 0)) + "," + str(d.get("pan", 0))
    if path == "/mouse/drag":
        btn = d.get("button")
        button_mask(btn)  # validate before pressing
        act_press(btn)
        try:
            time.sleep(0.03)
            if "abs_x" in d:
                act_abs(d.get("abs_x"), d.get("abs_y"), d.get("steps", 20), d.get("interval_ms", 8))
            else:
                act_move(d.get("x", 0), d.get("y", 0), d.get("steps", 20), d.get("interval_ms", 8))
            time.sleep(0.03)
        finally:
            act_release(btn)
        flash()
        return 200, "text/plain", "OK: dragged"
    if path == "/batch":
        steps = d.get("steps")
        validate_batch(steps)
        done = 0
        for s in steps:
            run_step(s)
            done += 1
        flash()
        return 200, "application/json", jbody({"ok": True, "steps": done})
    if path == "/reset":
        need_hid()
        release_all()
        return 200, "application/json", jbody({"ok": True})
    if path == "/reboot":
        # Done after the reply is sent (see serve_one).
        global pending_reboot
        pending_reboot = "hard" if d.get("hard") else "soft"
        return 200, "application/json", jbody({"ok": True, "reboot": pending_reboot})
    return 404, "text/plain", "Not found: " + path


def serve_one(conn):
    conn.settimeout(3)
    try:
        req = read_request(conn)
    except BadRequest as e:
        reply(conn, 413 if "large" in str(e) else 400, "Bad request: " + str(e))
        return
    if req is None:
        return
    method, path, headers, body = req
    rid = None
    if method == "POST" and body:
        try:
            rid = json.loads(body.decode()).get("id")
        except (ValueError, AttributeError):
            rid = None
    if rid is not None and rid in recent:
        status, ctype, out = recent[rid]
        reply(conn, status, out, ctype, "X-GhostType-Replay: 1\r\n")
        return
    try:
        status, ctype, out = handle(method, path, headers, body)
    except BadRequest as e:
        status, ctype, out = 400, "text/plain", "Bad request: " + str(e)
    except NotReady as e:
        status, ctype, out = 503, "text/plain", "USB not ready: " + str(e)
    except Exception as e:  # noqa: BLE001 - one bad request must not stop the server
        # OSError here is usually the host dropping USB mid-action.
        release_all()
        status, ctype, out = 500, "text/plain", "Action failed (keys/buttons released): " + repr(e)
    if rid is not None and status < 500:
        remember(rid, (status, ctype, out))
    reply(conn, status, out, ctype)
    if pending_reboot:
        release_all()
        conn.close()
        time.sleep(0.2)
        if pending_reboot == "hard":
            microcontroller.reset()
        supervisor.reload()


# --------------------------------------------------------------------------
# Start-up
# --------------------------------------------------------------------------
try:
    with open("index.html", "r") as f:
        INDEX_HTML = f.read()
except OSError:
    INDEX_HTML = "<h1>GhostType</h1><p>index.html missing on device.</p>"


def connect_wifi():
    ssid = os.getenv("CIRCUITPY_WIFI_SSID")
    while not wifi.radio.connected:
        try:
            print("Connecting to Wi-Fi:", ssid)
            wifi.radio.connect(ssid, os.getenv("CIRCUITPY_WIFI_PASSWORD"))
        except (ConnectionError, OSError) as e:
            print("Wi-Fi failed:", e)
            time.sleep(2)
    # Radio always on: power-save drops mDNS multicast and adds ~100 ms latency.
    wifi.radio.power_management = wifi.PowerManagement.NONE


def main():
    global led
    connect_wifi()
    ip = str(wifi.radio.ipv4_address)
    print("GhostType", VERSION, "IP:", ip)
    led = digitalio.DigitalInOut(board.LED)
    led.direction = digitalio.Direction.OUTPUT
    led.value = False

    mdns_server = mdns.Server(wifi.radio)
    mdns_server.hostname = HOSTNAME
    mdns_server.advertise_service(service_type="_http", protocol="_tcp", port=80)
    print("Reachable at http://" + HOSTNAME + ".local and http://" + ip)

    pool = socketpool.SocketPool(wifi.radio)
    srv = pool.socket(pool.AF_INET, pool.SOCK_STREAM)
    try:
        srv.setsockopt(pool.SOL_SOCKET, pool.SO_REUSEADDR, 1)
    except (AttributeError, OSError):
        pass
    srv.bind(("0.0.0.0", 80))
    srv.listen(4)
    srv.setblocking(False)

    hid_setup()
    next_check = 0.0
    while True:
        led_tick()
        now = time.monotonic()
        if now >= next_check:
            next_check = now + 1.0
            if not wifi.radio.connected:
                print("Wi-Fi lost; reloading")
                supervisor.reload()
            hid_setup()
            gc.collect()  # keep the heap clean between requests (~2 ms)
        try:
            conn, _ = srv.accept()
        except OSError:
            continue
        try:
            serve_one(conn)
        except OSError as e:
            print("client error:", e)
        finally:
            conn.close()


try:
    main()
except Exception as e:  # noqa: BLE001 - last line of defence
    print("Fatal:", repr(e), "- reloading in 2 s")
    release_all()
    time.sleep(2)
    supervisor.reload()
