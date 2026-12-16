import AppKit
import Combine
import Foundation
import QuartzCore

/// Observable state for on-screen Metal ink, draw toolbar, and bottom captions.
public final class OverlayModel: ObservableObject {
    @Published public var drawModeActive: Bool = false
    @Published public var inkTool: InkToolKind = .pen
    @Published public var inkColor: String = "sky"
    @Published public var routeRepliesToCaptions: Bool = false
    @Published public var hasActiveInk: Bool = false

    public init() {}
}

/// Clean-room full-screen borderless overlay coordinator hosting:
/// - `MetalInkCanvas` (60 FPS Metal GPU pen/marker renderer)
/// - `SkydiveScreenLabelLayer` (screen-space callout labels)
/// - `SkydiveSubtitlePlatter` (Liquid-Glass / HUD bottom captions)
/// - `SkydiveInkToolbar` & `DoodleInput` (interactive draw mode)
public final class OverlayController {
    public let model: OverlayModel
    public var onClearRequested: (() -> Void)?

    private var canvasPanel: NSPanel?
    private var inkCanvas: MetalInkCanvas?
    private var labelLayer: SkydiveScreenLabelLayer?
    private var doodleView: DoodleInput?
    private var subtitlePlatter: SkydiveSubtitlePlatter?
    private var toolbar: SkydiveInkToolbar?
    private var shortcuts: InkShortcuts?
    private var expiryTimer: Timer?
    private var screen: NSScreen?

    public init(model: OverlayModel = OverlayModel()) {
        self.model = model
    }

    deinit {
        expiryTimer?.invalidate()
    }

    /// True when Esc should clear on-screen ink / exit draw mode.
    public var handlesEscape: Bool {
        model.drawModeActive || hasVisibleOverlay
    }

    public var hasVisibleOverlay: Bool {
        (inkCanvas?.hasInk ?? false) || (labelLayer?.hasLabels ?? false) || (subtitlePlatter?.hasCaption ?? false)
    }

