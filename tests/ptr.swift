// ptr - test helper: print the pointer position and screens, or warp the
// pointer (local test setup only; GhostType itself never needs this).
//   ptr            -> "x y | s0 x,y WxH | s1 ..."  (top-left origin of main screen)
//   ptr warp X Y
import AppKit
let a = CommandLine.arguments
if a.count == 4, a[1] == "warp", let x = Double(a[2]), let y = Double(a[3]) {
    CGWarpMouseCursorPosition(CGPoint(x: x, y: y))
    CGAssociateMouseAndMouseCursorPosition(1)
}
let p = CGEvent(source: nil)!.location
let H = NSScreen.screens[0].frame.height
var out = "\(p.x) \(p.y)"
for (i, s) in NSScreen.screens.enumerated() {
    let f = s.frame
    out += " | s\(i) \(f.minX),\(H - f.maxY) \(f.width)x\(f.height)"
}
print(out)
