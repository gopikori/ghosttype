#!/usr/bin/env -S python3 -I
"""ghosttype.py - Python client + CLI for the GhostType Pico keyboard/mouse.

Standard library only. Works as a module (`from ghosttype import GhostType`)
or as a command line tool (`ghosttype.py help`).

Safety rules built in:
  * Every request carries a unique "id". The firmware never runs the same id
    twice, so a retry after a timeout cannot type text or click twice.
  * Timeouts grow with the work (typing ~ 40 chars/s).
  * Errors from the device are raised as GhostTypeError with its message.

Coordinates (firmware 2.x: one absolute pointer, no OS acceleration):
  * Device units 0..32767 on each axis span the display the pointer is on.
  * move(dx, dy) is an exact offset in device units from where GhostType last
    put the pointer; abs(x, y) is an absolute position.
  * A Screen maps YOUR pixel space (for example a 1920x1080 capture frame)
    to device units. `calibrate` builds it from two points you observe; the
    default assumes your pixel space is exactly the target display.
"""
import json
import os
import socket
import sys
import time
import uuid

__version__ = "2.0.0"
ABS_MAX = 32767
CONFIG_DIR = os.path.expanduser(os.environ.get("GHOSTTYPE_CONFIG_DIR", "~/.config/ghosttype"))


class GhostTypeError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


class GhostType:
    def __init__(self, host=None, token=None, port=80):
        self.host = host or os.environ.get("GHOSTTYPE_HOST", "pico-kbd.local")
        self.token = token if token is not None else os.environ.get("GHOSTTYPE_TOKEN", "")
        self.port = port
        self._addr = None

    # ---------------------------------------------------------------- transport
    def _resolve(self):
        # Resolve once: mDNS lookups of *.local can take seconds or fail.
        if self._addr is None:
            self._addr = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)[0][4]
        return self._addr

    def request(self, method, path, body=None, timeout=10.0, retries=3):
        """Send one request; returns (status, text). Raises GhostTypeError on >= 400.

        Connect failures are retried. Once the request is sent it is never sent
        again by this method; with an "id" in the body even a manual retry is
        safe, because the firmware replays the first reply."""
        if body is not None:
            body = dict(body)
            body.setdefault("id", uuid.uuid4().hex[:12])
            raw = json.dumps(body).encode()
        else:
            raw = b""
        head = f"{method} {path} HTTP/1.1\r\nHost: {self.host}\r\nConnection: close\r\n"
        if self.token:
            head += f"X-Token: {self.token}\r\n"
        if raw:
            head += f"Content-Type: application/json\r\nContent-Length: {len(raw)}\r\n"
        msg = (head + "\r\n").encode() + raw  # one packet: avoids Nagle stalls

        last = None
        for attempt in range(retries):
            try:
                s = socket.create_connection(self._resolve(), timeout=5)
                break
            except OSError as e:
                last = e
                self._addr = None
                time.sleep(0.2 * (attempt + 1))
        else:
            raise GhostTypeError(0, f"cannot connect to {self.host}: {last}")
        with s:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.settimeout(timeout)
            s.sendall(msg)
            data = b""
            try:
                while True:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    data += chunk
            except socket.timeout:
                raise GhostTypeError(0, f"no reply from {self.host}{path} within {timeout}s "
                                        "(the action may still be running; retry with the same id is safe)")
        head, _, text = data.decode(errors="replace").partition("\r\n\r\n")
        try:
            status = int(head.split(" ", 2)[1])
        except (IndexError, ValueError):
            raise GhostTypeError(0, f"bad reply: {head[:80]!r}")
        if status >= 400:
            raise GhostTypeError(status, text)
        return status, text

    def post(self, path, body, timeout=10.0):
        return self.request("POST", path, body, timeout)[1]

    # ------------------------------------------------------------------- device
    def info(self):
        return json.loads(self.request("GET", "/info")[1])

    def reset(self):
        """Release every key and mouse button."""
        return self.post("/reset", {})

    def reboot(self, hard=False, wait=True, timeout=30):
        """Reload code.py (soft) or reset the chip (hard); optionally wait until it answers."""
        self.post("/reboot", {"hard": hard})
        if not wait:
            return None
        end = time.time() + timeout
        time.sleep(2)
        while time.time() < end:
            try:
                return self.info()
            except (GhostTypeError, OSError, ValueError):
                time.sleep(1)
        raise GhostTypeError(0, f"{self.host} did not come back within {timeout}s")

    # ----------------------------------------------------------------- keyboard
    def type(self, text):
        return self.post("/type", {"text": text}, timeout=5 + len(text) / 20)

    def key(self, keys):
        """One key or a combo: "enter", "cmd+space", ["ctrl", "c"]."""
        keys = keys.split("+") if isinstance(keys, str) and len(keys) > 1 else keys
        return self.post("/combo", {"keys": keys if isinstance(keys, list) else [keys]})

    def key_down(self, keys):
        return self.post("/key/down", {"keys": keys})

    def key_up(self, keys="all"):
        return self.post("/key/up", {"keys": keys})

    # -------------------------------------------------------------------- mouse
    def move(self, dx, dy, steps=1, interval_ms=0):
        """Exact relative move in device units from the last GhostType position."""
        return self.post("/mouse/move", {"x": int(dx), "y": int(dy), "steps": steps, "interval_ms": interval_ms},
                         timeout=5 + steps * (interval_ms + 5) / 1000)

    def pos(self):
        """Where GhostType last put the pointer (device units)."""
        return json.loads(self.post("/mouse/pos", {}))["pos"]

    def abs(self, x, y, steps=1, interval_ms=0):
        """Absolute move in device units 0..32767."""
        return self.post("/mouse/abs", {"x": int(x), "y": int(y), "steps": steps, "interval_ms": interval_ms},
                         timeout=5 + steps * (interval_ms + 5) / 1000)

    def click(self, button="left", count=1, mods=None):
        body = {"button": button, "count": count}
        if mods:
            body["mods"] = mods
        return self.post("/mouse/click", body)

    def press(self, button="left"):
        return self.post("/mouse/press", {"button": button})

    def release(self, button=None):
        return self.post("/mouse/release", {"button": button} if button else {})

    def scroll(self, amount=0, pan=0):
        """amount: vertical notches (+ up). pan: horizontal notches (+ right)."""
        return self.post("/mouse/scroll", {"amount": amount, "pan": pan},
                         timeout=5 + (abs(amount) + abs(pan)) * 0.02)

    def batch(self, steps, timeout=30.0):
        """Run steps in ONE request, e.g. [{"op":"abs","x":100,"y":200},{"op":"click"}].
        The firmware validates all steps before running the first one."""
        return json.loads(self.post("/batch", {"steps": steps}, timeout=timeout))


