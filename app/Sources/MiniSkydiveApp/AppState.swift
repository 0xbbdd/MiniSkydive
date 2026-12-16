import AppKit
import AVFoundation
import Combine
import MiniSkydiveClient
import MiniSkydiveCore
import Security

/// One executed line and its six clocks (ms), for the popover and History.
struct Step: Identifiable, Codable, Equatable {
    enum Status: String, Codable { case done, active, waiting, todo, failed }
    var id: String  // cmd_id
    var line: String
    var text: String  // plain words: "Typed \"Jev\""
    var status: Status
    var ok = true
    var via = ""
    var see: Double?, send: Double?, think: Double?, act: Double?, app: Double?, check: Double?
    var waitedMs: Double?  // confirmation wait inside Act
    var totalMs: Double { [see, send, think, act, app, check].compactMap { $0 }.reduce(0, +) }
}

struct TaskRecord: Identifiable, Codable, Equatable {
    var id: String
    var title: String
    var state: String  // active | queued | done | stopped
    var started: Date
    var ended: Date?
    var mode: String
    var notes: [String] = []
    var steps: [Step] = []
    var duration: Double { (ended ?? Date()).timeIntervalSince(started) }
    var landed: Bool { state == "done" }
}

enum ConnectionStatus: Equatable { case off, connecting, connected, unreachable(String) }

/// App-wide state. Settings persist in UserDefaults, history in Application
/// Support, API keys in the Keychain (never in files).
final class AppState: ObservableObject {
    static let shared = AppState()

    @Published var mode: InputMode {
        didSet {
            defaults.set(mode.rawValue, forKey: "mode")
            if mode != oldValue, let active = session {
                active.close()
                session = nil
                status = .off
            }
        }
    }
    @Published var brainURL: String { didSet { defaults.set(brainURL, forKey: "brainURL") } }
    @Published var llmBaseURL: String { didSet { defaults.set(llmBaseURL, forKey: "llmBaseURL") } }
    @Published var asrMode: String { didSet { defaults.set(asrMode, forKey: "asrMode") } }
    @Published var asrEndpoint: String { didSet { defaults.set(asrEndpoint, forKey: "asrEndpoint") } }
    @Published var asrModel: String { didSet { defaults.set(asrModel, forKey: "asrModel") } }
    @Published var provider: String { didSet { defaults.set(provider, forKey: "provider") } }
    @Published var model: String { didSet { defaults.set(model, forKey: "model") } }
    @Published var driveConsent: Bool { didSet { defaults.set(driveConsent, forKey: "driveConsent"); if !driveConsent && mode == .drive { mode = .background } } }
    @Published var confirmRisky: Bool { didSet { defaults.set(confirmRisky, forKey: "confirmRisky") } }
    @Published var countdown: Int { didSet { defaults.set(countdown, forKey: "countdown") } }
    @Published var showBuddy: Bool { didSet { defaults.set(showBuddy, forKey: "showBuddy"); overlay.model.visible = showBuddy } }
    @Published var showScreenCaptions: Bool {
        didSet {
            defaults.set(showScreenCaptions, forKey: "showScreenCaptions")
            overlay.captionsEnabled = showScreenCaptions
        }
    }
    @Published var followCursor: Bool { didSet { defaults.set(followCursor, forKey: "followCursor"); overlay.model.followPointer = followCursor } }
    @Published var speed: Double { didSet { defaults.set(speed, forKey: "speed") } }
    @Published var letModelSeeOwnWindow: Bool { didSet { defaults.set(letModelSeeOwnWindow, forKey: "seeOwnWindow") } }
    @Published var onboarded: Bool { didSet { defaults.set(onboarded, forKey: "onboarded") } }

    @Published var autoStartBrain: Bool { didSet { defaults.set(autoStartBrain, forKey: "autoStartBrain") } }

