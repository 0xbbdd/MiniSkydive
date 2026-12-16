import AppKit
import SwiftUI

/// Each display owns an independent paint store. Only an explicit Draw
/// gesture arms the full-screen window. The interactive pills live separately.
final class OverlayPanel: NSPanel {
    let displayID: CGDirectDisplayID
    let area: CGRect
    let scale: CGFloat
    let canvas: MetalInkCanvas?
    let caption: SkydiveSubtitlePlatter
    let inkToolbar: SkydiveInkToolbar
    let labels: SkydiveScreenLabelLayer
    let input: DoodleInput
    var windows: [NSWindow] { [self, caption, inkToolbar] }

    init(screen: NSScreen, displayID: CGDirectDisplayID, controller: OverlayController) {
        self.displayID = displayID
        area = CGDisplayBounds(displayID)
        scale = screen.backingScaleFactor
        let bounds = CGRect(origin: .zero, size: area.size)
        do {
            canvas = try MetalInkCanvas(size: area.size, scale: scale)
        } catch {
            canvas = nil
            NSLog("Mini-Skydive Metal canvas unavailable: %@", error.localizedDescription)
        }
        labels = SkydiveScreenLabelLayer(frame: bounds)
        caption = SkydiveSubtitlePlatter(screen: screen)
        inkToolbar = SkydiveInkToolbar(screen: screen)
        input = DoodleInput(frame: bounds)
        super.init(contentRect: screen.frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        level = .screenSaver
        sharingType = .readOnly
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        ignoresMouseEvents = true
        isReleasedWhenClosed = false
        hidesOnDeactivate = false
        animationBehavior = .none
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        setFrame(screen.frame, display: false)
        let root = NSView(frame: bounds)
        root.wantsLayer = true
        contentView = root
        if let canvas { root.addSubview(canvas) }
        root.addSubview(labels)
        let host = NSHostingView(rootView: OverlayRootView(model: controller.model, origin: area.origin, size: area.size))
        host.frame = bounds
        root.addSubview(host)
        input.canvas = canvas
        input.controller = controller
        input.isHidden = true
        root.addSubview(input)
        inkToolbar.controller = controller
    }

    func local(_ point: CGPoint) -> CGPoint { CGPoint(x: point.x - area.minX, y: point.y - area.minY) }

    func update(_ model: BuddyModel, hasInk: Bool) {
        let armed = model.drawModeActive && canvas != nil
        if !armed { canvas?.endDoodle() }
        input.isHidden = !armed
        ignoresMouseEvents = !armed
        inkToolbar.update(drawing: armed, marker: model.inkTool == .marker, color: model.inkColor, visible: armed || hasInk)
    }

    func dispose() {
        caption.dismiss(animated: false)
        canvas?.isPaused = true
        for w in windows {
            OwnWindows.set(w.windowNumber, ignoresMouseEvents: false)
            w.orderOut(nil)
            w.close()
        }
    }

    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
    override var ignoresMouseEvents: Bool {
        didSet { OwnWindows.set(windowNumber, ignoresMouseEvents: ignoresMouseEvents) }
    }
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

/// Legacy annotations and the click ripple stay above the Metal paint surface.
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

public final class OverlayController {
    public let model: BuddyModel
    public weak var floatingBar: NSWindow?
    /// When true, short `say` replies and live voice transcripts also route to the
    /// bottom Liquid-Glass subtitle platter instead of the Floating Bar reply card.
    /// Defaults to false to preserve Mini-Skydive's standard Floating Bar card UX;
    /// explicit `caption "..."` overlay commands always display on the platter.
    public var captionsEnabled = false {
        didSet {
            guard captionsEnabled != oldValue else { return }
            if captionsEnabled, let bubble = model.bubble, bubble.usesScreenCaption {
                showCaption(bubble.text, role: bubble.style == .transcript ? "transcript" : "say")
            } else if !captionsEnabled {
                panels.forEach { $0.caption.dismiss() }
            }
        }
    }
    public private(set) var visibleToCapture = false
    private var panels: [OverlayPanel] = []
    private var shortcuts: InkShortcuts?
    private var timer: Timer?
    private var observer: NSObjectProtocol?

    public init(model: BuddyModel = BuddyModel()) {
        self.model = model
    }

    public func show() {
        guard timer == nil else { return }
        rebuild()
        shortcuts = InkShortcuts(controller: self)
        let t = Timer(timeInterval: 1.0 / 60, repeats: true) { [weak self] _ in self?.step() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        observer = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.rebuild() }
    }

    public func hide() {
        if let observer { NotificationCenter.default.removeObserver(observer) }
        observer = nil
        timer?.invalidate()
        timer = nil
        shortcuts = nil
        clearInk()
        panels.forEach { $0.dispose() }
        panels.removeAll()
        OwnWindows.setTakingClicks([])
    }

    private var windows: [NSWindow] {
        panels.flatMap { $0.windows }
    }

    /// System recordings include our windows. ScreenCaptureKit excludes our
    /// process independently via its content filter.
    public func setVisibleToCapture(_ on: Bool) {
        visibleToCapture = on
        windows.forEach { $0.sharingType = .readOnly }
    }

    public var windowNumbers: [Int] { windows.map(\.windowNumber) }
    var hasMetalCanvas: Bool { panels.contains { $0.canvas != nil } }

    /// Space and Dock changes can send the same notification as a hot plug.
    /// Reuse unchanged GPU surfaces, including their persistent paint.
    private func rebuild() {
        var previous = panels
        panels = NSScreen.screens.map { screen in
            let id = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value ?? CGMainDisplayID()
            if let index = previous.firstIndex(where: {
                $0.displayID == id && $0.area == CGDisplayBounds(id) && $0.scale == screen.backingScaleFactor && $0.frame == screen.frame
            }) { return previous.remove(at: index) }
            return OverlayPanel(screen: screen, displayID: id, controller: self)
        }
        previous.forEach { $0.dispose() }
        setVisibleToCapture(visibleToCapture)
        for panel in panels where !panel.isVisible { panel.orderFrontRegardless() }
        if !panels.contains(where: { $0.canvas != nil }) { model.drawModeActive = false }
        updateTools(force: true)
        windows.forEach { OwnWindows.set($0.windowNumber, ignoresMouseEvents: $0.ignoresMouseEvents) }
    }

    private func step() {
        let now = BuddyModel.now
        model.advance(pointer: Displays.pointer, now: now)
        for panel in panels {
            panel.canvas?.expire(at: now)
            panel.labels.expire(at: now)
            if panel.caption.hasCaption {
                panel.caption.position(in: panel.screen?.visibleFrame ?? panel.frame, avoiding: barFrame)
            }
        }
        updateTools()
    }

    private var barFrame: CGRect? {
        guard let floatingBar, floatingBar.isVisible else { return nil }
        return floatingBar.frame
    }

    private var preferredPanel: OverlayPanel? {
        let screen = floatingBar?.screen ?? NSScreen.main
        return panels.first { $0.screen == screen } ?? panels.first
    }

    private func updateTools(force: Bool = false) {
        var anyInk = false
        for panel in panels {
            let ink = panel.canvas?.hasInk == true || panel.labels.hasLabels ||
                model.ink.contains(where: { $0.rect.intersects(panel.area) })
            anyInk = anyInk || ink
            let shouldShow = ink || (model.drawModeActive && panel.canvas != nil)
            if force || shouldShow != panel.inkToolbar.isVisible {
                panel.update(model, hasInk: ink)
            }
        }
        if model.hasVisibleInk != anyInk { model.hasVisibleInk = anyInk }
    }

    var handlesEscape: Bool {
        model.drawModeActive || model.hasVisibleInk || panels.contains { $0.caption.hasCaption }
    }

    /// The listen-only tap must still see keyboard events and user actions
    /// outside the canvas, including clicks on the Floating Bar.
    func receivesDrawingInput(at point: CGPoint) -> Bool {
        guard model.drawModeActive else { return false }
        if let barFrame {
            let cocoa = CGPoint(x: point.x, y: CGDisplayBounds(CGMainDisplayID()).height - point.y)
            if barFrame.contains(cocoa) { return false }
        }
        return panels.contains { !$0.ignoresMouseEvents && $0.area.contains(point) }
    }

    public func setDrawMode(_ active: Bool, tool: InkTool? = nil, color: String? = nil) {
        if let tool { model.inkTool = tool }
        if let color { model.inkColor = color.lowercased() }
        guard !active || panels.contains(where: { $0.canvas != nil }) else {
            model.showError("Metal unavailable")
            return
        }
        if model.drawModeActive != active { model.drawModeActive = active }
        updateTools(force: true)
    }

    public func toggleDrawMode() {
        setDrawMode(!model.drawModeActive)
    }

    public func clearInk() {
        model.ink.removeAll()
        if captionsEnabled, model.bubble?.usesScreenCaption == true { model.bubble = nil }
        for panel in panels {
            panel.caption.dismiss()
            panel.canvas?.clear()
            panel.labels.clear()
        }
        setDrawMode(false)
    }

    public func showCaption(_ text: String, role: String = "caption", ttlMs: Int? = nil) {
        guard role == "caption" || captionsEnabled else { return }
        guard !text.isEmpty, role != "say" || text.count <= BuddyModel.Bubble.maxCaptionLength else {
            panels.forEach { $0.caption.dismiss() }
            return
        }
        guard let panel = preferredPanel else { return }
        for other in panels where other !== panel { other.caption.dismiss() }
        if role == "transcript" {
            panel.caption.transcript(text)
        } else {
            panel.caption.show(text: text, interval: 0.065, done: model.state == .done, append: false, ttlMs: ttlMs)
        }
        panel.caption.position(in: panel.screen?.visibleFrame ?? panel.frame, avoiding: barFrame)
        OwnWindows.set(panel.caption.windowNumber, ignoresMouseEvents: true)
    }

    public func addScreenLabel(at point: CGPoint, text: String, color: String? = nil,
                               bg: Bool = true, ttlMs: Int? = nil) {
        guard let panel = panels.first(where: { $0.area.contains(point) }), !text.isEmpty else { return }
        // Reserve the toolbar rectangle even when this is the first mark.
        if !panel.inkToolbar.isVisible { panel.update(model, hasInk: true) }
        let size = min(28, max(17, panel.area.width / 83))
        panel.labels.add(text: text, at: panel.local(point), background: bg, target: nil,
                         color: color.map { InkPalette.color($0) }, fontSize: size, ttlMs: ttlMs)
        updateTools()
    }

    public func addPenStroke(globalPoints: [CGPoint], color: String? = nil, width: Double? = nil,
                             ttlMs: Int? = nil, animated: Bool = true) {
        stroke(globalPoints, color: color ?? "coral", width: width ?? 5, ttlMs: ttlMs, animated: animated, marker: false)
    }

    public func addMarkerStroke(globalPoints: [CGPoint], color: String? = nil, width: Double? = nil,
                                ttlMs: Int? = nil, animated: Bool = true) {
        stroke(globalPoints, color: color ?? "amber", width: width ?? 36, ttlMs: ttlMs, animated: animated, marker: true)
    }

    private func stroke(_ points: [CGPoint], color: String, width: Double, ttlMs: Int?, animated: Bool, marker: Bool) {
        guard let anchor = points.first, let panel = panels.first(where: { $0.area.contains(anchor) }) else { return }
        guard let canvas = panel.canvas else { model.showError("Metal unavailable"); return }
        let length = zip(points, points.dropFirst()).reduce(CGFloat.zero) { total, pair in
            total + hypot(pair.1.x - pair.0.x, pair.1.y - pair.0.y)
        }
        let duration = animated && !Theme.Motion.reduce ? min(0.66, max(0.12, length / 1150)) : 0
        canvas.enqueue(InkStroke(points: points.map(panel.local), color: InkPalette.color(color),
                                 width: width, marker: marker, duration: duration, ttlMs: ttlMs))
        updateTools()
    }
}