# ----------------------------------------------------------------------- screen
class Screen:
    """Maps a pixel space (e.g. a capture frame) to absolute device units.

    abs = (px - origin) * scale. Defaults assume the pixel space is exactly the
    host screen (width x height); calibrate() measures the real mapping."""

    def __init__(self, width=1920, height=1080, ax=None, bx=0.0, ay=None, by=0.0):
        self.width, self.height = width, height
        self.ax = ax if ax is not None else ABS_MAX / (width - 1)
        self.ay = ay if ay is not None else ABS_MAX / (height - 1)
        self.bx, self.by = bx, by

    def to_abs(self, px, py):
        x = round(self.ax * px + self.bx)
        y = round(self.ay * py + self.by)
        return min(max(x, 0), ABS_MAX), min(max(y, 0), ABS_MAX)

    @staticmethod
    def from_points(p1_abs, p1_px, p2_abs, p2_px, width, height):
        """Linear fit from two observed points: abs units -> where the pointer
        tip appeared in pixel space."""
        ax = (p2_abs[0] - p1_abs[0]) / (p2_px[0] - p1_px[0])
        ay = (p2_abs[1] - p1_abs[1]) / (p2_px[1] - p1_px[1])
        bx = p1_abs[0] - ax * p1_px[0]
        by = p1_abs[1] - ay * p1_px[1]
        return Screen(width, height, ax, bx, ay, by)

    def to_dict(self):
        return {"width": self.width, "height": self.height, "ax": self.ax, "bx": self.bx,
                "ay": self.ay, "by": self.by}

    @staticmethod
    def load(name="default"):
        try:
            with open(os.path.join(CONFIG_DIR, f"screen-{name}.json")) as f:
                return Screen(**json.load(f))
        except FileNotFoundError:
            return Screen()

    def save(self, name="default"):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(os.path.join(CONFIG_DIR, f"screen-{name}.json"), "w") as f:
            json.dump(self.to_dict(), f, indent=1)


