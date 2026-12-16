import AppKit
import Carbon
import MiniSkydiveClient
import MiniSkydiveCore
import SwiftUI

// Mini-Skydive: minimalist draggable Floating Bar (Skydive-style companion capsule)
// anchored cleanly above the Dock, paired with a quiet menu-bar icon.

/// Borderless, non-activating, draggable floating bar panel.
/// Clicks on Stop/Mic never steal focus from the user's active app; clicking the text field makes it key.
final class FloatingBarPanel: NSPanel {
    init() {
        super.init(
            contentRect: NSRect(x: 0, y: 0, width: 596, height: 82),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        level = .floating
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        isMovableByWindowBackground = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        sharingType = .readOnly
    }
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    let state = AppState.shared
    var statusItem: NSStatusItem?
    let barPanel = FloatingBarPanel()
    var barPositioned = false
    var windows: [String: NSWindow] = [:]
    var hotkey: Hotkey?
    var askHotkey: Hotkey?
    var drawHotkey: Hotkey?
    var labelObserver: Any?
    var drawingObserver: Any?

    func applicationDidFinishLaunching(_ n: Notification) {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.button?.image = StatusIcon.image(running: false)
        item.button?.target = self
        item.button?.action = #selector(statusItemClicked)
        item.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        item.button?.setAccessibilityLabel("Mini-Skydive")
        statusItem = item

        let root = PopoverView(
            state: state,
            buddy: state.overlay.model,
            openSettings: { [weak self] in self?.showWindow("settings") },
            openHistory: { [weak self] in self?.showWindow("history") },
            onHeightChange: { [weak self] h in self?.resizeBarBottomAnchored(height: h) }
        )
        let hc = NSHostingController(rootView: root)
        hc.sizingOptions = []
        hc.view.wantsLayer = true
        hc.view.layer?.backgroundColor = NSColor.clear.cgColor
        barPanel.contentViewController = hc
        positionBarBottomCenter(height: 82)
        barPanel.orderFrontRegardless()

        state.overlay.model.visible = state.showBuddy
        state.overlay.model.followPointer = state.followCursor
        state.overlay.floatingBar = barPanel
        state.overlay.show()
        // Keep the bar controls reachable while the full-screen canvas takes clicks.
        drawingObserver = state.overlay.model.$drawModeActive.sink { [weak self] drawing in
            self?.barPanel.level = drawing ? .init(rawValue: NSWindow.Level.screenSaver.rawValue + 1) : .floating
        }
        labelObserver = state.$label.sink { [weak self] s in
            self?.statusItem?.button?.image = StatusIcon.image(running: s != .idle)
            self?.statusItem?.button?.setAccessibilityLabel(s == .idle ? "Mini-Skydive" : "Mini-Skydive, \(s.word)")
        }

        // ⌃Space toggles 24/7 voice mute/resume; ⌥Space toggles the Mini-Skydive Floating Bar
        hotkey = Hotkey(id: 1, keyCode: UInt32(kVK_Space), modifiers: UInt32(controlKey),
                        down: { [weak self] in
                            guard let self else { return }
                            self.state.setLive(!self.state.live)
                        },
                        up: {})
        askHotkey = Hotkey(id: 2, keyCode: UInt32(kVK_Space), modifiers: UInt32(optionKey),
                           down: { [weak self] in self?.toggleBar(focus: true) },
                           up: {})
        drawHotkey = Hotkey(id: 3, keyCode: UInt32(kVK_ANSI_D), modifiers: UInt32(optionKey),
                            down: { [weak self] in self?.state.toggleDrawMode() },
                            up: {})

        state.connect()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showBar(focus: true)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationWillTerminate(_ n: Notification) {
        state.session?.close()
        state.brain.stop()
    }

    // MARK: - Floating Bar Positioning & Sizing (Bottom-Anchored)

    func positionBarBottomCenter(height: CGFloat) {
        let vf = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let w: CGFloat = 596
        let h = max(82, ceil(height))
        let x = round(vf.midX - w / 2)
        let y = round(vf.minY + 14)
        barPanel.setFrame(NSRect(x: x, y: y, width: w, height: h), display: true)
        barPositioned = true
    }

    func resizeBarBottomAnchored(height: CGFloat) {
        let targetH = max(82, ceil(height))
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            if !self.barPositioned {
                self.positionBarBottomCenter(height: targetH)
                return
            }
            var f = self.barPanel.frame
            guard abs(f.height - targetH) > 1.0 else { return }
            f.size.height = targetH  // Keep f.origin.y (bottom edge) fixed so cards expand smoothly upward!
            self.barPanel.setFrame(f, display: true, animate: false)
        }
    }

    func showBar(focus: Bool) {
        if !barPositioned { positionBarBottomCenter(height: barPanel.frame.height) }
        if focus {
            NSApp.activate(ignoringOtherApps: true)
            barPanel.makeKeyAndOrderFront(nil)
        } else {
            barPanel.orderFrontRegardless()
        }
    }

    func toggleBar(focus: Bool) {
        if barPanel.isVisible && !focus {
            barPanel.orderOut(nil)
        } else if barPanel.isVisible && barPanel.isKeyWindow {
            barPanel.orderOut(nil)
        } else {
            showBar(focus: focus)
        }
    }

    // MARK: - Menu-bar icon & context menu

    @objc func statusItemClicked() {
        if let ev = NSApp.currentEvent, ev.type == .rightMouseUp {
            showContextMenu()
            return
        }
        toggleBar(focus: false)
    }

    func showContextMenu() {
        let menu = NSMenu()
        let toggle = NSMenuItem(
            title: state.live ? "Pause 24/7 Voice & Vision" : "Resume 24/7 Voice & Vision",
            action: #selector(menuToggleAssistant),
            keyEquivalent: ""
        )
        toggle.target = self
        menu.addItem(toggle)

        let barItem = NSMenuItem(
            title: barPanel.isVisible ? "Hide Floating Bar" : "Show Floating Bar",
            action: #selector(menuToggleBar),
            keyEquivalent: ""
        )
        barItem.target = self
        menu.addItem(barItem)

        let resetItem = NSMenuItem(title: "Reset Bar Position", action: #selector(menuResetBar), keyEquivalent: "")
        resetItem.target = self
        menu.addItem(resetItem)

        menu.addItem(.separator())

        let draw = NSMenuItem(title: "Toggle Screen Draw", action: #selector(menuToggleDraw), keyEquivalent: "d")
        draw.keyEquivalentModifierMask = .option
        draw.state = state.overlay.model.drawModeActive ? .on : .off
        draw.target = self
        menu.addItem(draw)
        menu.addItem(withTitle: "Clear Screen Ink", action: #selector(menuClearInk), keyEquivalent: "").target = self
        menu.addItem(.separator())

        let settingsItem = NSMenuItem(title: "Settings...", action: #selector(menuOpenSettings), keyEquivalent: ",")
        settingsItem.target = self
        menu.addItem(settingsItem)

        let historyItem = NSMenuItem(title: "History...", action: #selector(menuOpenHistory), keyEquivalent: "")
        historyItem.target = self
        menu.addItem(historyItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: "Quit Mini-Skydive", action: #selector(menuQuit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem?.menu = menu
        statusItem?.button?.performClick(nil)
        statusItem?.menu = nil
    }

    @objc func menuToggleAssistant() {
        if state.live {
            state.stop()
            state.setLive(false)
        } else {
            state.setLive(true)
        }
    }

    @objc func menuToggleBar() { toggleBar(focus: false) }
    @objc func menuToggleDraw() { state.toggleDrawMode() }
    @objc func menuClearInk() { state.clearScreenInk() }
    @objc func menuResetBar() { positionBarBottomCenter(height: barPanel.frame.height); barPanel.orderFrontRegardless() }
    @objc func menuOpenSettings() { showWindow("settings") }
    @objc func menuOpenHistory() { showWindow("history") }
    @objc func menuQuit() { NSApp.terminate(nil) }

    // MARK: - Secondary windows (Settings / History)

    func showWindow(_ name: String) {
        if let w = windows[name] {
            w.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let w = AppWindows.make(
            name, state: state,
            openSettings: { [weak self] in self?.showWindow("settings") },
            openHistory: { [weak self] in self?.showWindow("history") }
        )
        w.isReleasedWhenClosed = false
        w.center()
        windows[name] = w
        w.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}

enum AppWindows {
    static func make(_ name: String, state: AppState,
                     openSettings: @escaping () -> Void = {}, openHistory: @escaping () -> Void = {}) -> NSWindow {
        let view: AnyView
        var style: NSWindow.StyleMask = [.titled, .closable, .miniaturizable]
        var title = "Mini-Skydive"
        switch name {
        case "settings":
            view = AnyView(SettingsView(state: state))
            title = "Settings"
            style.insert(.fullSizeContentView)
        case "history":
            view = AnyView(HistoryView(state: state))
            title = "History"
            style.insert(.fullSizeContentView)
        default:
            view = AnyView(PopoverView(state: state, buddy: state.overlay.model, openSettings: openSettings, openHistory: openHistory))
            style.insert(.fullSizeContentView)
        }
        let host = NSHostingController(rootView: view)
        let w = NSWindow(contentViewController: host)
        w.styleMask = style
        w.title = title
        w.titleVisibility = .hidden
        w.titlebarAppearsTransparent = true
        return w
    }
}

/// Menu-bar icon: minimalist luminous orbital sphere + tilted memory ring (no mouse arrow).
enum StatusIcon {
    static func image(running: Bool) -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let img = NSImage(size: size, flipped: true) { _ in
            let center = NSPoint(x: 9.0, y: 9.0)
            // Outer orbital ring (tilted ellipse)
            let ring = NSBezierPath(ovalIn: NSRect(x: 2.0, y: 5.2, width: 14.0, height: 7.6))
            var xform = AffineTransform()
            xform.translate(x: center.x, y: center.y)
            xform.rotate(byDegrees: -28)
            xform.translate(x: -center.x, y: -center.y)
            ring.transform(using: xform)
            ring.lineWidth = 1.35

            // Secondary soft outer circle
            let halo = NSBezierPath(ovalIn: NSRect(x: 3.4, y: 3.4, width: 11.2, height: 11.2))
            halo.lineWidth = 1.15

            // Central AI core orb
            let core = NSBezierPath(ovalIn: NSRect(x: 6.2, y: 6.2, width: 5.6, height: 5.6))

            if running {
                NSColor(srgbRed: 0.220, green: 0.741, blue: 0.973, alpha: 0.95).setStroke()
                ring.stroke()
                NSColor(srgbRed: 0.145, green: 0.388, blue: 0.922, alpha: 0.75).setStroke()
                halo.stroke()
                NSColor(srgbRed: 0.220, green: 0.741, blue: 0.973, alpha: 1.0).setFill()
                core.fill()
            } else {
                NSColor.black.withAlphaComponent(0.85).setStroke()
                ring.stroke()
                NSColor.black.withAlphaComponent(0.55).setStroke()
                halo.stroke()
                NSColor.black.setFill()
                core.fill()
            }
            return true
        }
        img.isTemplate = !running
        return img
    }
}

/// Global hotkey with press and release, via Carbon.
final class Hotkey {
    let id: UInt32
    var ref: EventHotKeyRef?
    var handler: EventHandlerRef?
    let down: () -> Void
    let up: () -> Void

    init(id: UInt32 = 1, keyCode: UInt32, modifiers: UInt32, down: @escaping () -> Void, up: @escaping () -> Void) {
        self.id = id
        self.down = down
        self.up = up
        var types = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
                     EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
        let me = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(GetApplicationEventTarget(), { _, event, data in
            guard let data, let event else { return noErr }
            let hk = Unmanaged<Hotkey>.fromOpaque(data).takeUnretainedValue()
            var hkID = EventHotKeyID()
            let status = GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID),
                                           nil, MemoryLayout<EventHotKeyID>.size, nil, &hkID)
            guard status == noErr, hkID.id == hk.id else { return OSStatus(eventNotHandledErr) }
            if GetEventKind(event) == UInt32(kEventHotKeyPressed) { hk.down() } else { hk.up() }
            return noErr
        }, 2, &types, me, &handler)
        RegisterEventHotKey(keyCode, modifiers, EventHotKeyID(signature: OSType(0x4646_4C4C), id: id), GetApplicationEventTarget(), 0, &ref)
    }

    deinit {
        if let ref { UnregisterEventHotKey(ref) }
        if let handler { RemoveEventHandler(handler) }
    }
}

// MARK: - Entry

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
// Pure menu-bar resident utility: no floating window or Dock clutter on launch
app.setActivationPolicy(.accessory)
withExtendedLifetime(delegate) { app.run() }