    @Published var status: ConnectionStatus = .off
    @Published var label: BuddyState = .idle
    @Published var tasks: [TaskRecord] = []
    @Published var draft = ""
    @Published var listening = false
    @Published var live = false
    @Published var vadSpeaking = false
    @Published var micLevel: Double = 0
    @Published var lastTranscript = ""
    @Published var autoVAD: Bool { didSet { defaults.set(autoVAD, forKey: "autoVAD") } }
    @Published var liveDetail: String?
    @Published var liveProvider: String { didSet { defaults.set(liveProvider, forKey: "liveProvider") } }
    @Published var llmTokenInput = ""
    @Published var asrTokenInput = ""
    @Published var hasSavedLLMToken = false
    @Published var hasSavedASRToken = false
    @Published var configSaveBanner: String? = nil
    /// One line about the brain: who runs it, or what went wrong, in plain words.
    @Published var brainNote: String?
    /// The first-run dry run: nil = not run, else what happened.
    @Published var demo: DemoState = .idle

    enum DemoState: Equatable { case idle, running, done(planned: Int, said: String), failed(String) }

    let defaults = UserDefaults.standard
    let overlay = OverlayController()
    let brain = BrainProcess()
    var pendingText: [String] = []
    var forcedMode: InputMode?
    var session: ClientSession?
    let mic = MicStreamer()
    var audioSeq: UInt32 = 0
    var confirmStarted: [String: Date] = [:]

    init() {
        let d = UserDefaults.standard
        mode = .drive
        brainURL = d.string(forKey: "brainURL") ?? "ws://127.0.0.1:8790/v1/session"
        llmBaseURL = d.string(forKey: "llmBaseURL") ?? "http://127.0.0.1:8000/v1"
        asrMode = d.string(forKey: "asrMode") ?? "local"
        asrEndpoint = d.string(forKey: "asrEndpoint") ?? "https://api.siliconflow.cn/v1/audio/transcriptions"
        asrModel = d.string(forKey: "asrModel") ?? "FunAudioLLM/SenseVoiceSmall"
        let savedProvider = d.string(forKey: "provider") ?? "OpenAI-Compatible"
        provider = savedProvider.lowercased() == "deepseek" ? "OpenAI-Compatible" : savedProvider
        model = d.string(forKey: "model") ?? ""
        hasSavedLLMToken = KeychainStore.has(account: "SKYDIVE_API_TOKEN") || KeychainStore.has(account: "SKYDIVE_LLM_API_KEY") || KeychainStore.has(account: "SKYDIVE_DS_LLM_API_KEY")
        hasSavedASRToken = KeychainStore.has(account: "SKYDIVE_ASR_TOKEN") || KeychainStore.has(account: "SKYDIVE_ASR_API_KEY") || KeychainStore.has(account: "SKYDIVE_DS_ASR_API_KEY")
        driveConsent = true
        confirmRisky = d.object(forKey: "confirmRisky") as? Bool ?? false
        countdown = d.object(forKey: "countdown") as? Int ?? 3
        showBuddy = d.object(forKey: "showBuddy") as? Bool ?? true
        showScreenCaptions = d.object(forKey: "showScreenCaptions") as? Bool ?? false
        followCursor = d.object(forKey: "followCursor") as? Bool ?? true
        speed = d.object(forKey: "speed") as? Double ?? 0.5
        letModelSeeOwnWindow = d.bool(forKey: "seeOwnWindow")
        onboarded = d.object(forKey: "onboarded") as? Bool ?? true
        liveProvider = LiveProviders.forApp(d.string(forKey: "liveProvider"))
        autoVAD = d.object(forKey: "autoVAD") as? Bool ?? true
        autoStartBrain = d.object(forKey: "autoStartBrain") as? Bool ?? true
        tasks = HistoryStore.load()
        overlay.captionsEnabled = showScreenCaptions
    }

    func toggleDrawMode() { overlay.toggleDrawMode() }
    func clearScreenInk() { overlay.clearInk() }
    func setInkTool(_ tool: InkTool) { overlay.setDrawMode(overlay.model.drawModeActive, tool: tool) }
    func setInkColor(_ color: String) { overlay.setDrawMode(overlay.model.drawModeActive, color: color) }

    var providerSpec: String { BrainLaunch.spec(provider: provider, model: model) }

    /// Always direct desktop control (single mode).
    var effectiveMode: InputMode { .drive }