# Calibration points (device units): far enough apart for precision, away from
# screen corners (hot corners) and the menu bar / taskbar.
CAL_POINTS = [(ABS_MAX // 4, ABS_MAX // 4), (ABS_MAX * 3 // 4, ABS_MAX * 3 // 4)]

HELP = """usage: ghosttype.py [--host H] [--token T] COMMAND [ARGS]

  info | status | reset | reboot [hard]
  type TEXT                    key KEYS (enter, cmd+space)
  keydown KEYS | keyup [KEYS]
  move DX DY                               exact offset, device units
  abs X Y                                  device units 0..32767
  pos                                      last position set by GhostType
  moveto PX PY                             pixel space via calibrated screen
  moveby DPX DPY                           pixel offset via calibrated screen
  click [BUTTON] [COUNT] [MODS]            e.g. click left 1 cmd+shift
  clickat PX PY [BUTTON] [COUNT]           moveto + click in one request
  dragto PX PY [BUTTON]                    press at last pos, glide, release
  press [BUTTON] | release [BUTTON]
  scroll N [PAN]
  batch JSON                               '[{"op":"key","keys":"enter"}]'
  calibrate start [W H]                    pointer to point 1; look, then:
  calibrate point1 PX PY                   pointer tip seen at PX,PY
  calibrate point2 PX PY                   saves the mapping
  calibrate show

env: GHOSTTYPE_HOST (default pico-kbd.local), GHOSTTYPE_TOKEN,
     GHOSTTYPE_SCREEN (calibration name, default "default")"""


def main(argv):
    host = token = None
    while argv and argv[0] in ("--host", "--token"):
        if argv[0] == "--host":
            host = argv[1]
        else:
            token = argv[1]
        argv = argv[2:]
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP)
        return 0
    gt = GhostType(host, token)
    name = os.environ.get("GHOSTTYPE_SCREEN", "default")
    cmd, a = argv[0], argv[1:]
    state_path = os.path.join(CONFIG_DIR, f"calibration-{name}.json")

    if cmd == "info":
        print(json.dumps(gt.info(), indent=1))
    elif cmd == "status":
        print(gt.request("GET", "/status")[1])
    elif cmd == "reset":
        print(gt.reset())
    elif cmd == "reboot":
        print(json.dumps(gt.reboot(hard=bool(a and a[0] == "hard"))))
    elif cmd == "type":
        print(gt.type(" ".join(a)))
    elif cmd == "key":
        print(gt.key(a[0] if len(a) == 1 else a))
    elif cmd == "keydown":
        print(gt.key_down(a[0].split("+")))
    elif cmd == "keyup":
        print(gt.key_up(a[0].split("+") if a else "all"))
    elif cmd == "move":
        print(gt.move(int(a[0]), int(a[1])))
    elif cmd == "pos":
        print(gt.pos())
    elif cmd == "moveby":
        sc = Screen.load(name)
        print(gt.move(round(float(a[0]) * sc.ax), round(float(a[1]) * sc.ay)))
    elif cmd == "abs":
        print(gt.abs(int(a[0]), int(a[1])))
    elif cmd == "moveto":
        x, y = Screen.load(name).to_abs(float(a[0]), float(a[1]))
        print(gt.abs(x, y))
    elif cmd == "click":
        mods = a[2].split("+") if len(a) > 2 else None
        print(gt.click(a[0] if a else "left", int(a[1]) if len(a) > 1 else 1, mods))
    elif cmd == "clickat":
        x, y = Screen.load(name).to_abs(float(a[0]), float(a[1]))
        print(gt.batch([{"op": "abs", "x": x, "y": y}, {"op": "sleep", "ms": 30},
                        {"op": "click", "button": a[2] if len(a) > 2 else "left",
                         "count": int(a[3]) if len(a) > 3 else 1}]))
    elif cmd == "dragto":
        x, y = Screen.load(name).to_abs(float(a[0]), float(a[1]))
        btn = a[2] if len(a) > 2 else "left"
        print(gt.batch([{"op": "press", "button": btn}, {"op": "sleep", "ms": 40},
                        {"op": "abs", "x": x, "y": y, "steps": 25, "interval_ms": 8},
                        {"op": "sleep", "ms": 40}, {"op": "release", "button": btn}]))
    elif cmd == "press":
        print(gt.press(a[0] if a else "left"))
    elif cmd == "release":
        print(gt.release(a[0] if a else None))
    elif cmd == "scroll":
        print(gt.scroll(int(a[0]), int(a[1]) if len(a) > 1 else 0))
    elif cmd == "batch":
        print(json.dumps(gt.batch(json.loads(a[0]))))
    elif cmd == "calibrate":
        sub = a[0] if a else "show"
        os.makedirs(CONFIG_DIR, exist_ok=True)
        if sub == "start":
            w, h = (int(a[1]), int(a[2])) if len(a) > 2 else (1920, 1080)
            json.dump({"w": w, "h": h}, open(state_path, "w"))
            gt.abs(*CAL_POINTS[0])
            print(f"pointer sent to device point {CAL_POINTS[0]}. Look at the screen and run:\n"
                  f"  calibrate point1 PX PY   (pixel position of the pointer TIP in your {w}x{h} space)")
        elif sub in ("point1", "point2"):
            st = json.load(open(state_path))
            st[sub] = [float(a[1]), float(a[2])]
            json.dump(st, open(state_path, "w"))
            if sub == "point1":
                gt.abs(*CAL_POINTS[1])
                print(f"pointer sent to device point {CAL_POINTS[1]}. Look again and run:\n"
                      f"  calibrate point2 PX PY")
            else:
                sc = Screen.from_points(CAL_POINTS[0], st["point1"], CAL_POINTS[1], st["point2"], st["w"], st["h"])
                sc.save(name)
                print("saved", json.dumps(sc.to_dict()))
                print("check: 'moveto' to a known point and look; repeat if off by more than a few px")
        else:
            print(json.dumps(Screen.load(name).to_dict()))
    else:
        print(HELP)
        return 2
    return 0


def cli():
    """Console entry point (`ghosttype` command when installed as a package)."""
    try:
        sys.exit(main(sys.argv[1:]))
    except GhostTypeError as e:
        sys.exit(f"ghosttype: {e}")


if __name__ == "__main__":
    cli()
