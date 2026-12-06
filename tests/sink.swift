// sink - test window for GhostType: takes focus, covers the main screen and
// logs every keyboard / mouse / scroll event it receives as JSON lines.
//
//   swiftc -O -o /tmp/ghosttype-sink tests/sink.swift
//   /tmp/ghosttype-sink LOGFILE [SECONDS]
//
// Coordinates are global screen points with origin at the TOP-LEFT of the
// main screen (same orientation as screenshots).
import AppKit

final class KeyWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

let args = CommandLine.arguments
guard args.count >= 2 else { print("usage: sink LOGFILE [SECONDS]"); exit(2) }
let logURL = URL(fileURLWithPath: args[1])
let seconds = args.count > 2 ? Double(args[2]) ?? 60 : 60
FileManager.default.createFile(atPath: logURL.path, contents: nil)
let log = try! FileHandle(forWritingTo: logURL)

let app = NSApplication.shared
app.setActivationPolicy(.regular)
let screen = NSScreen.screens[0]
let H = screen.frame.height

func emit(_ d: [String: Any]) {
    var d = d
    d["t"] = Date().timeIntervalSince1970
    let data = try! JSONSerialization.data(withJSONObject: d)
    log.write(data)
    log.write("\n".data(using: .utf8)!)
}

func mods(_ f: NSEvent.ModifierFlags) -> [String] {
    var m: [String] = []
    if f.contains(.command) { m.append("cmd") }
    if f.contains(.shift) { m.append("shift") }
    if f.contains(.option) { m.append("alt") }
    if f.contains(.control) { m.append("ctrl") }
    return m
}

// One window per screen, so input on any display lands in the sink.
var windows: [KeyWindow] = []
for (i, scr) in NSScreen.screens.enumerated() {
    let w = KeyWindow(contentRect: scr.frame, styleMask: [.borderless], backing: .buffered, defer: false)
    w.backgroundColor = NSColor(calibratedRed: 0.1, green: 0.12, blue: 0.16, alpha: 1)
    w.level = .floating
    w.acceptsMouseMovedEvents = true
    let label = NSTextField(labelWithString: "GhostType test sink - logging input (\(Int(seconds)) s)")
    label.textColor = .white
    label.font = .systemFont(ofSize: 28)
    label.frame = NSRect(x: 40, y: scr.frame.height / 2, width: 1200, height: 40)
    w.contentView?.addSubview(label)
    w.orderFrontRegardless()
    if i == 0 { w.makeKeyAndOrderFront(nil) }
    windows.append(w)
}

// Bounding box of all screens, top-left origin (macOS maps the absolute
// pointer's 0..32767 range onto this box).
var ux0 = Double.infinity, uy0 = Double.infinity, ux1 = -Double.infinity, uy1 = -Double.infinity
for scr in NSScreen.screens {
    let f = scr.frame
    ux0 = min(ux0, Double(f.minX)); ux1 = max(ux1, Double(f.maxX))
    uy0 = min(uy0, Double(H - f.maxY)); uy1 = max(uy1, Double(H - f.minY))
}

NSEvent.addLocalMonitorForEvents(matching: .any) { e in
    let p = NSEvent.mouseLocation
    let pos = [Double(p.x), Double(H - p.y)]
    switch e.type {
    case .keyDown:
        emit(["ev": "key", "chars": e.characters ?? "", "code": Int(e.keyCode), "mods": mods(e.modifierFlags)])
        return nil  // no beep
    case .keyUp:
        return nil
    case .flagsChanged:
        emit(["ev": "flags", "mods": mods(e.modifierFlags)])
    case .leftMouseDown, .rightMouseDown, .otherMouseDown:
        emit(["ev": "down", "button": Int(e.buttonNumber), "clicks": e.clickCount, "pos": pos, "mods": mods(e.modifierFlags)])
    case .leftMouseUp, .rightMouseUp, .otherMouseUp:
        emit(["ev": "up", "button": Int(e.buttonNumber), "pos": pos])
    case .mouseMoved:
        emit(["ev": "move", "pos": pos])
    case .leftMouseDragged, .rightMouseDragged, .otherMouseDragged:
        emit(["ev": "drag", "pos": pos])
    case .scrollWheel:
        emit(["ev": "scroll", "dx": Double(e.scrollingDeltaX), "dy": Double(e.scrollingDeltaY),
              "precise": e.hasPreciseScrollingDeltas])
    default: break
    }
    return e
}

emit(["ev": "ready", "screen": [Double(screen.frame.width), Double(screen.frame.height)],
      "union": [ux0, uy0, ux1 - ux0, uy1 - uy0],
      "scale": Double(screen.backingScaleFactor), "screens": NSScreen.screens.count])
DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { app.terminate(nil) }
app.activate(ignoringOtherApps: true)
app.run()
