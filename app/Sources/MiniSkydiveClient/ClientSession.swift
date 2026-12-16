import AppKit
import Foundation
import MiniSkydiveCore
import SwiftUI

public struct SessionConfig {
    public var brainURL = URL(string: MiniSkydive.defaultBrainURL)!
    public var mode: InputMode = .dryRun
    public var driveConsent = false
    public var targetApp: String?
    public var capture = CaptureOptions()
    public var captureEnabled = true
    /// Without an overlay (mini-skydive-client), confirmations are answered by this policy.
    public var autoConfirm: Bool? = nil
    public var staleMs: Double = 1500
    public var flyBeforeActing = true
    /// Stop a running command when the user touches the mouse or keyboard.
    /// nil = by mode: on for drive and dry-run, off for background (the user
    /// keeps working while Mini-Skydive acts inside another app; Esc twice still
    /// stops everything).
    public var interruptOnUserInput: Bool? = nil
    public var interruptsOnInput: Bool { interruptOnUserInput ?? (mode != .background) }
    /// Live mode: play the agent's voice (brain -> client PCM). Off for mini-skydive-client.
    public var speakLive = false
    public init() {}
}

/// What the UI (or mini-skydive-client) hears about. All callbacks run on the main queue.
public struct SessionEvents {
    public var log: (String) -> Void = { _ in }
    public var connected: (SessionCreated) -> Void = { _ in }
    public var disconnected: (String) -> Void = { _ in }
    public var label: (LabelUpdated) -> Void = { _ in }
    public var task: (TaskUpdated) -> Void = { _ in }
    public var clock: (ClockReport) -> Void = { _ in }
    public var say: (String) -> Void = { _ in }
    public var error: (ErrorEvent) -> Void = { _ in }
    public var commandDone: (WireCommand, ExecOutcome) -> Void = { _, _ in }
    public var safety: (SafetyEvent, Bool) -> Void = { _, _ in }  // (event, finished)
    public var frame: (CapturedFrame) -> Void = { _ in }
    public var liveState: (LiveState) -> Void = { _ in }
    public var liveTranscript: (LiveTranscript) -> Void = { _ in }
    public var liveActivity: (LiveActivity) -> Void = { _ in }
    public var axQuery: (AXQuery, Int, Double) -> Void = { _, _, _ in }  // (query, elements, ms)
    public init() {}
}

/// The client half of PROTOCOL.md: streams frames up, runs commands down,
/// acknowledges every line, NACKs on user input, releases held input on stop.
public final class ClientSession {
    public let config: SessionConfig
    public var events = SessionEvents()
    public let clock = SessionClock()
    public let executor: Executor
    public let connection: BrainConnection
    public let overlay: OverlayController?
    public private(set) var sessionID: String?
    public private(set) var busy = false
    public private(set) var stopped = false
    var capturer: ScreenCapturer?
    var tap: UserInputTap?
    var history: FrameHistory
    var frames: [UInt32: Mapping] = [:]
    var latest: Mapping?
    private let simulation = Executor(mode: .dryRun)
    private var generation = UUID()

    func backend(for command: WireCommand) -> Executor? {
        guard !stopped else { return nil }
        if command.mode == InputMode.dryRun.rawValue { return simulation }
        guard command.mode == config.mode.rawValue,
              config.mode != .drive || config.driveConsent else { return nil }
        return executor
    }

    var queue: [WireCommand] = []
    var inFlight: WireCommand?
    let work = DispatchQueue(label: "miniskydive.exec")
    let axWork = DispatchQueue(label: "miniskydive.ax")
    public private(set) var live: LiveState?
    lazy var voice = VoicePlayer()
    var lastState: ClientState?
    var stateTimer: Timer?

    public init(config: SessionConfig, overlay: OverlayController? = nil) {
        self.config = config
        self.overlay = overlay
        executor = Executor(mode: config.mode, targetApp: config.targetApp, clock: clock)
        connection = BrainConnection(url: config.brainURL)
        history = FrameHistory(staleMs: config.staleMs)
    }