    /// Environment overrides & Keychain keys handed to the brain we start.
    func keychainKeys() -> [String: String] {
        var out: [String: String] = [:]
        for account in BrainLaunch.keyAccounts {
            if let v = KeychainStore.read(account: account), !v.isEmpty { out[account] = v }
        }
        let llmURL = llmBaseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if !llmURL.isEmpty {
            out["SKYDIVE_API_BASE_URL"] = llmURL
            out["SKYDIVE_DS_LLM_BASE_URL"] = llmURL
        }
        let m = model.trimmingCharacters(in: .whitespacesAndNewlines)
        if !m.isEmpty {
            out["SKYDIVE_MODEL"] = m
            out["SKYDIVE_DS_LLM_MODEL"] = m
        }
        let amode = asrMode.trimmingCharacters(in: .whitespacesAndNewlines)
        if !amode.isEmpty {
            out["SKYDIVE_ASR_MODE"] = amode
            out["SKYDIVE_DS_ASR_MODE"] = amode
        }
        let asrURL = asrEndpoint.trimmingCharacters(in: .whitespacesAndNewlines)
        if !asrURL.isEmpty {
            out["SKYDIVE_ASR_URL"] = asrURL
            out["SKYDIVE_DS_ASR_ENDPOINT"] = asrURL
        }
        let am = asrModel.trimmingCharacters(in: .whitespacesAndNewlines)
        if !am.isEmpty {
            out["SKYDIVE_ASR_MODEL"] = am
            out["SKYDIVE_DS_ASR_MODEL"] = am
        }
        return out
    }

    private func runtimeConfigURL() -> URL? {
        guard var comps = URLComponents(string: brainURL) else { return nil }
        comps.scheme = (comps.scheme == "wss") ? "https" : "http"
        comps.path = "/v1/config"
        comps.query = nil
        return comps.url
    }

    /// Fetch the running brain's active URL / Model / Token state so UI stays in sync.
    func syncRuntimeConfig() {
        guard let url = runtimeConfigURL() else { return }
        URLSession.shared.dataTask(with: url) { [weak self] data, _, _ in
            guard let self, let data,
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
            let llm = json["llm"] as? [String: Any]
            let asr = json["asr"] as? [String: Any]
            DispatchQueue.main.async {
                if let u = (llm?["base_url"] as? String) ?? (json["url"] as? String), !u.isEmpty {
                    self.llmBaseURL = u
                }
                if let m = (llm?["model"] as? String) ?? (json["model"] as? String), !m.isEmpty {
                    self.model = m
                }
                if let hasK = (llm?["has_api_key"] as? Bool) ?? (json["has_token"] as? Bool) {
                    self.hasSavedLLMToken = hasK || KeychainStore.has(account: "SKYDIVE_API_TOKEN") || KeychainStore.has(account: "SKYDIVE_LLM_API_KEY") || KeychainStore.has(account: "SKYDIVE_DS_LLM_API_KEY")
                }
                if let amode = asr?["mode"] as? String, !amode.isEmpty {
                    self.asrMode = (amode.lowercased() == "local") ? "local" : "http"
                }
                if let au = asr?["endpoint"] as? String, !au.isEmpty {
                    self.asrEndpoint = au
                }
                if let am = asr?["model"] as? String, !am.isEmpty {
                    self.asrModel = am
                }
                if let hasA = (asr?["has_api_key"] as? Bool) ?? (json["asr_has_token"] as? Bool) {
                    self.hasSavedASRToken = hasA || KeychainStore.has(account: "SKYDIVE_ASR_TOKEN") || KeychainStore.has(account: "SKYDIVE_ASR_API_KEY") || KeychainStore.has(account: "SKYDIVE_DS_ASR_API_KEY")
                }
            }
        }.resume()
    }

    func clearLLMToken() {
        for acc in ["SKYDIVE_API_TOKEN", "SKYDIVE_LLM_API_KEY", "SKYDIVE_DS_LLM_API_KEY"] {
            KeychainStore.delete(account: acc)
        }
        llmTokenInput = ""
        hasSavedLLMToken = false
        pushRuntimeConfig(clearLLMKey: true)
    }

    func clearASRToken() {
        for acc in ["SKYDIVE_ASR_TOKEN", "SKYDIVE_ASR_API_KEY", "SKYDIVE_DS_ASR_API_KEY"] {
            KeychainStore.delete(account: acc)
        }
        asrTokenInput = ""
        hasSavedASRToken = false
        pushRuntimeConfig(clearASRKey: true)
    }