    public func install(on targetScreen: NSScreen? = NSScreen.main) {
        guard canvasPanel == nil, let scr = targetScreen ?? NSScreen.screens.first else { return }
        self.screen = scr

        let frame = scr.frame
        let panel = NSPanel(
            contentRect: frame,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.level = .screenSaver
        panel.sharingType = .readOnly
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.animationBehavior = .none
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]

        let root = NSView(frame: NSRect(origin: .zero, size: frame.size))
        root.wantsLayer = true
        panel.contentView = root

        do {
            let canvas = try MetalInkCanvas(size: frame.size, scale: scr.backingScaleFactor)
            canvas.frame = root.bounds
            canvas.autoresizingMask = [.width, .height]
            root.addSubview(canvas)
            self.inkCanvas = canvas
        } catch {
            NSLog("MiniSkydive Metal canvas unavailable: %@", error.localizedDescription)
        }

        let labels = SkydiveScreenLabelLayer(frame: root.bounds)
        labels.autoresizingMask = [.width, .height]
        root.addSubview(labels)
        self.labelLayer = labels

        let doodle = DoodleInput(frame: root.bounds)
        doodle.autoresizingMask = [.width, .height]
        doodle.canvas = inkCanvas
        doodle.controller = self
        doodle.isHidden = true
        root.addSubview(doodle)
        self.doodleView = doodle

        let platter = SkydiveSubtitlePlatter(screen: scr)
        self.subtitlePlatter = platter

        let bar = SkydiveInkToolbar(screen: scr)
        bar.controller = self
        self.toolbar = bar

        self.shortcuts = InkShortcuts(controller: self)
        self.canvasPanel = panel
        panel.orderFrontRegardless()

        expiryTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            self?.tickExpiry()
        }
    }

    public func setVisibleToCapture(_ visible: Bool) {
        let mode: NSWindow.SharingType = visible ? .readOnly : .none
        canvasPanel?.sharingType = mode
        subtitlePlatter?.sharingType = mode
        toolbar?.sharingType = mode
    }

    public func toggleDrawMode() {
        setDrawMode(!model.drawModeActive)
    }

    public func setDrawMode(_ active: Bool, tool: InkToolKind? = nil, color: String? = nil) {
        if canvasPanel == nil { install() }
        if let tool { model.inkTool = tool }
        if let color { model.inkColor = color }
        model.drawModeActive = active

        canvasPanel?.ignoresMouseEvents = !active
        doodleView?.isHidden = !active
        if active {
            canvasPanel?.orderFrontRegardless()
        }
        syncToolbarVisibility()
    }

    public func clearInk() {
        inkCanvas?.clear()
        labelLayer?.clear()
        subtitlePlatter?.dismiss(animated: true)
        if model.drawModeActive {
            model.drawModeActive = false
            canvasPanel?.ignoresMouseEvents = true
            doodleView?.isHidden = true
        }
        model.hasActiveInk = false
        syncToolbarVisibility()
        onClearRequested?()
    }

    public func showCaption(_ text: String, ttlMs: Int? = nil, isTranscript: Bool = false) {
        if canvasPanel == nil { install() }
        guard let platter = subtitlePlatter, let scr = screen else { return }
        platter.position(in: scr.visibleFrame, avoiding: nil)
        if isTranscript {
            platter.transcript(text)
        } else {
            platter.show(text: text, interval: 0.025, done: true, append: false, ttlMs: ttlMs)
        }
        syncToolbarVisibility()
    }

    /// Project points from an `InkDrawInstruction` into display-local top-left AppKit coordinates.
    public static func projectPoints(
        instruction: InkDrawInstruction,
        displaySize: CGSize
    ) -> [CGPoint] {
        guard displaySize.width > 0, displaySize.height > 0 else { return [] }
        if !instruction.normPoints.isEmpty {
            return instruction.normPoints.compactMap { pair -> CGPoint? in
                guard pair.count >= 2 else { return nil }
                return CGPoint(
                    x: min(max(0, pair[0]), 1.0) * Double(displaySize.width),
                    y: min(max(0, pair[1]), 1.0) * Double(displaySize.height)
                )
            }
        }
        let fw = instruction.frameWidth > 0 ? instruction.frameWidth : Double(displaySize.width)
        let fh = instruction.frameHeight > 0 ? instruction.frameHeight : Double(displaySize.height)
        return instruction.points.compactMap { pair -> CGPoint? in
            guard pair.count >= 2 else { return nil }
            let nx = min(max(0, pair[0] / fw), 1.0)
            let ny = min(max(0, pair[1] / fh), 1.0)
            return CGPoint(x: nx * Double(displaySize.width), y: ny * Double(displaySize.height))
        }
    }

    public static func projectLabelPoint(
        instruction: InkDrawInstruction,
        displaySize: CGSize
    ) -> CGPoint? {
        guard displaySize.width > 0, displaySize.height > 0 else { return nil }
        if let nx = instruction.nx, let ny = instruction.ny {
            return CGPoint(
                x: min(max(0, nx), 1.0) * Double(displaySize.width),
                y: min(max(0, ny), 1.0) * Double(displaySize.height)
            )
        }
        if let x = instruction.x, let y = instruction.y {
            let fw = instruction.frameWidth > 0 ? instruction.frameWidth : Double(displaySize.width)
            let fh = instruction.frameHeight > 0 ? instruction.frameHeight : Double(displaySize.height)
            return CGPoint(
                x: min(max(0, x / fw), 1.0) * Double(displaySize.width),
                y: min(max(0, y / fh), 1.0) * Double(displaySize.height)
            )
        }
        return nil
    }

    public func applyInk(_ instruction: InkDrawInstruction) {
        if canvasPanel == nil { install() }
        let shape = instruction.shape.lowercased()

        if shape == "clear" {
            clearInk()
            return
        }

        if shape == "caption" {
            if let text = instruction.text, !text.isEmpty {
                showCaption(text, ttlMs: instruction.ttlMs)
            }
            return
        }

        guard let scr = screen else { return }
        let displaySize = scr.frame.size

        if shape == "label" {
            if let text = instruction.text, !text.isEmpty,
               let pt = Self.projectLabelPoint(instruction: instruction, displaySize: displaySize) {
                labelLayer?.add(
                    text: text,
                    at: pt,
                    background: instruction.bg,
                    target: pt,
                    color: InkPalette.color(instruction.color),
                    fontSize: 18,
                    ttlMs: instruction.ttlMs
                )
                model.hasActiveInk = true
                syncToolbarVisibility()
            }
            return
        }

        // pen | marker | path
        let pts = Self.projectPoints(instruction: instruction, displaySize: displaySize)
        guard pts.count >= 2 else { return }
        let isMarker = (shape == "marker")
        let strokeWidth = CGFloat(instruction.width ?? (isMarker ? 34.0 : 5.2))
        let color = InkPalette.color(instruction.color)
        let stroke = InkStroke(
            points: pts,
            color: color,
            width: strokeWidth,
            marker: isMarker,
            duration: max(0.18, min(0.85, Double(pts.count) * 0.015)),
            ttlMs: instruction.ttlMs
        )
        canvasPanel?.orderFrontRegardless()
        inkCanvas?.enqueue(stroke)
        model.hasActiveInk = true
        syncToolbarVisibility()
    }

    private func tickExpiry() {
        let now = CACurrentMediaTime()
        inkCanvas?.expire(at: now)
        labelLayer?.expire(at: now)
        let active = hasVisibleOverlay
        if model.hasActiveInk != active {
            model.hasActiveInk = active
            syncToolbarVisibility()
        }
    }

    private func syncToolbarVisibility() {
        let showBar = model.drawModeActive || (inkCanvas?.hasInk ?? false) || (labelLayer?.hasLabels ?? false)
        toolbar?.update(
            drawing: model.drawModeActive,
            marker: model.inkTool == .marker,
            color: model.inkColor,
            visible: showBar
        )
    }
}