    // MARK: - Lifecycle

    public func start() {
        connection.onOpen = { [weak self] in self?.opened() }
        connection.onEvent = { [weak self] in self?.handle($0) }
        connection.onMedia = { [weak self] m in
            guard let self, m.kind == .voice, self.config.speakLive, !self.stopped else { return }
            self.voice.play(m.payload)
        }
        connection.onClose = { [weak self] why in
            self?.events.disconnected(why)
            self?.close()
        }
        // Connect only after the takeover tap is installed in drive mode.
        let t = UserInputTap(clock: clock)
        t.overlay = overlay
        let interrupts = config.interruptsOnInput
        t.agentBusy = { [weak self] in
            guard let self, interrupts else { return false }
            return self.busy || !self.executor.held.isEmpty
        }
        t.onDecision = { [weak self] d, _ in
            DispatchQueue.main.async { self?.userInput(d) }
        }
        if !t.start() {
            events.log("input tap unavailable; user takeover detection is off")
        }
        tap = t
        connection.connect()
        overlay?.model.onStop = { [weak self] in self?.userStop() }
        overlay?.model.onConfirm = { [weak self] id, ok in
            self?.send(EventType.confirmReply, ConfirmReply(confirmID: id, approved: ok))
        }
        installCrashRelease()
    }

    public func close() {
        stopped = true
        connection.onEvent = nil
        connection.onOpen = nil
        connection.onClose = nil
        halt(nack: nil)
        appObservers.forEach { NSWorkspace.shared.notificationCenter.removeObserver($0) }
        appObservers.removeAll()
        capturing = true  // no more retries
        capturer?.stop()
        tap?.stop()
        stateTimer?.invalidate()
        connection.close()
    }