    /// Save any newly entered API keys to Keychain independently and push URL / Model / Keys live via POST /v1/config.
    func pushRuntimeConfig(clearLLMKey: Bool = false, clearASRKey: Bool = false) {
        let newLLMToken = llmTokenInput.trimmingCharacters(in: .whitespacesAndNewlines)
        if !newLLMToken.isEmpty {
            if KeychainStore.save(newLLMToken, account: "SKYDIVE_API_TOKEN") {
                hasSavedLLMToken = true
                llmTokenInput = ""
            }
        }
        let newASRToken = asrTokenInput.trimmingCharacters(in: .whitespacesAndNewlines)
        if !newASRToken.isEmpty {
            if KeychainStore.save(newASRToken, account: "SKYDIVE_ASR_TOKEN") {
                hasSavedASRToken = true
                asrTokenInput = ""
            }
        }
        guard let url = runtimeConfigURL() else { return }

        var llmPayload: [String: Any] = [
            "dialect": BrainLaunch.provider(named: provider).vendor,
            "base_url": llmBaseURL.trimmingCharacters(in: .whitespacesAndNewlines),
            "model": model.trimmingCharacters(in: .whitespacesAndNewlines),
        ]
        if clearLLMKey {
            llmPayload["api_key"] = ""
        } else if let k = (!newLLMToken.isEmpty ? newLLMToken : (KeychainStore.read(account: "SKYDIVE_API_TOKEN") ?? KeychainStore.read(account: "SKYDIVE_LLM_API_KEY") ?? KeychainStore.read(account: "SKYDIVE_DS_LLM_API_KEY"))) {
            llmPayload["api_key"] = k
        }
        var asrPayload: [String: Any] = [
            "mode": asrMode == "local" ? "local" : "http",
            "endpoint": asrEndpoint.trimmingCharacters(in: .whitespacesAndNewlines),
            "model": asrModel.trimmingCharacters(in: .whitespacesAndNewlines),
        ]
        if clearASRKey {
            asrPayload["api_key"] = ""
        } else if let k = (!newASRToken.isEmpty ? newASRToken : (KeychainStore.read(account: "SKYDIVE_ASR_TOKEN") ?? KeychainStore.read(account: "SKYDIVE_ASR_API_KEY") ?? KeychainStore.read(account: "SKYDIVE_DS_ASR_API_KEY"))) {
            asrPayload["api_key"] = k
        }
        let body: [String: Any] = ["llm": llmPayload, "asr": asrPayload]
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        URLSession.shared.dataTask(with: req) { [weak self] _, resp, err in
            DispatchQueue.main.async {
                if let http = resp as? HTTPURLResponse, (200...299).contains(http.statusCode), err == nil {
                    self?.configSaveBanner = "Saved & applied"
                    DispatchQueue.main.asyncAfter(deadline: .now() + 2.5) {
                        if self?.configSaveBanner == "Saved & applied" {
                            self?.configSaveBanner = nil
                        }
                    }
                } else {
                    self?.configSaveBanner = "Saved locally (connect brain to apply)"
                }
            }
        }.resume()
    }

    /// Plain-words check before a real run: does the picked provider have a key?
    var missingKey: String? {
        let p = BrainLaunch.provider(named: provider)
        guard let account = p.keyAccount, !KeychainStore.has(account: account) else { return nil }
        return "\(p.name) needs a key. Paste it in Settings > Models."
    }

    var current: TaskRecord? { tasks.first { $0.state == "active" } }
    var recent: [TaskRecord] { Array(tasks.filter { $0.state != "active" }.prefix(3)) }

    // MARK: - Session

    /// Start the local brain if needed (and allowed), then open the session.
    func connect() {
        session?.close()
        session = nil
        status = .connecting
        guard autoStartBrain, BrainLaunch.localEndpoint(brainURL) != nil else {
            openSession()
            return
        }
        brainNote = brain.running ? nil : "Starting the brain"
        brain.ensure(brainURL: brainURL, providerSpec: providerSpec, keys: keychainKeys()) { [weak self] outcome in
            guard let self else { return }
            switch outcome {
            case .started:
                self.brainNote = nil
                self.openSession()
                self.syncRuntimeConfig()
            case .alreadyRunning:
                self.brainNote = self.brain.running ? nil : "Using the brain already running at \(self.brainURL)"
                self.openSession()
                self.syncRuntimeConfig()
            case .failed(let why):
                self.brainNote = why
                self.status = .unreachable(why)
                self.failPending(why)
            }
        }
    }

