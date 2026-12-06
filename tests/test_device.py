#!/usr/bin/env -S python3 -I
"""End-to-end test of a GhostType board plugged into THIS Mac.

It starts the sink window (tests/sink.swift), which takes focus and logs all
input it receives, drives the board over Wi-Fi and checks the log.

  python3 tests/test_device.py --host pico-kbd-2.local [--sink /path/to/sink]

Safety: a harmless F13 probe is sent first; if the sink did not receive it
(focus elsewhere) the test stops before typing anything. Keys and buttons are
always released at the end. Do not touch the mouse/keyboard while it runs.
"""
import argparse
import json
import socket
import os
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "client"))
from ghosttype import ABS_MAX, GhostType, GhostTypeError  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


class Log:
    def __init__(self, path):
        self.path = path
        self.pos = 0

    def read_new(self, wait=0.4):
        time.sleep(wait)
        with open(self.path) as f:
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        return [json.loads(line) for line in data.splitlines() if line.strip()]


def typed(events):
    return "".join(e["chars"] for e in events if e["ev"] == "key")


def last_pos(events):
    pos = [e["pos"] for e in events if e["ev"] in ("move", "drag", "down", "up")]
    return pos[-1] if pos else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.environ.get("GHOSTTYPE_HOST", "pico-kbd.local"))
    ap.add_argument("--sink", default=None)
    ap.add_argument("--ptr", default=None, help="ptr helper (tests/ptr.swift) binary")
    ap.add_argument("--seconds", type=int, default=90)
    args = ap.parse_args()

    gt = GhostType(args.host)
    info = gt.info()
    check("info", info.get("name") == "GhostType" and info.get("usb_ready"), json.dumps(info))
    if not info.get("usb_ready"):
        return 1

    sink = args.sink or os.path.join(tempfile.gettempdir(), "ghosttype-sink")
    if not os.path.exists(sink):
        src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sink.swift")
        subprocess.run(["swiftc", "-O", "-o", sink, src], check=True)
    logf = tempfile.NamedTemporaryFile(prefix="ghosttype-sink-", suffix=".jsonl", delete=False).name
    proc = subprocess.Popen([sink, logf, str(args.seconds)])
    log = Log(logf)
    try:
        time.sleep(1.5)
        ready = [e for e in log.read_new(0) if e["ev"] == "ready"]
        if not ready:
            check("sink ready", False)
            return 1
        sw, sh = ready[0]["screen"]
        ux, uy, uw, uh = ready[0]["union"]
        print(f"sink: main screen {sw}x{sh} pt, scale {ready[0]['scale']}, screens {ready[0]['screens']}, "
              f"desktop box {ux},{uy} {uw}x{uh}")

        ptr = args.ptr or os.path.join(tempfile.gettempdir(), "ghosttype-ptr")
        if not os.path.exists(ptr):
            src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ptr.swift")
            subprocess.run(["swiftc", "-O", "-o", ptr, src], check=True)

        def where():
            x, y = subprocess.run([ptr], capture_output=True, text=True).stdout.split("|")[0].split()
            return float(x), float(y)

        def on_main():
            x, y = where()
            return 0 <= x < sw and 0 <= y < sh

        def to_abs(px, py):
            """main-screen points -> device units. macOS maps 0..32767 onto the
            display the pointer is on, so the pointer is kept on the main screen."""
            return round(px / sw * ABS_MAX), round(py / sh * ABS_MAX)

        # Local setup only: put the pointer on the main screen (abs can't change display).
        subprocess.run([ptr, "warp", str(sw / 2), str(sh / 2)], capture_output=True)
        if not on_main():
            check("pointer on main screen", False, str(where()))
            return 1

        # Focus probe: click inside the sink on the main screen, then a harmless F13.
        gt.abs(*to_abs(sw / 2, sh / 2))
        gt.click()
        gt.key("f13")
        ev = log.read_new()
        got_key = any(e["ev"] == "key" for e in ev)
        check("focus probe (F13 reached sink)", got_key)
        if not got_key:
            print("Sink is not focused; stopping before typing anything.")
            return 1

        # --- keyboard
        text = "Hello, World! 0123456789 ~`!@#$%^&*()_+-=[]{};':\",./<>?|\\"
        gt.type(text)
        got = typed(log.read_new(0.6))
        check("type ASCII", got == text, repr(got))

        try:
            gt.type("café — ok")
            check("reject non-US text", False, "no error")
        except GhostTypeError as e:
            got = typed(log.read_new())
            check("reject non-US text (400, nothing typed)", e.status == 400 and got == "", e.message)

        gt.key("shift+a")
        gt.key("3")
        gt.key("enter")
        ev = [e for e in log.read_new() if e["ev"] == "key"]
        check("combo + digit alias + enter", [e["chars"] for e in ev] == ["A", "3", "\r"], str(ev))

        gt.key_down(["shift"])
        gt.key("b")
        gt.key_up("all")
        gt.key("c")
        ev = [e for e in log.read_new() if e["ev"] == "key"]
        check("key_down/key_up hold", [e["chars"] for e in ev] == ["B", "c"], str(ev))

        # --- idempotency
        rid = uuid.uuid4().hex[:12]
        gt.post("/type", {"text": "x", "id": rid})
        st, _ = gt.request("POST", "/type", {"text": "x", "id": rid})
        got = typed(log.read_new())
        check("same id runs once", got == "x", repr(got))

        # --- batch validation (nothing runs if one step is bad)
        try:
            gt.batch([{"op": "type", "text": "should-not-appear"}, {"op": "bogus"}])
            check("batch validation", False, "no error")
        except GhostTypeError as e:
            got = typed(log.read_new())
            check("batch validation (400, nothing ran)", e.status == 400 and got == "", e.message)

        # --- absolute pointer mapping (targets on the main screen)
        for fx, fy in ((0.25, 0.25), (0.75, 0.75), (0.5, 0.1)):
            want = [fx * sw, fy * sh]
            gt.abs(*to_abs(*want))
            p = last_pos(log.read_new(0.3))
            ok = p is not None and abs(p[0] - want[0]) <= 3 and abs(p[1] - want[1]) <= 3
            check(f"abs -> main screen {fx:.2f},{fy:.2f}", ok, f"got {p}, want {want}")

        # --- exact relative move (device units, no OS acceleration)
        gt.abs(*to_abs(sw / 2, sh / 2))
        p0 = last_pos(log.read_new(0.3))
        gt.move(1000, -500)
        p1 = last_pos(log.read_new(0.3))
        want = [p0[0] + 1000 / ABS_MAX * sw, p0[1] - 500 / ABS_MAX * sh] if p0 else None
        check("exact relative move", p1 and want and abs(p1[0] - want[0]) <= 1 and abs(p1[1] - want[1]) <= 1,
              f"{p0} -> {p1}, want {want}")
        cx, cy = to_abs(sw / 2, sh / 2)
        check("pos endpoint", gt.pos() == [cx + 1000, cy - 500], str(gt.pos()))

        # --- clicks (only when the pointer is surely inside the sink)
        if not on_main():
            check("pointer still on main screen before clicks", False, str(where()))
            return 1
        # Pause > double-click interval between groups: the OS merges quick
        # clicks at one spot into a multi-click (click count 2, 3, ...).
        gt.click("left")
        time.sleep(0.8)
        gt.click("right")
        time.sleep(0.8)
        gt.click("left", 2)
        time.sleep(0.8)
        gt.click("left", 1, ["cmd"])
        ev = [e for e in log.read_new(0.6) if e["ev"] == "down"]
        desc = [(e["button"], e["clicks"], e["mods"]) for e in ev]
        check("clicks: left, right, double, cmd+click",
              desc == [(0, 1, []), (1, 1, []), (0, 1, []), (0, 2, []), (0, 1, ["cmd"])], str(desc))

        # --- scroll + pan
        gt.scroll(-3)
        gt.scroll(0, 2)
        ev = [e for e in log.read_new(0.6) if e["ev"] == "scroll"]
        # Sign depends on the host's "natural scrolling" setting: count only.
        down = [e for e in ev if e["dy"] != 0]
        right = [e for e in ev if e["dx"] != 0]
        check("vertical scroll", len(down) >= 3, f"{len(down)} events, dy sign {'+' if down and down[0]['dy'] > 0 else '-'}")
        check("horizontal scroll (pan)", len(right) >= 2, f"{len(right)} events")

        # --- drag with the absolute pointer (press, glide, release in one batch)
        gt.abs(*to_abs(sw * 0.25, sh * 0.5))
        log.read_new(0.2)
        ex, ey = to_abs(sw * 0.75, sh * 0.5)
        gt.batch([{"op": "press"}, {"op": "sleep", "ms": 40},
                  {"op": "abs", "x": ex, "y": ey, "steps": 20, "interval_ms": 8},
                  {"op": "sleep", "ms": 40}, {"op": "release"}])
        ev = log.read_new(0.5)
        drags = [e for e in ev if e["ev"] == "drag"]
        ups = [e for e in ev if e["ev"] == "up"]
        end = ups[-1]["pos"] if ups else None
        check("abs drag", len(drags) >= 5 and end and abs(end[0] - 0.75 * sw) <= 3,
              f"{len(drags)} drag events, up at {end}")

        # --- relative drag
        gt.post("/mouse/drag", {"x": -3000, "y": 0, "steps": 15, "interval_ms": 8})
        ev = log.read_new(0.5)
        ups = [e for e in ev if e["ev"] == "up"]
        check("relative drag", sum(e["ev"] == "drag" for e in ev) >= 5 and ups
              and abs(ups[-1]["pos"][0] - (0.75 * sw - 3000 / ABS_MAX * sw)) <= 2, str(ups[-1:]))

        # --- malformed request: 400, server stays up
        with socket.create_connection((args.host, 80), timeout=5) as sk:
            sk.sendall(b"POST /type HTTP/1.1\r\nHost: p\r\nContent-Length: abc\r\n\r\n")
            head = sk.recv(200).decode(errors="replace")
        alive = gt.request("GET", "/status")[0] == 200
        check("malformed request -> 400, still alive", " 400 " in head and alive, head.split("\r\n")[0])

        # --- reset releases held keys/buttons
        gt.key_down(["cmd"])
        gt.press("left")
        gt.reset()
        ev = log.read_new(0.4)
        flags = [e for e in ev if e["ev"] == "flags"]
        check("reset releases keys + buttons",
              flags and flags[-1]["mods"] == [] and any(e["ev"] == "up" for e in ev), str(ev[-3:]))

        # --- latency
        def timed(fn, n=15):
            ts = []
            for _ in range(n):
                t = time.perf_counter()
                fn()
                ts.append((time.perf_counter() - t) * 1000)
            return statistics.median(ts), max(ts)

        m1 = timed(lambda: gt.request("GET", "/status"))
        m2 = timed(lambda: gt.move(0, 0))
        m3 = timed(lambda: gt.abs(*to_abs(sw / 2, sh / 2)))
        print(f"latency ms (median/max): status {m1[0]:.0f}/{m1[1]:.0f}  move {m2[0]:.0f}/{m2[1]:.0f}  "
              f"abs {m3[0]:.0f}/{m3[1]:.0f}")
        check("latency median < 60 ms", max(m1[0], m2[0], m3[0]) < 60)

        # --- soft reboot comes back
        t = time.time()
        inf = gt.reboot()
        check("soft reboot", inf.get("usb_ready"), f"{time.time() - t:.1f}s")
    finally:
        try:
            gt.reset()
        except GhostTypeError:
            pass
        proc.terminate()
    fails = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(fails)}/{len(RESULTS)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