    func opened() {
        let displays = Displays.all().map(Displays.info)
        let create = SessionCreate(displays: displays, mode: config.mode, inputBackend: executor.inputBackend, targetApp: config.targetApp)
        var data = (try? JSONValue.from(create)) ?? [:]
        if case .object(var o) = data {
            o["drive_consent"] = .bool(config.driveConsent)
            data = .object(o)
        }
        connection.send(Envelope(type: EventType.sessionCreate, ts: clock.now(), data: data))
        events.log("connected to brain, mode \(config.mode.rawValue)")
        // Only start ScreenCaptureKit if Screen Recording permission is already granted;
        // otherwise avoid popping up a blocking macOS TCC dialog and let the local brain capture seamlessly.
        if config.captureEnabled && ScreenCapturer.hasPermission {
            startCapture()
        } else if config.captureEnabled {
            events.log("screen capture deferred to local brain (app TCC not pre-granted)")
        }
        stateTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in self?.publishState() }
    }

    func startCapture() {
        let c = ScreenCapturer(options: configCapture(), clock: clock) { [weak self] f in
            DispatchQueue.main.async { self?.sendFrame(f) }
        }
        c.onLog = { [weak self] m in DispatchQueue.main.async { self?.events.log(m) } }
        c.onError = { [weak self] e in
            DispatchQueue.main.async {
                self?.events.log(e)
                if e.contains("target app exited") { self?.capturing = false }
            }
        }
        capturer = c
        capturing = true
        Task {
            do { try await c.start() } catch {
                await MainActor.run {
                    self.capturing = false
                    self.events.log("capture failed: \(error.localizedDescription)")
                }
            }
        }
        watchTargetApp()
    }

    /// False when target-app capture refused (app not on screen yet) or the
    /// bound process exited.
    var capturing = false
    var appObservers: [NSObjectProtocol] = []

    /// With a target app: when it launches (or relaunches) after the session
    /// started, or the user switches Space, try capture again. Each start()
    /// binds to the new process instance (pid + start time) from scratch.
    func watchTargetApp() {
        guard config.targetApp != nil, appObservers.isEmpty else { return }
        let ws = NSWorkspace.shared.notificationCenter
        let retry: (Notification) -> Void = { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                guard let self, self.connection.isOpen, !self.capturing else { return }
                self.capturer?.stop()
                self.events.log("capture: retrying target app")
                self.startCapture()
            }
        }
        appObservers = [
            ws.addObserver(forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main, using: retry),
            ws.addObserver(forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main, using: retry),
        ]
    }

    func configCapture() -> CaptureOptions {
        var o = config.capture
        if o.targetApp == nil { o.targetApp = config.targetApp }
        return o
    }

    // MARK: - Outgoing

    func send<T: Encodable>(_ type: String, _ payload: T) {
        guard let data = try? JSONValue.from(payload) else { return }
        connection.send(Envelope(type: type, session: sessionID, ts: clock.now(), data: data))
    }

    public func resumeInput() {
        stopped = false
        tap?.resetKillSwitch()
    }

    public func sendText(_ text: String) {
        resumeInput()
        send(EventType.inputTextAppend, ["text": text])
    }

    public func sendAudio(_ chunk: Data, seq: UInt32) {
        connection.send(media: MediaFrame(kind: .pcm16, ts: clock.now(), seq: seq, payload: chunk))
    }

    public func endAudio() { connection.send(Envelope(type: EventType.inputAudioEnd, session: sessionID, ts: clock.now(), data: [:])) }

    public func taskAction(_ type: String, id: String) { send(type, ["task_id": id]) }

    /// Start the always-on live session (voice + screen). Audio then goes to
    /// the live model continuously via `sendAudio`; no `endAudio` needed.
    public func startLive(provider: String? = nil) {
        stopped = false
        tap?.resetKillSwitch()
        send(EventType.liveStart, LiveStart(provider: provider))
    }

    public func stopLive() {
        send(EventType.liveStop, [String: String]())
        voice.flush()
    }

    func answerAX(_ q: AXQuery) {
        // A session with a target app answers about that target only (the
        // process the capture is bound to); the query's own `app` is ignored.
        let target = config.targetApp ?? q.app
        let bound = config.targetApp != nil ? capturer?.bound : nil
        let mapping = latest
        let t0 = Date()
        axWork.async { [weak self] in
            let app = AXSearch.app(target: target, bound: bound)
            let (name, els) = AXSearch.elements(of: app, mapping: mapping)
            let wins = AXSearch.windowRects(of: app, mapping: mapping)
            DispatchQueue.main.async {
                guard let self else { return }
                self.send(EventType.axResult, AXResult(queryID: q.query_id, app: name, elements: els, windows: wins,
                                                          frame: mapping.map { [$0.shotW, $0.shotH] }))
                self.events.axQuery(q, els.count, Date().timeIntervalSince(t0) * 1000)
            }
        }
    }

    func sendFrame(_ f: CapturedFrame) {
        guard connection.isOpen else { return }
        connection.send(media: MediaFrame(kind: .jpeg, ts: f.ts, seq: f.seq, payload: f.jpeg))
        send(EventType.mediaFrameMeta, f.meta)
        history.record(seq: f.seq, ts: f.ts, changedRect: f.changedRect)
        frames[f.seq] = f.mapping
        if frames.count > 64, let oldest = frames.keys.min() { frames[oldest] = nil }
        latest = f.mapping
        events.frame(f)
    }

    /// The frontmost app name the brain may see (it goes into the planner's
    /// context): with a target app, only the target's own name, never
    /// another app's.
    static func reportedFrontmost(name: String?, pid: pid_t?, hasTarget: Bool, targetPID: pid_t?) -> String? {
        guard hasTarget else { return name }
        guard let pid, let targetPID, pid == targetPID else { return nil }
        return name
    }

    func publishState() {
        let front = Apps.frontmost
        let p = Displays.pointer
        guard !busy else { return }
        let targetPID = config.targetApp.flatMap { t in capturer?.bound?.pid ?? ScreenCapturer.targetProcess(t)?.processIdentifier }
        let frontName = Self.reportedFrontmost(name: front?.localizedName, pid: front?.processIdentifier,
                                               hasTarget: config.targetApp != nil, targetPID: targetPID)
        let s = ClientState(held: executor.held.names, frontmostApp: frontName, pointerX: p.x.rounded(), pointerY: p.y.rounded())
        // Only on change, and the pointer only coarsely, to keep traffic low.
        var coarse = s
        coarse.pointer = .init(x: (p.x / 50).rounded() * 50, y: (p.y / 50).rounded() * 50)
        guard coarse != lastState else { return }
        lastState = coarse
        var data = (try? JSONValue.from(s)) ?? [:]
        if case .object(var o) = data {
            o["drive_consent"] = .bool(config.driveConsent)
            data = .object(o)
        }
        connection.send(Envelope(type: EventType.clientState, session: sessionID, ts: clock.now(), data: data))
    }

    // MARK: - Incoming

    func handle(_ env: Envelope) {
        switch env.type {
        case EventType.sessionCreated:
            if let c = try? env.payload(SessionCreated.self) {
                sessionID = c.session
                events.connected(c)
            }
        case EventType.labelUpdated:
            if let l = try? env.payload(LabelUpdated.self) {
                if l.label == "Paused" || l.label == "Listening" { halt(nack: nil) }
                overlay?.model.setLabel(l.label, detail: l.detail)
                events.label(l)
            }
        case EventType.commands:
            if let c = try? env.payload(CommandsEvent.self) {
                queue += c.cmds.map { var w = $0; if w.frame_seq == nil { w.frame_seq = c.frame_seq }; return w }
                pump()
            }
        case EventType.safetyStarted, EventType.safetyFinished:
            if let s = try? env.payload(SafetyEvent.self) {
                events.safety(s, env.type == EventType.safetyFinished)
                if s.outcome == "block" { overlay?.model.showError(s.reason.map { String($0.prefix(40)) } ?? "Blocked for safety") }
            }
        case EventType.confirmRequest:
            if let r = try? env.payload(ConfirmRequest.self) { confirm(r) }
        case EventType.inkDraw:
            if let i = try? env.payload(InkDraw.self) { ink(i) }
        case EventType.say:
            if let s = try? env.payload(SayEvent.self) {
                overlay?.model.say(s.text)
                if overlay?.captionsEnabled == true { overlay?.showCaption(s.text, role: "say") }
                events.say(s.text)
            }
        case EventType.taskUpdated:
            if let t = try? env.payload(TaskUpdated.self) {
                if t.state == "done", overlay?.model.state != .error { overlay?.model.set(state: .done) }
                events.task(t)
            }
        case EventType.axQuery:
            if let q = try? env.payload(AXQuery.self) { answerAX(q) }
        case EventType.liveState:
            if let l = try? env.payload(LiveState.self) {
                live = l.on ? l : nil
                if !l.on { voice.flush() }
                overlay?.model.set(state: l.on ? .listening : .idle)
                if let e = l.error { overlay?.model.showError(e) }
                events.liveState(l)
            }
        case EventType.liveTranscript:
            if let t = try? env.payload(LiveTranscript.self) {
                if overlay?.captionsEnabled == true {
                    overlay?.model.transcript(t.text)
                    overlay?.showCaption(t.text, role: "transcript")
                } else if t.role == "user" {
                    overlay?.model.transcript(t.text)
                } else {
                    overlay?.model.say(t.text)
                }
                events.liveTranscript(t)
            }
        case EventType.liveActivity:
            if let a = try? env.payload(LiveActivity.self) {
                if a.interrupted == true { voice.flush() }
                if a.who == "user", a.active, !busy { overlay?.model.set(state: .listening) }
                events.liveActivity(a)
            }
        case EventType.clockReport:
            if let c = try? env.payload(ClockReport.self) { events.clock(c) }
        case EventType.error:
            if let e = try? env.payload(ErrorEvent.self) {
                overlay?.model.showError(e.message)
                events.error(e)
            }
        default:
            events.log("unhandled event \(env.type)")
        }
    }

    func confirm(_ r: ConfirmRequest) {
        if let o = overlay {
            o.model.requestConfirm(id: r.confirm_id, summary: r.summary, countdown: min(r.countdown_s, 10))
        } else {
            let ok = config.autoConfirm ?? false
            events.log("confirmation \(ok ? "approved" : "denied") by --confirm policy")
            send(EventType.confirmReply, ConfirmReply(confirmID: r.confirm_id, approved: ok))
        }
    }

    /// The brain can capture locally before ScreenCaptureKit has a mapping.
    /// Both paths produce Quartz global points with the origin at the top left.
    static func inkPoint(_ x: Double, _ y: Double, mapping: Mapping?, bounds: CGRect) -> CGPoint {
        if let mapping {
            let p = mapping.toGlobal(x, y)
            return CGPoint(x: p.x, y: p.y)
        }
        // Keep 1.0 inside the display, whose max edges are exclusive.
        return CGPoint(x: min(bounds.maxX.nextDown, bounds.minX + max(0, x) * bounds.width),
                       y: min(bounds.maxY.nextDown, bounds.minY + max(0, y) * bounds.height))
    }

    func ink(_ i: InkDraw) {
        guard let o = overlay else { return }
        let params = i.params
        let bounds = CGDisplayBounds(CGMainDisplayID())
        let mapping = latest

        func frameMapping() -> Mapping {
            let mainDisp = Displays.main
            let fw = Int(params["frame_w"]?.double ?? 0)
            let fh = Int(params["frame_h"]?.double ?? 0)
            if fw > 0, fh > 0 {
                return Mapping(shotW: fw, shotH: fh, display: mapping?.display ?? mainDisp)
            }
            if let mapping { return mapping }
            return Mapping(shotW: Int(mainDisp.widthPt), shotH: Int(mainDisp.heightPt), display: mainDisp)
        }

        switch i.shape {
        case "clear":
            o.clearInk()
        case "caption":
            if let text = params["text"]?.string { o.showCaption(text, ttlMs: i.ttl_ms) }
        case "pen", "marker":
            guard let pairs = params[mapping == nil ? "norm_points" : "points"]?.array else { return }
            let points = pairs.compactMap { value -> CGPoint? in
                guard let pair = value.array, pair.count == 2,
                      let x = pair[0].double, let y = pair[1].double, x.isFinite, y.isFinite else { return nil }
                return Self.inkPoint(x, y, mapping: mapping, bounds: bounds)
            }
            guard points.count == pairs.count, points.count >= 2 else { return }
            let width = params["width"]?.double
            if i.shape == "pen" {
                o.addPenStroke(globalPoints: points, color: i.color, width: width, ttlMs: i.ttl_ms)
            } else {
                o.addMarkerStroke(globalPoints: points, color: i.color, width: width, ttlMs: i.ttl_ms)
            }
        case "path":
            guard let rawPts = params["points"]?.array else { return }
            let m = frameMapping()
            let pts: [CGPoint] = rawPts.compactMap { item in
                guard let pair = item.array, pair.count >= 2,
                      let px = pair[0].double, let py = pair[1].double, px.isFinite, py.isFinite else { return nil }
                let g = m.toGlobal(px, py)
                return CGPoint(x: g.x, y: g.y)
            }
            guard pts.count >= 2 else { return }
            let lw = params["width"]?.double ?? 4.5
            if o.hasMetalCanvas {
                o.addPenStroke(globalPoints: pts, color: i.color, width: lw, ttlMs: i.ttl_ms)
            } else {
                let now = BuddyModel.now
                let until = now + Double(i.ttl_ms ?? 12000) / 1000.0
                o.model.draw(.init(shape: "path", rect: .zero, color: Color(nsColor: InkPalette.color(i.color)),
                                   until: until, points: pts, start: now, lineWidth: CGFloat(lw)))
            }
        case "label":
            guard let text = params["text"]?.string,
                  let x = params[mapping == nil ? "nx" : "x"]?.double,
                  let y = params[mapping == nil ? "ny" : "y"]?.double, x.isFinite, y.isFinite else { return }
            o.addScreenLabel(at: Self.inkPoint(x, y, mapping: mapping, bounds: bounds),
                             text: text, color: i.color, bg: params["bg"]?.bool ?? true, ttlMs: i.ttl_ms)
        default:
            // Legacy circle, rect and text marks are specified in screenshot pixels.
            let m = frameMapping()
            let x = params["x"]?.double ?? 0, y = params["y"]?.double ?? 0
            let w = params["w"]?.double ?? params["r"].map { ($0.double ?? 10) * 2 } ?? 40
            let h = params["h"]?.double ?? w
            let a = m.toGlobal(x, y), b = m.toGlobal(x + w, y + h)
            let now = BuddyModel.now
            let until = now + Double(i.ttl_ms ?? 1200) / 1000.0
            let col = i.color.map { Color(nsColor: InkPalette.color($0)) } ?? Theme.Palette.canopy
            o.model.draw(.init(shape: i.shape, rect: CGRect(x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y),
                               color: col, until: until, text: params["text"]?.string, start: now))
        }
    }

    /// The line protocol also supports visual commands. With no frame, its
    /// coordinates use the parser's 0...1000 grid on the main display.
    private func renderOverlay(_ command: Command, mapping: Mapping?) -> Bool {
        lazy var bounds = CGDisplayBounds(CGMainDisplayID())
        func point(_ p: InkPoint) -> CGPoint {
            let scale = mapping == nil ? 1000.0 : 1.0
            return Self.inkPoint(Double(p.x) / scale, Double(p.y) / scale, mapping: mapping,
                                 bounds: bounds)
        }
        switch command {
        case .pen(let points, let color, let width, let ttl):
            overlay?.addPenStroke(globalPoints: points.map(point), color: color, width: width, ttlMs: ttl)
        case .marker(let points, let color, let width, let ttl):
            overlay?.addMarkerStroke(globalPoints: points.map(point), color: color, width: width, ttlMs: ttl)
        case .label(let x, let y, let text, let color, let bg, let ttl):
            overlay?.addScreenLabel(at: point(InkPoint(x: x, y: y)), text: text, color: color, bg: bg, ttlMs: ttl)
        case .caption(let text, let ttl):
            overlay?.showCaption(text, ttlMs: ttl)
        case .clearInk:
            overlay?.clearInk()
        default:
            return false
        }
        return true
    }

    // MARK: - Commands

    /// Run queued commands one at a time; acknowledge each.
    func pump() {
        guard inFlight == nil, !queue.isEmpty else { return }
        let cmd = queue.removeFirst()
        inFlight = cmd
        busy = true
        guard let backend = backend(for: cmd) else {
            finish(cmd, ExecOutcome(ok: false, error: "mode_unavailable", via: "none"))
            return
        }
        let ticket = generation
        let mapping = cmd.frame_seq.flatMap { frames[$0] } ?? latest
        let parsed = CommandParser.parse(cmd.line, width: mapping?.shotW, height: mapping?.shotH)
        guard let p = parsed, let command = p.command else {
            var reason = "unparsed"
            if case .rejected(let r)? = parsed?.result { reason = r }
            finish(cmd, ExecOutcome(ok: false, error: "bad_command: \(reason)", via: "none"))
            return
        }
        if renderOverlay(command, mapping: mapping) {
            finish(cmd, ExecOutcome(ok: true, via: "overlay", postedAt: clock.now()))
            return
        }
        if let pt = command.point, history.isStale(seq: cmd.frame_seq, now: clock.now(), point: pt) {
            finish(cmd, ExecOutcome(ok: false, error: "stale_target", via: "none"))
            return
        }
        // Never block the serial input queue (and therefore Stop) on a wait.
        if case .wait(let ms) = command {
            DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(ms)) { [weak self] in
                guard let self, self.generation == ticket else { return }
                self.finish(cmd, ExecOutcome(ok: true, via: "noop", postedAt: self.clock.now()))
            }
            return
        }
        // The Drop flies to the target first; the action fires on landing.
        var target: CGPoint?
        if let pt = command.point, let m = mapping {
            let g = m.toGlobal(Double(pt.x), Double(pt.y))
            target = CGPoint(x: g.x, y: g.y)
        }
        let run = { [weak self] in
            guard let self, self.generation == ticket else { return }
            self.work.async {
                let out = backend.execute(command, mapping: mapping)
                DispatchQueue.main.async {
                    if self.generation == ticket { self.finish(cmd, out) }
                }
            }
        }
        if let o = overlay, let t = target, config.flyBeforeActing {
            o.model.fly(to: t) { run() }
        } else {
            if let o = overlay, let t = target { o.model.clickRipple(at: t) }
            run()
        }
    }

    /// What the brain gets for one command: `error` and `observed` only,
    /// never `localNote`.
    func commandResult(_ cmd: WireCommand, _ out: ExecOutcome) -> CommandResult {
        var obs = out.observedJSON
        if case .object(var o) = obs, !out.planned.isEmpty, config.mode == .dryRun {
            o["planned"] = .array(out.planned.prefix(12).map { .string($0.describe) })
            obs = .object(o)
        }
        return CommandResult(cmdID: cmd.cmd_id, ok: out.ok, at: out.postedAt ?? clock.now(), error: out.error, observed: obs)
    }

    func finish(_ cmd: WireCommand, _ out: ExecOutcome) {
        guard inFlight?.cmd_id == cmd.cmd_id else { return }  // NACKed meanwhile
        inFlight = nil
        busy = !queue.isEmpty
        send(EventType.commandResults, CommandResults(results: [commandResult(cmd, out)]))
        // The local note may name another app: log and show it, never send it.
        // While the model may see Mini-Skydive the pill can land in a frame, so
        // it then shows the error without the name.
        if let note = out.localNote {
            events.log("cmd \(cmd.cmd_id): \(note)")
            if let o = overlay { o.model.showError(o.visibleToCapture ? "Blocked by another app" : note) }
        }
        events.commandDone(cmd, out)
        if !queue.isEmpty {
            DispatchQueue.main.async { [weak self] in self?.pump() }
        }
    }

    // MARK: - Stop paths

    func userInput(_ d: InputArbiter.Decision) {
        switch d {
        case .ignore: return
        case .interrupt: halt(nack: .userInput)
        case .killAll:
            halt(nack: .escape)
            stopped = true
            overlay?.model.set(state: .paused, text: "Stopped")
        }
    }

    public func userStop() {
        stopped = true
        halt(nack: .escape)
    }

    /// Cancel pending work, release held input, tell the brain.
    func halt(nack scope: NackScope?) {
        let ids = ([inFlight] + queue.map { Optional($0) }).compactMap { $0?.cmd_id }
        queue.removeAll()
        overlay?.model.cancelFlight()
        if scope == .escape { voice.flush() }
        inFlight = nil
        busy = false
        generation = UUID()
        let released = work.sync {
            simulation.releaseAll()
            return executor.releaseAll()
        }
        guard let scope else { return }
        if !ids.isEmpty || scope == .escape || !released.isEmpty {
            send(EventType.inputNack, InputNack(scope: scope, cmdIDs: ids, released: released))
            events.log("nack \(scope.rawValue) cmds=\(ids) released=\(released)")
        }
    }

    /// Release held keys and buttons if the process dies with them down.
    func installCrashRelease() {
        ClientSession.current = self
        atexit { ClientSession.current?.executor.releaseAll() }
        for sig in [SIGINT, SIGTERM, SIGHUP] {
            signal(sig) { s in
                ClientSession.current?.executor.releaseAll()
                signal(s, SIG_DFL)
                raise(s)
            }
        }
    }

    nonisolated(unsafe) static weak var current: ClientSession?
}