    /// A key, endpoint, or model changed: apply live via /v1/config (and restart our own brain if owned).
    func brainSettingsChanged() {
        pushRuntimeConfig()
        guard brain.running else {
            if session == nil { connect() }
            return
        }
        DispatchQueue.global().async { [self] in
            brain.stop()
            DispatchQueue.main.async { self.connect() }
        }
    }

    func failPending(_ why: String) {
        pendingText.removeAll()
        if demo == .running {
            demo = .failed(why)
            forcedMode = nil  // the next session uses the mode the user picked
        }
    }

    func openSession() {
        session?.close()
        var cfg = SessionConfig()
        if let u = URL(string: brainURL) { cfg.brainURL = u }
        cfg.mode = effectiveMode
        cfg.driveConsent = driveConsent
        cfg.flyBeforeActing = false
        cfg.staleMs = 3000
        cfg.capture.maxFPS = 8
        cfg.capture.includeOwnWindows = letModelSeeOwnWindow
        overlay.setVisibleToCapture(letModelSeeOwnWindow)
        cfg.speakLive = true
        let s = ClientSession(config: cfg, overlay: overlay)
        s.events.connected = { [weak self, weak s] _ in
            guard let self, let s, self.session === s else { return }
            self.status = .connected
            let queued = self.pendingText
            self.pendingText.removeAll()
            queued.forEach { self.session?.sendText($0) }
            if self.live {
                s.startLive(provider: LiveProviders.forApp(self.liveProvider))
            } else if self.autoVAD {
                self.setLive(true)
            }
        }
        s.events.disconnected = { [weak self, weak s] why in
            // A session we closed on purpose (reconnect, demo) reports late; ignore it.
            guard let self, let s, self.session === s else { return }
            self.status = .unreachable(why)
            self.failPending(why)
            if self.live { self.endLive(notify: false) }
        }
        s.events.liveState = { [weak self, weak s] l in
            guard let self, let s, self.session === s else { return }
            self.liveDetail = l.error ?? (l.on ? "24/7 Always Listening · You Speak, I Act" : nil)
            if !l.on && self.live { self.endLive(notify: false) }
        }
        s.events.liveActivity = { [weak self] a in
            guard let self else { return }
            if a.who == "user" { self.vadSpeaking = a.active }
        }
        s.events.liveTranscript = { [weak self] t in
            guard let self else { return }
            if t.role == "user" { self.lastTranscript = t.text }
        }
        s.events.say = { [weak self] text in self?.demoSaid = text }
        s.events.label = { [weak self] l in self?.label = BuddyState(label: l.label) }
        s.events.task = { [weak self] t in self?.taskUpdated(t) }
        s.events.commandDone = { [weak self] c, out in self?.commandDone(c, out) }
        s.events.clock = { [weak self] c in self?.clock(c) }
        s.events.log = { NSLog("Mini-Skydive: %@", $0) }
        status = .connecting
        session = s
        s.start()
    }

    func ask(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty else { return }
        if let session, status == .connected {
            session.sendText(t)  // also resumes input after a stop
        } else {
            // Sent once the session is up (the brain may take a few seconds to start).
            pendingText.append(t)
            if status != .connecting { connect() }
        }
        draft = ""
    }

    // MARK: - First-run dry run

    var demoSaid = ""
    var demoTaskID: String?

    /// A safe first run: a dry-run session (nothing is posted to any app) with
    /// the picked model, or the scripted Demo model when no key is set.
    func runDemo() {
        if let missing = missingKey {
            demo = .failed(missing + " Or go back and pick the Demo model.")
            return
        }
        demo = .running
        demoSaid = ""
        demoTaskID = nil
        forcedMode = .dryRun
        pendingText = ["Find the most obvious button on screen and say what it does. Dry run: do not change anything."]
        connect()
    }

    /// Called from task updates; finishes the demo and returns to the chosen mode.
    func demoProgress(_ t: TaskUpdated) {
        guard demo == .running else { return }
        if demoTaskID == nil { demoTaskID = t.task_id }
        guard t.task_id == demoTaskID, t.state == "done" || t.state == "stopped" else { return }
        let planned = tasks.first { $0.id == t.task_id }?.steps.count ?? 0
        demo = t.state == "done" ? .done(planned: planned, said: demoSaid)
            : .failed(t.notes?.last ?? "The dry run stopped before it finished.")
        forcedMode = nil
        connect()
    }

