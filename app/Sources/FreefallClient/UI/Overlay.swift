import AppKit
import SwiftUI

/// Transparent panel covering one screen at screen-saver level. Click-through
/// everywhere except over a pill (stop, cancel, now): `OverlayController`
/// turns mouse events on only while the pointer is over one. Never activates
/// the app. Uses `sharingType = .readOnly` so system screen recordings (QuickTime,
/// ⌘⇧5, OBS) capture ASR transcript and model reply bubbles, while ScreenCaptureKit
/// excludes this app's own windows via `excludingApplications`.
final class OverlayPanel: NSPanel {
    let displayID: CGDirectDisplayID

    init(screen: NSScreen, displayID: CGDirectDisplayID) {
        self.displayID = displayID
        super.init(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        level = .screenSaver
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        ignoresMouseEvents = true
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        becomesKeyOnlyIfNeeded = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        sharingType = .readOnly
        setFrame(screen.frame, display: false)
    }
    /// Drive mode lets clicks through this window only while it ignores mouse events.
    override var ignoresMouseEvents: Bool {
        didSet { OwnWindows.set(windowNumber, ignoresMouseEvents: ignoresMouseEvents) }
    }
    override var canBecomeKey: Bool { true }  // Return / Esc on the confirmation pill
    override var canBecomeMain: Bool { false }
}

struct PillFrameKey: PreferenceKey {
    static var defaultValue: CGRect = .null
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        let n = nextValue()
        if !n.isNull { value = n }
    }
}

/// Mini-Skydive On-Screen Visual Overlay:
/// Purely renders live click ripples and screen ink annotations directly on top of macOS apps.
/// All status, voice/text input, and replies live in the unified draggable Floating Bar so
/// overlays never collide or block the user's cursor or menu bar.
struct OverlayRootView: View {
    @ObservedObject var model: BuddyModel
    /// Quartz origin of this screen (global points, top-left).
    let origin: CGPoint
    let size: CGSize

    func local(_ p: CGPoint) -> CGPoint { CGPoint(x: p.x - origin.x, y: p.y - origin.y) }

    var body: some View {
        let pose = model.pose
        ZStack(alignment: .topLeading) {
            Color.clear
            ForEach(model.ink) { i in InkView(ink: i, origin: origin, time: pose.time) }

            // Crisp animated target ring at actual desktop click coordinate
            if let r = model.ripple {
                let rp = local(r.point)
                if CGRect(origin: .zero, size: size).insetBy(dx: -40, dy: -40).contains(rp) {
                    let k = max(0, (pose.time - r.time) / 0.55)
                    ZStack {
                        Circle()
                            .stroke(Theme.Palette.sky, lineWidth: 2.2)
                            .frame(width: 30, height: 30)
                            .scaleEffect(0.35 + 1.45 * k)
                            .opacity(max(0, 0.85 * (1 - k)))
                        Circle()
                            .fill(Theme.Palette.canopyHi)
                            .frame(width: 6, height: 6)
                            .opacity(max(0, 0.9 * (1 - k)))
                    }
                    .position(rp)
                    .allowsHitTesting(false)
                }
            }
        }
        .coordinateSpace(name: "overlay")
        .frame(width: size.width, height: size.height)
        .onAppear { model.pillRect = nil }
        .accessibilityHidden(true)
    }
}

struct InkView: View {
    let ink: BuddyModel.Ink
    let origin: CGPoint
    let time: Double

    var body: some View {
        let fade = max(0.0, min(1.0, (ink.until - time) / 0.8))
        if ink.shape == "path", ink.points.count >= 2 {
            let prog = ink.start > 0 ? max(0.06, min(1.0, (time - ink.start) / 0.24)) : 1.0
            Path { p in
                let p0 = ink.points[0]
                p.move(to: CGPoint(x: p0.x - origin.x, y: p0.y - origin.y))
                for pt in ink.points.dropFirst() {
                    p.addLine(to: CGPoint(x: pt.x - origin.x, y: pt.y - origin.y))
                }
            }
            .trimmedPath(from: 0, to: prog)
            .stroke(
                ink.color,
                style: StrokeStyle(lineWidth: ink.lineWidth, lineCap: .round, lineJoin: .round)
            )
            .shadow(color: ink.color.opacity(0.42), radius: 5, y: 1)
            .opacity(fade)
            .allowsHitTesting(false)
        } else {
            let r = ink.rect.offsetBy(dx: -origin.x, dy: -origin.y)
            Group {
                switch ink.shape {
                case "circle":
                    Circle().stroke(ink.color, lineWidth: 2.5).frame(width: r.width, height: r.height)
                case "text":
                    Text(ink.text ?? "").font(Theme.Typography.headline).foregroundStyle(ink.color)
                default:
                    RoundedRectangle(cornerRadius: 6).stroke(ink.color, style: StrokeStyle(lineWidth: 2, dash: [6, 4]))
                        .frame(width: r.width, height: r.height)
                }
            }
            .position(x: r.midX, y: r.midY)
            .opacity(fade)
            .allowsHitTesting(false)
        }
    }
}

/// Owns the overlay windows and steps the model at 60 Hz.
public final class OverlayController {
    public let model: BuddyModel
    var panels: [OverlayPanel] = []
    var timer: Timer?
    var observer: NSObjectProtocol?

    public init(model: BuddyModel = BuddyModel()) {
        self.model = model
    }

    public func show() {
        rebuild()
        timer?.invalidate()
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in self?.step() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        if observer == nil {
            observer = NotificationCenter.default.addObserver(
                forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
            ) { [weak self] _ in self?.rebuild() }
        }
    }

    public func hide() {
        timer?.invalidate()
        timer = nil
        panels.forEach { $0.orderOut(nil) }
        OwnWindows.setTakingClicks([])
    }

    /// Record whether the assistant's own capture includes this overlay.
    /// Keep `sharingType = .readOnly` so macOS screen recordings always show bubbles.
    public func setVisibleToCapture(_ on: Bool) {
        visibleToCapture = on
        panels.forEach { $0.sharingType = .readOnly }
    }

    /// True when the user lets the model see Freefall: then anything on the
    /// pill can reach the model through a frame.
    public private(set) var visibleToCapture = false

    /// Window numbers to exclude from capture by id (belt and braces).
    public var windowNumbers: [Int] { panels.map(\.windowNumber) }

    func rebuild() {
        for p in panels {
            p.orderOut(nil)
            OwnWindows.set(p.windowNumber, ignoresMouseEvents: false)  // the number may go to another window of ours
        }
        panels = NSScreen.screens.map { screen in
            let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? CGMainDisplayID()
            let p = OverlayPanel(screen: screen, displayID: id)
            let b = CGDisplayBounds(id)
            let host = NSHostingView(rootView: OverlayRootView(model: model, origin: b.origin, size: b.size))
            p.contentView = host
            p.orderFrontRegardless()
            OwnWindows.set(p.windowNumber, ignoresMouseEvents: p.ignoresMouseEvents)
            return p
        }
    }

    func step() {
        let pointer = Displays.pointer
        model.advance(pointer: pointer)
        // Clicks pass through except over a pill.
        let pill = model.pillRect?.insetBy(dx: -2, dy: -2)
        // The pill takes clicks once the pointer reaches it, so drive mode
        // treats it as a window on top even while the panel lets clicks through.
        OwnWindows.setTakingClicks(pill.map { [$0] } ?? [])
        let overPill = pill?.contains(pointer) ?? false
        for p in panels where p.ignoresMouseEvents == overPill {
            p.ignoresMouseEvents = !overPill
        }
    }
}
