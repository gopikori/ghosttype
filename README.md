# GhostType

**Wi-Fi controlled USB keyboard and mouse on a Raspberry Pi Pico 2 W.**

Plug the Pico into any computer: it appears as a standard USB keyboard and an
absolute pointer (like a KVM or a VM tablet). Send keystrokes, clicks, drags
and scrolls to it from another machine with simple REST calls. The target
computer needs **no software**.

```
  Controller (you / an agent)          Target computer
       |                                     |
       | Wi-Fi, HTTP :80 (REST)              | USB
       v                                     v
    +-------------------------------------------+
    |   Raspberry Pi Pico 2 W running GhostType  |
    |   USB: keyboard + absolute pointer         |
    +-------------------------------------------+
```

Version 2.0 adds: exact absolute pointer (no OS acceleration), drag, horizontal
scroll, key down/up, batches, safe retries, `/info`, `/reset`, `/reboot`, a
Python client with screen calibration, ~40 ms requests, and a self-healing
start-up. Old endpoints (`/type`, `/keypress`, `/combo`, `/mouse/*`) still work.

**Contents:** [Hardware](#hardware) · [Install](#install) · [Pointer model](#pointer-model) ·
[API reference](#api-reference) · [Browser hub](#browser-hub-clienthubhtml) · [Python client](#python-client-clientghosttypepy) ·
[Guide for agents](#guide-for-ai-agents) · [Gotchas and limits](#gotchas-and-limits) ·
[Updating the firmware](#updating-the-firmware) · [Testing](#testing) · [Security](#security)

---

## Hardware

| Item | Notes |
|---|---|
| [Raspberry Pi Pico 2 W](https://www.raspberrypi.com/products/raspberry-pi-pico-2/?variant=pico-2-w) | RP2350 + 2.4 GHz Wi-Fi (CYW43439), ~$7 |
| USB cable (Micro-USB, **data** capable) | Pico to target computer |
| 2.4 GHz Wi-Fi network | Pico and controller on the same LAN |

![Raspberry Pi Pico 2W connected to a laptop](docs/images/rpi-pico2w.jpg)

## Install

1. **CircuitPython 10.x**: hold **BOOTSEL**, plug the Pico into your computer, copy
   the [CircuitPython 10.x UF2 for Pico 2 W](https://circuitpython.org/board/raspberry_pi_pico2_w/)
   to the `RP2350` drive. A `CIRCUITPY` drive appears.
2. **Library**: from the [CircuitPython 10.x bundle](https://circuitpython.org/libraries)
   copy `adafruit_hid/` to `CIRCUITPY/lib/`. (`adafruit_httpserver` is no longer used.)
3. **Settings**: `cp firmware/settings.toml.example /Volumes/CIRCUITPY/settings.toml` and edit:
   ```toml
   CIRCUITPY_WIFI_SSID = "YourNetwork"
   CIRCUITPY_WIFI_PASSWORD = "YourPassword"
   MDNS_HOSTNAME = "pico-kbd"          # unique per board, must contain a hyphen
   # GHOSTTYPE_TOKEN = "long-random"   # optional: require X-Token header
   ```
4. **Code**: copy `firmware/code.py`, `firmware/index.html`, then `firmware/boot.py` **last**.
   Create an empty file `CIRCUITPY/ghosttype_dev` first if you want to keep the
   USB drive and serial console while testing (development mode).
5. **Unplug and replug** (boot.py only runs at power-on). Plug into the target.
   On macOS the target shows **"Allow accessory to connect?"**: click **Allow**.
6. Check: `curl http://pico-kbd.local/info` (or use the IP, see gotchas).

## Pointer model

GhostType has **one absolute pointer** and no relative mouse:

- Positions are **device units 0..32767** on each axis. The host maps them
  linearly onto **the display the pointer is currently on** (measured on macOS).
- There is **no pointer acceleration**: the same units always land on the same pixel.
- GhostType remembers where it last put the pointer (`pos`). Every pointer report
  (move, click, scroll) is sent **at that position**.
- "Relative" moves (`/mouse/move`) are exact offsets from `pos` in device units.
- To convert from screen pixels: `units = px / (width_px - 1) * 32767`. If you see
  the screen through a capture card or a scaled screenshot, calibrate once
  (`client/ghosttype.py calibrate`, see below).

Why not a relative mouse too: both would share one USB HID interface, and macOS
then either ignores the relative mouse's buttons or ends a held button on every
absolute move (drags break). CircuitPython cannot split them. Details in `firmware/boot.py`.

## API reference

Plain HTTP on port 80, JSON bodies. Every POST may include `"id": "<unique>"`:
a repeated id is **not executed again**; the first reply is returned with header
`X-GhostType-Replay: 1`. The last 64 ids are remembered.

Errors: `400` bad input (nothing was done), `401` bad/missing `X-Token`,
`503` USB host not ready (see gotchas), `500` action failed (all keys and buttons
were released). Error bodies are plain text that says what was wrong.

### Device

| Method, path | Body | Reply |
|---|---|---|
| `GET /info` | - | JSON: version, ip, hostname, `usb_ready`, `usb_error`, `pos`, `features`, free memory |
| `GET /status` | - | `GhostType Ready - IP: 192.168.1.50 - USB ready` (text) |
| `GET /` | - | browser control page |
| `POST /reset` | `{}` | release all keys and buttons |
| `POST /reboot` | `{"hard": false}` | reply, then reload `code.py` (soft, ~4 s) or reset the chip (hard, re-runs boot.py) |

### Keyboard

| Method, path | Body | Notes |
|---|---|---|
| `POST /type` | `{"text": "Hello"}` | US layout, ~50 chars/s. Text is checked first: any character the US layout cannot type gives `400` and **nothing** is typed. Newline `\n` presses Enter. |
| `POST /keypress` | `{"key": "ENTER"}` | one key (press + release) |
| `POST /combo` | `{"keys": ["cmd", "space"]}` or `{"keys": "cmd+space"}` | press all, release all |
| `POST /key/down` | `{"keys": ["shift"]}` | hold keys (for shift-click, cmd-drag, ...) |
| `POST /key/up` | `{"keys": ["shift"]}` or `{"keys": "all"}` | release |

**Key names**: Adafruit [`Keycode`](https://docs.circuitpython.org/projects/hid/en/latest/api.html#adafruit_hid.keycode.Keycode)
names (`A`..`Z`, `ENTER`, `TAB`, `ESCAPE`, `BACKSPACE`, `DELETE`, `SPACE`, `F1`..`F24`,
`UP_ARROW`, `HOME`, `PAGE_UP`, `GUI`, `CONTROL`, `ALT`, `SHIFT`, ...), case-insensitive,
plus aliases: `cmd command win super meta` → GUI, `ctrl`, `opt option` → ALT, `esc`,
`return`, `del`, `bksp`, `up down left right`, `pgup pgdn`, digits `0`..`9`, and
punctuation `- = [ ] \ ; ' ` , . /`.

### Pointer

| Method, path | Body | Notes |
|---|---|---|
| `POST /mouse/abs` | `{"x": 16383, "y": 16383, "steps": 1, "interval_ms": 0}` | absolute move; `steps > 1` glides (apps see motion) |
| `POST /mouse/move` | `{"x": 500, "y": -200, "steps": 1, "interval_ms": 0}` | exact offset from `pos` (device units), clamped to the edge |
| `POST /mouse/pos` | `{}` | `{"pos": [x, y]}` - where GhostType last put the pointer |
| `POST /mouse/click` | `{"button": "left", "count": 1, "mods": ["cmd"], "hold_ms": 15}` | at `pos`; buttons `left right middle back forward`; count 1-3 |
| `POST /mouse/press` | `{"button": "left"}` | hold |
| `POST /mouse/release` | `{"button": "left"}` or `{}` | `{}` releases all buttons |
| `POST /mouse/scroll` | `{"amount": -3, "pan": 2}` | `amount` vertical notches (+ = wheel up), `pan` horizontal (+ = right); max ±100 |
| `POST /mouse/drag` | `{"abs_x": 24000, "abs_y": 9000, "steps": 20, "interval_ms": 8}` or `{"x": -3000, "y": 0}` | press at `pos`, glide, release |

### Batch

`POST /batch` with `{"steps": [ ... ]}` runs up to 500 steps in **one request**.
All steps are validated first; if one is bad, **nothing runs** (`400 step N: ...`).

```json
{"steps": [
  {"op": "abs", "x": 8000, "y": 5000},
  {"op": "click"},
  {"op": "type", "text": "hello"},
  {"op": "key", "keys": "enter"},
  {"op": "press"}, {"op": "sleep", "ms": 40},
  {"op": "abs", "x": 20000, "y": 5000, "steps": 25, "interval_ms": 8},
  {"op": "release"}
]}
```

Ops: `type{text}` `key{keys}` `key_down{keys}` `key_up{keys}` `abs{x,y,steps,interval_ms}`
`move{x,y,steps,interval_ms}` `press{button}` `release{button}` `click{button,count,mods,hold_ms}`
`scroll{amount,pan}` `sleep{ms}` (max 10 s each).

## Browser hub (`client/hub.html`)

One page in one browser tab for all your boards. Open the file in a browser
(`file://` works, nothing to install). It talks to each board over its REST API.

![GhostType Hub: keyboard view](docs/images/hub-keyboard.png)

- **Machines** (left): one row for each board, with an online dot and a keepalive
  countdown. The first machine is `http://pico-kbd.local`. **✎ Edit** changes the
  name, host, token and colour; **Test** checks the board and the token.
  **+ Add machine** adds another board.
- **Keyboard**: type text and send it (`Ctrl+Enter`), or send a key or combo.
  The send button and the colour show which machine gets the input. Each machine
  has its own draft and the last 20 sent messages (🕘).
- **KeepAlive**: on each beat, presses `F13` (does nothing on macOS, but resets
  the idle timer) and/or moves the pointer ~15 px and back. The beat time is random
  between two limits (10 s - 5 min). **Test mode** sends `H`, so you can see it in
  a text editor. Keepalive runs for every machine at the same time, also when that
  machine is not on screen. **Start keepalive on all** starts or pauses all of them.

![GhostType Hub: keepalive view](docs/images/hub-keepalive.png)

Shortcuts: `Alt+1`…`9` switch machine, `Alt+K` keyboard, `Alt+L` keepalive.
On a phone the machines become a row of chips at the top:

![GhostType Hub on a phone](docs/images/hub-phone.png)

Notes:
- Settings are saved in the browser (`localStorage`), so they stay for that browser
  and that file location. Keepalives that were on start again after a reload.
- Keepalive runs only while the tab is open. Browsers slow down background tabs,
  so a beat can come a little late, but it is not lost.
- The token field is used only if the board has `GHOSTTYPE_TOKEN`. If a board asks
  for one, a yellow **Set token** bar shows.
- The mouse nudge returns the pointer to where **GhostType** last put it. If you
  moved the real mouse after that, the pointer jumps there (see [Pointer model](#pointer-model)).

## Python client (`client/ghosttype.py`)

Install (standard library only, Python 3.9+), pinned to a release tag:

```sh
pip install "ghosttype @ git+https://github.com/gopikori/ghosttype@v2.0.0#subdirectory=client"
# or run without installing:
uvx --from "git+https://github.com/gopikori/ghosttype@v2.0.0#subdirectory=client" ghosttype info
```

The single file `client/ghosttype.py` also works on its own (`python3 client/ghosttype.py help`).

Adds a unique `id` to every request (retries are safe),
sends each request in one packet, scales timeouts with the work, and raises
`GhostTypeError(status, message)`.

```python
from ghosttype import GhostType, Screen
gt = GhostType("192.168.1.50")            # or env GHOSTTYPE_HOST
gt.info(); gt.type("hello"); gt.key("cmd+space")
sc = Screen.load()                     # calibrated pixel -> unit mapping
gt.batch([{"op": "abs", "x": sc.to_abs(640, 360)[0], "y": sc.to_abs(640, 360)[1]}, {"op": "click"}])
```

CLI (`python3 client/ghosttype.py help`):

```
info | status | reset | reboot [hard]
type TEXT          key KEYS         keydown KEYS     keyup [KEYS]
abs X Y            move DX DY       pos
moveto PX PY       moveby DPX DPY   clickat PX PY [BUTTON] [COUNT]
dragto PX PY       click [BUTTON] [COUNT] [MODS]     press | release
scroll N [PAN]     batch JSON
calibrate start [W H] | point1 PX PY | point2 PX PY | show
```

**Calibration** (when you see the target through a capture card or scaled
screenshots). Nothing is detected automatically - you look and report:

1. `calibrate start 1920 1080` - your pixel space size; pointer goes to device point 25 %,25 %.
2. Look at the screen, find the pointer **tip**: `calibrate point1 PX PY`. Pointer goes to 75 %,75 %.
3. Look again: `calibrate point2 PX PY`. Mapping saved to `~/.config/ghosttype/screen-<name>.json`
   (`GHOSTTYPE_SCREEN` selects the name).
4. Check: `moveto` a known spot and look. Redo if off by more than 2-3 px.

## Guide for AI agents

1. **Find the right board first.** `GET /info` returns `hostname`, `version` and
   `usb_ready`. Several boards may be on one LAN: match `hostname`. Use the IP
   from `/info` afterwards (mDNS lookups can be slow or fail).
2. **`usb_ready: false`** means the target has not accepted the device (asleep,
   locked, or a macOS "Allow accessory" prompt). Keyboard/mouse calls return 503
   until it is fixed; a human may need to click Allow.
3. **Look, act, look.** GhostType is blind. After every action that matters,
   check the screen (capture card, screenshot) before the next one.
4. **Position, then click, in one batch**: `[{"op":"abs",...},{"op":"sleep","ms":30},{"op":"click"}]`.
   Never click without setting the position: if a person moved the real mouse,
   the click first jumps back to the last GhostType position.
5. **Use batches** for anything with more than 2 steps: one request is ~40 ms;
   a drag or form fill in one batch is faster and cannot be interrupted halfway.
6. **Retries are safe only with the same `id`.** The Python client handles this.
   Never re-send `/type` or a click with a new id after a timeout: it may have run.
7. **Text**: only characters on a US keyboard. Check for `400 Cannot type`. For
   other characters use the target's own input methods (e.g. paste from a file).
8. **Drags**: `press` → `sleep 40` → `abs` with `steps` 15-30 and `interval_ms` 8 →
   `sleep 40` → `release`. Apps need the intermediate motion.
9. **Separate clicks at one spot need > 0.5 s between them**, or the OS counts
   them as a double/triple click. For a double-click use `count: 2`.
10. **Something stuck?** `POST /reset` releases every key and button. `POST /reboot`
    restarts the firmware without touching the USB cable.
11. **Destructive keys**: combos like `cmd+q`, `cmd+w`, `alt+f4`, `ctrl+alt+del` act
    on whatever has focus. Confirm focus on the screen first.

## Gotchas and limits

| Topic | Detail |
|---|---|
| Multiple displays | The 0..32767 range covers **only the display the pointer is on**. GhostType cannot move the pointer to another display. Use one display or mirroring on the target. |
| Real mouse in use | Every GhostType pointer report is sent at GhostType's last position, so the pointer jumps back there. Always send a position before clicking. |
| Scroll direction | Follows the target's setting (macOS natural scrolling inverts it). Look after scrolling. One notch = one report, 10 ms apart. |
| Double-click merge | Clicks at the same spot within the OS double-click time (~0.5 s) merge into multi-clicks. |
| Keyboard layout | US only. The target must use a US (or compatible) layout, or typed characters differ. |
| Typing speed | ~50 chars/s; a 2,000 char text takes ~40 s. The client scales its timeout; split very long texts. |
| Latency | ~30-50 ms per request on a quiet LAN (median), up to ~130 ms. One request at a time; parallel clients queue. |
| mDNS | `*.local` can resolve slowly or not at all from some tools (curl). Prefer the IP from `/info`. |
| macOS approval | A new or changed USB device needs "Allow accessory to connect" on the target. Until then `usb_ready` is false. |
| Sleep / lock | A sleeping target may not accept HID; a locked screen accepts only the password field. |
| Request size | Max 16 KB body, 500 batch steps, 10 s per sleep step. |
| Not supported | Non-US characters, touch gestures, absolute pointer across displays, media keys, BIOS boot keyboard. |

## Updating the firmware

`tools/update_fs.sh` updates the files on a locked-down (production) Pico and keeps
`settings.toml`:

1. Hold **BOOTSEL** while plugging the Pico into your Mac (needs `brew install picotool`).
2. `tools/update_fs.sh --prod` (HID only) or `--dev` (also USB drive + serial console).
   It saves a full flash backup first (contains the Wi-Fi password: delete it after),
   copies `code.py`, `boot.py`, `index.html` and `lib/adafruit_hid`, and reboots.
3. `--backup` only saves the backup.

In development mode, edit files on `CIRCUITPY` directly. Auto-reload is **off**
(macOS writes metadata to the drive at random times, which would reload code.py
mid-action): apply changes with `POST /reboot` (soft) or `{"hard": true}` after
changing `boot.py`. To go to production: delete `CIRCUITPY/ghosttype_dev` and
`POST /reboot {"hard": true}`.

**Full recovery** (always works): BOOTSEL, then `picotool erase --all -f`,
reflash the CircuitPython UF2, and install again. This also erases `settings.toml`.

## Testing

`tests/test_device.py` checks a board plugged into **the Mac you run it on**:
it opens a full-screen sink window (`tests/sink.swift`) that logs every input
event, drives the board and compares. 22 checks: typing (all US symbols),
rejection of non-US text, combos, key hold, idempotent ids, batch validation,
absolute accuracy (±1 px), exact relative moves, clicks/right/double/cmd-click,
vertical and horizontal scroll, absolute and relative drags, malformed requests,
`/reset`, latency and soft reboot.

```sh
python3 tests/test_device.py --host 192.168.1.50     # do not touch mouse/keyboard (~60 s)
```

It warps the pointer to the main screen first (`tests/ptr.swift`) and stops before
typing if the sink window does not have focus.

## Security

There is **no encryption** (plain HTTP) and, unless `GHOSTTYPE_TOKEN` is set,
**no authentication**: anyone on the LAN can type on the target. The CORS header
is `*`, so a web page you visit could send requests too (set a token to block
this). `settings.toml` holds the Wi-Fi password in plain text on the board.
Use a trusted network, set a token, and unplug the board when not in use.
With a token set, `/`, `/status` and `/info` stay open, but the page the board
serves at `/` cannot send commands (it does not send the token). Use
`client/hub.html` (set the token with **✎ Edit**) or the CLI/client.

## Project structure

```
firmware/  boot.py (USB identity, dev/prod mode)  code.py (server + HID)  index.html  settings.toml.example
client/    ghosttype.py (Python client + CLI)  hub.html (browser hub: all boards in one tab)  ghosttype.sh
tools/     update_fs.sh (update a BOOTSEL board, keep settings)
tests/     test_device.py  sink.swift  ptr.swift
docs/      images, older how-to guide
```

## License

MIT - see [LICENSE](LICENSE).