    func stop() {
        pendingText.removeAll()  // a request still waiting for the brain is dropped too
        session?.userStop()
    }

    // MARK: - Live

    /// Live VAD on: mic streams continuously to local Silero VAD -> OpenAI-compatible ASR.
    func setLive(_ on: Bool) {
        if on == live { return }
        if !on {
            autoVAD = false
            endLive(notify: true)
            return
        }
        autoVAD = true
        if listening { stopListening() }
        if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
            AVCaptureDevice.requestAccess(for: .audio) { [weak self] granted in
                DispatchQueue.main.async {
                    if granted {
                        self?.startLiveMic()
                    } else {
                        self?.liveDetail = "Enable Microphone in System Settings"
                        self?.overlay.model.showError("Microphone permission required")
                    }
                }
            }
            return
        }
        startLiveMic()
    }

    private func startLiveMic() {
        guard !live else { return }
        mic.onLevel = { [weak self] lv in
            DispatchQueue.main.async {
                self?.micLevel = lv
                self?.overlay.model.setMicLevel(lv)
            }
        }
        mic.onChunk = { [weak self] c in
            guard let self, self.live else { return }
            self.audioSeq &+= 1
            self.session?.sendAudio(c, seq: self.audioSeq)
        }
        do { try mic.start() } catch {
            liveDetail = "Microphone unavailable · Check System Settings"
            overlay.model.showError("Microphone unavailable")
            return
        }
        live = true
        liveDetail = "24/7 Always Listening · You Speak, I Act"
        if let session, status == .connected { session.startLive(provider: LiveProviders.forApp(liveProvider)) } else if status != .connecting { connect() }
        overlay.model.set(state: .listening)
    }

    func endLive(notify: Bool) {
        guard live else { return }
        live = false
        vadSpeaking = false
        micLevel = 0
        liveDetail = nil
        mic.stop()
        if notify { session?.stopLive() }
        overlay.model.setMicLevel(0)
        overlay.model.set(state: .idle)
    }

    /// Push to talk: hold ⌃Space. In Live mode the mic is already open.
    func startListening() {
        guard !listening, !live else { return }
        if session == nil || status != .connected { connect() }
        session?.resumeInput()
        mic.onLevel = { [weak self] lv in DispatchQueue.main.async { self?.overlay.model.setMicLevel(lv) } }
        mic.onChunk = { [weak self] c in
            guard let self else { return }
            self.audioSeq &+= 1
            self.session?.sendAudio(c, seq: self.audioSeq)
        }
        do {
            try mic.start()
            listening = true
            overlay.model.set(state: .listening)
        } catch {
            overlay.model.showError("Microphone unavailable")
        }
    }

    func stopListening() {
        guard listening, !live else { return }
        mic.stop()
        listening = false
        session?.endAudio()
        overlay.model.set(state: .thinking)
    }

    // MARK: - Task bookkeeping

    func taskUpdated(_ t: TaskUpdated) {
        if let i = tasks.firstIndex(where: { $0.id == t.task_id }) {
            tasks[i].state = t.state
            tasks[i].title = t.title
            if let n = t.notes { tasks[i].notes = n }
            if t.state == "done" || t.state == "stopped" { tasks[i].ended = tasks[i].ended ?? Date() }
        } else {
            tasks.insert(TaskRecord(id: t.task_id, title: t.title, state: t.state, started: Date(), mode: effectiveMode.rawValue, notes: t.notes ?? []), at: 0)
        }
        HistoryStore.save(tasks)
        demoProgress(t)
    }

    func commandDone(_ c: WireCommand, _ out: ExecOutcome) {
        guard let i = tasks.firstIndex(where: { $0.state == "active" }) else { return }
        var s = Step(id: c.cmd_id, line: c.line, text: Step.words(for: c.line), status: out.ok ? .done : .failed, ok: out.ok, via: out.via)
        if let w = confirmStarted.removeValue(forKey: c.cmd_id) { s.waitedMs = Date().timeIntervalSince(w) * 1000 }
        if let j = tasks[i].steps.firstIndex(where: { $0.id == c.cmd_id }) { tasks[i].steps[j] = s } else { tasks[i].steps.append(s) }
    }

    func clock(_ c: ClockReport) {
        for i in tasks.indices {
            if let j = tasks[i].steps.firstIndex(where: { $0.id == c.cmd_id }) {
                tasks[i].steps[j].see = c.obs
                tasks[i].steps[j].send = c.net
                tasks[i].steps[j].think = c.inf
                tasks[i].steps[j].act = c.disp
                tasks[i].steps[j].app = c.app
                tasks[i].steps[j].check = c.fb
                HistoryStore.save(tasks)
                return
            }
        }
    }
}

