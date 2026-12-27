import AppKit
import Combine
import MiniSkydiveKit
import SwiftUI

/// Borderless, draggable, non-activating floating NSPanel hosting the MiniSkydive Companion Bar.
final class FloatingBarPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    init(contentRect: NSRect) {
        super.init(
            contentRect: contentRect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        level = .floating
        sharingType = .readOnly
        isOpaque = false
        backgroundColor = .clear
        hasShadow = false
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
    }
}

@MainActor
final class MiniSkydiveAppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private static let floatingBarOriginKey = "ms.floatingBarOrigin"
    private static let collapsedBarSize = NSSize(width: 596, height: 86)
    private let vm = MiniSkydiveViewModel()
    private var statusItem: NSStatusItem?
    private var statusMenu: NSMenu?
    private var floatingPanel: FloatingBarPanel?
    private var floatingBarOrigin: NSPoint?
    private var settingsWindow: NSWindow?
    private var historyWindow: NSWindow?
    private var editKeyMonitor: Any?
    private var cancellables = Set<AnyCancellable>()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        setupMainMenu()
        installEditShortcutMonitor()
        setupMenuBar()
        setupFloatingPanel()

        vm.overlay.floatingBarWindow = floatingPanel
        vm.onToggleBarRequested = { [weak self] in
            self?.toggleFloatingPanel(focus: true)
        }

        // Keep the floating bar clickable above the full-screen Metal ink canvas during drawing.
        vm.overlay.model.$drawModeActive
            .receive(on: DispatchQueue.main)
            .sink { [weak self] drawing in
                self?.floatingPanel?.level = drawing
                    ? NSWindow.Level(rawValue: NSWindow.Level.screenSaver.rawValue + 1)
                    : .floating
            }
            .store(in: &cancellables)

        // Reflect active/idle state on menu bar accessibility label
        vm.$phase
            .receive(on: DispatchQueue.main)
            .sink { [weak self] phase in
                self?.statusItem?.button?.setAccessibilityLabel(
                    phase == .idle ? "MiniSkydive" : "MiniSkydive, \(phase.displayTitle)"
                )
            }
            .store(in: &cancellables)

        NotificationCenter.default.publisher(for: NSApplication.didChangeScreenParametersNotification)
            .receive(on: DispatchQueue.main)
            .sink { [weak self] _ in self?.fitFloatingPanelToDisplays() }
            .store(in: &cancellables)

        vm.startApp()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showFloatingPanel(focus: true)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let monitor = editKeyMonitor {
            NSEvent.removeMonitor(monitor)
            editKeyMonitor = nil
        }
        vm.shutdown()
    }

    /// Standard application & Edit menu so Cmd+C / Cmd+V / Cmd+X / Cmd+A / Cmd+Z work in all windows.
    private func setupMainMenu() {
        let mainMenu = NSMenu()

        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: String(localized: "Settings…"), action: #selector(menuOpenSettings), keyEquivalent: ",")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: String(localized: "Quit MiniSkydive"), action: #selector(menuQuit), keyEquivalent: "q")
        appMenuItem.submenu = appMenu

        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: String(localized: "Edit"))
        editMenu.addItem(withTitle: String(localized: "Undo"), action: Selector(("undo:")), keyEquivalent: "z")
        let redo = NSMenuItem(title: String(localized: "Redo"), action: Selector(("redo:")), keyEquivalent: "Z")
        redo.keyEquivalentModifierMask = [.command, .shift]
        editMenu.addItem(redo)
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: String(localized: "Cut"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: String(localized: "Copy"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: String(localized: "Paste"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: String(localized: "Select All"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenuItem.submenu = editMenu

        NSApp.mainMenu = mainMenu
    }

    /// Route Cmd+V/C/X/A/Z/Q/, directly inside `.nonactivatingPanel`
    /// (where `NSApp.isActive` is false and menu-bar key equivalents would otherwise be ignored).
    private func installEditShortcutMonitor() {
        editKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            guard flags.contains(.command), !flags.contains(.control), !flags.contains(.option) else {
                return event
            }
            guard let key = event.charactersIgnoringModifiers?.lowercased() else {
                return event
            }
            if flags == [.command, .shift], key == "z" {
                if NSApp.sendAction(Selector(("redo:")), to: nil, from: nil) { return nil }
                return event
            }
            guard flags == [.command] else { return event }
            if key == "q" {
                NSApp.terminate(nil)
                return nil
            }
            if key == "," {
                self?.openSettingsWindow()
                return nil
            }
            let action: Selector?
            switch key {
            case "v": action = #selector(NSText.paste(_:))
            case "c": action = #selector(NSText.copy(_:))
            case "x": action = #selector(NSText.cut(_:))
            case "a": action = #selector(NSText.selectAll(_:))
            case "z": action = Selector(("undo:"))
            default: action = nil
            }
            if let action, NSApp.sendAction(action, to: nil, from: nil) {
                return nil
            }
            return event
        }
    }

    private func setupMenuBar() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let btn = item.button {
            if let img = loadBrandMenuIcon() {
                btn.image = img
            } else {
                btn.image = NSImage(systemSymbolName: "waveform.circle.fill", accessibilityDescription: "MiniSkydive")
            }
            btn.target = self
            btn.action = #selector(statusItemClicked(_:))
            btn.sendAction(on: [.leftMouseUp, .rightMouseUp])
            btn.setAccessibilityLabel("MiniSkydive")
        }

        let menu = NSMenu()
        menu.delegate = self
        let toggleBar = NSMenuItem(title: String(localized: "Show / Hide Floating Bar"), action: #selector(menuToggleBar), keyEquivalent: "")
        toggleBar.target = self
        menu.addItem(toggleBar)

        let toggleLive = NSMenuItem(title: String(localized: "Toggle Live Voice"), action: #selector(menuToggleLive), keyEquivalent: "")
        toggleLive.target = self
        menu.addItem(toggleLive)

        let toggleDraw = NSMenuItem(title: String(localized: "Draw on Screen"), action: #selector(menuToggleDraw), keyEquivalent: "")
        toggleDraw.target = self
        menu.addItem(toggleDraw)

        menu.addItem(.separator())

        let settingsItem = NSMenuItem(title: String(localized: "Settings & API…"), action: #selector(menuOpenSettings), keyEquivalent: ",")
        settingsItem.target = self
        menu.addItem(settingsItem)

        let historyItem = NSMenuItem(title: String(localized: "Task History…"), action: #selector(menuOpenHistory), keyEquivalent: "")
        historyItem.target = self
        menu.addItem(historyItem)

        menu.addItem(.separator())

        let quitItem = NSMenuItem(title: String(localized: "Quit MiniSkydive"), action: #selector(menuQuit), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        self.statusMenu = menu
        item.menu = menu
        self.statusItem = item
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        let shortcuts: [(Selector, String, GlobalHotkeyAction)] = [
            (#selector(menuToggleBar), String(localized: "Show / Hide Floating Bar"), .toggleBar),
            (#selector(menuToggleLive), String(localized: "Toggle Live Voice"), .toggleVoice),
            (#selector(menuToggleDraw), String(localized: "Draw on Screen"), .toggleDraw),
        ]
        for (selector, title, action) in shortcuts {
            menu.items.first { $0.action == selector }?.title = "\(title) (\(vm.shortcut(for: action).displayName))"
        }
    }

    @objc private func statusItemClicked(_ sender: NSStatusBarButton) {
        toggleFloatingPanel(focus: true)
    }

    private func loadBrandMenuIcon() -> NSImage? {
        if let url = Bundle.main.url(forResource: "BrandMark", withExtension: "png"),
           let img = NSImage(contentsOf: url) {
            img.size = NSSize(width: 18, height: 18)
            return img
        }
        return nil
    }

    private func setupFloatingPanel() {
        let size = Self.collapsedBarSize
        let saved = UserDefaults.standard.string(forKey: Self.floatingBarOriginKey).map(NSPointFromString)
        let rect = NSRect(origin: fittedOrigin(saved, size: size), size: size)
        floatingBarOrigin = rect.origin
        let panel = FloatingBarPanel(contentRect: rect)

        let contentView = FloatingCompanionView(
            vm: vm,
            openSettings: { [weak self] in self?.openSettingsWindow() },
            openHistory: { [weak self] in self?.openHistoryWindow() },
            onHeightChange: { [weak self] newHeight in
                self?.resizeFloatingPanel(toHeight: newHeight)
            },
            onMove: { [weak self] origin in self?.saveFloatingBarOrigin(origin) }
        )
        let hostView = NSHostingView(rootView: contentView)
        hostView.frame = NSRect(origin: .zero, size: rect.size)
        hostView.autoresizingMask = [.width, .height]
        hostView.wantsLayer = true
        hostView.layer?.backgroundColor = NSColor.clear.cgColor
        panel.contentView = hostView
        panel.setFrame(rect, display: true)
        self.floatingPanel = panel
        panel.orderFrontRegardless()
    }

    private func saveFloatingBarOrigin(_ origin: NSPoint) {
        let fitted = fittedOrigin(origin, size: Self.collapsedBarSize)
        floatingBarOrigin = fitted
        UserDefaults.standard.set(NSStringFromPoint(fitted), forKey: Self.floatingBarOriginKey)
        fitFloatingPanelToDisplays()
    }

    private func fittedOrigin(_ origin: NSPoint?, size: NSSize) -> NSPoint {
        let primary = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        return FloatingBarPlacement.origin(
            for: origin, size: size, primary: primary, displays: NSScreen.screens.map(\.visibleFrame),
            anchorSize: Self.collapsedBarSize
        )
    }

    private func fitFloatingPanelToDisplays() {
        guard let panel = floatingPanel else { return }
        let frame = panel.frame
        let anchor = fittedOrigin(floatingBarOrigin ?? frame.origin, size: Self.collapsedBarSize)
        floatingBarOrigin = anchor
        let origin = fittedOrigin(anchor, size: frame.size)
        if origin != frame.origin { panel.setFrameOrigin(origin) }
    }

    private func resizeFloatingPanel(toHeight targetHeight: CGFloat) {
        guard let panel = floatingPanel else { return }
        let clamped = max(82, min(680, ceil(targetHeight)))
        var frame = panel.frame
        let widthChanged = abs(frame.size.width - Self.collapsedBarSize.width) > 1
        guard widthChanged || abs(frame.size.height - clamped) > 1 else { return }
        // Let drawers grow above the saved bar position, while keeping them on-screen.
        frame.size.width = Self.collapsedBarSize.width
        frame.size.height = clamped
        frame.origin = fittedOrigin(floatingBarOrigin ?? frame.origin, size: frame.size)
        panel.setFrame(frame, display: true, animate: false)
    }

    func showFloatingPanel(focus: Bool = false) {
        guard let panel = floatingPanel else { return }
        panel.orderFrontRegardless()
        if focus {
            panel.makeKey()
        }
    }

    func toggleFloatingPanel(focus: Bool = false) {
        guard let panel = floatingPanel else { return }
        if panel.isVisible {
            panel.orderOut(nil)
        } else {
            showFloatingPanel(focus: focus)
        }
    }

    func openSettingsWindow() {
        if let win = settingsWindow {
            win.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 680, height: 500),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        win.title = String(localized: "MiniSkydive Settings")
        win.isReleasedWhenClosed = false
        win.center()
        win.contentView = NSHostingView(rootView: SettingsWindowView(vm: vm))
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        self.settingsWindow = win
    }

    func openHistoryWindow() {
        if let win = historyWindow {
            win.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
            return
        }
        let win = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 540, height: 480),
            styleMask: [.titled, .closable, .resizable],
            backing: .buffered,
            defer: false
        )
        win.title = String(localized: "MiniSkydive Task History")
        win.isReleasedWhenClosed = false
        win.center()
        win.contentView = NSHostingView(rootView: HistoryWindowView(vm: vm))
        win.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        self.historyWindow = win
    }

    @objc private func menuToggleBar() { toggleFloatingPanel(focus: true) }
    @objc private func menuToggleLive() { vm.toggleLive() }
    @objc private func menuToggleDraw() { vm.overlay.toggleDrawMode() }
    @objc private func menuOpenSettings() { openSettingsWindow() }
    @objc private func menuOpenHistory() { openHistoryWindow() }
    @objc private func menuQuit() { NSApp.terminate(nil) }
}

@main
struct MiniSkydiveEntrypoint {
    static func main() {
        let app = NSApplication.shared
        let delegate = MiniSkydiveAppDelegate()
        app.delegate = delegate
        app.run()
    }
}