extension Step {
    /// Plain words for a command line ("click 712 116" -> "Clicked").
    static func words(for line: String) -> String {
        guard let c = CommandParser.parse(line)?.command else { return line }
        switch c {
        case .type(let t): return "Typed \"\(t)\""
        case .click: return "Clicked"
        case .double: return "Double-clicked"
        case .press(let k): return "Pressed \(k.joined(separator: "+"))"
        case .scroll: return "Scrolled"
        case .drag: return "Dragged"
        case .move: return "Moved"
        case .wait(let ms): return "Waited \(ms) ms"
        case .say(let t): return "Said \"\(t)\""
        case .pen: return "Drew on screen"
        case .marker: return "Highlighted on screen"
        case .label(_, _, let text, _, _, _): return "Labeled \"\(text)\""
        case .caption(let text, _): return "Captioned \"\(text)\""
        case .clearInk: return "Cleared screen ink and captions"
        case .done(let t): return t.isEmpty ? "Done" : t
        case .inspect: return "Looked closer"
        default: return line
        }
    }
}

enum HistoryStore {
    static var url: URL {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Skydive-Agent")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("history.json")
    }
    static func load() -> [TaskRecord] {
        guard let d = try? Data(contentsOf: url) else { return [] }
        return (try? JSONDecoder().decode([TaskRecord].self, from: d)) ?? []
    }
    static func save(_ t: [TaskRecord]) {
        if let d = try? JSONEncoder().encode(Array(t.prefix(200))) { try? d.write(to: url, options: .atomic) }
    }
}

/// API keys live in the login Keychain as generic passwords. They are never
/// read back into the UI, only "Saved in Keychain".
enum KeychainStore {
    static let service = "ai.skydive.agent.app"

    static func save(_ value: String, account: String) -> Bool {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                    kSecAttrService as String: service, kSecAttrAccount as String: account]
        let attributes: [String: Any] = [kSecValueData as String: Data(value.utf8),
                                         kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlocked]
        return KeychainWrite.save(
            update: { SecItemUpdate(query as CFDictionary, attributes as CFDictionary) },
            insert: { SecItemAdd(query.merging(attributes) { _, new in new } as CFDictionary, nil) }
        )
    }

    /// Only for handing the key to the brain process; never shown in the UI.
    static func read(account: String) -> String? {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account, kSecReturnData as String: true,
                                kSecMatchLimit as String: kSecMatchLimitOne]
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data else { return nil }
        return String(data: d, encoding: .utf8)
    }

    static func has(account: String) -> Bool {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account, kSecReturnAttributes as String: true]
        return SecItemCopyMatching(q as CFDictionary, nil) == errSecSuccess
    }

    @discardableResult
    static func delete(account: String) -> Bool {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account]
        return SecItemDelete(q as CFDictionary) == errSecSuccess
    }
}

/// Permission checks; none of these prompt.
final class PermissionsModel: ObservableObject {
    @Published var screen = CGPreflightScreenCaptureAccess()
    @Published var accessibility = AXIsProcessTrusted()
    @Published var microphone = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
    var timer: Timer?

    func poll() {
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.refresh() }
    }
    func refresh() {
        screen = CGPreflightScreenCaptureAccess()
        accessibility = AXIsProcessTrusted()
        microphone = AVCaptureDevice.authorizationStatus(for: .audio) == .authorized
    }
    static func open(_ pane: String) {
        switch pane {
        case "Privacy_Microphone":
            if AVCaptureDevice.authorizationStatus(for: .audio) == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { _ in }
                return
            }
        case "Privacy_ScreenCapture":
            _ = CGRequestScreenCaptureAccess()
        case "Privacy_Accessibility":
            _ = AXPermission.check(prompt: true)
        default:
            break
        }
        if let u = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") { NSWorkspace.shared.open(u) }
    }
}
