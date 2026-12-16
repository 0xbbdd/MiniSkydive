import MiniSkydiveClient
import MiniSkydiveCore
import SwiftUI

/// Mini-Skydive Floating Companion Bar (Skydive-style minimalist draggable glass capsule).
/// Anchored cleanly above the macOS Dock by default (draggable anywhere):
///   - Single slim horizontal bar: Live Voice toggle + Inline text input + Phase badge + Stop/Send + Ink/API/Activity/Settings
///   - Cards (replies, live transcripts, API config, active steps) expand smoothly UPWARD above the bar with zero overlap.
struct PopoverView: View {
    @ObservedObject var state: AppState
    @ObservedObject var buddy: BuddyModel
    var openSettings: () -> Void = {}
    var openHistory: () -> Void = {}
    var onHeightChange: (CGFloat) -> Void = { _ in }

    @FocusState private var inputFocused: Bool
    @State private var drawer: DrawerMode = .none

    enum DrawerMode { case none, ink, api, activity }

    private let barWidth: CGFloat = 560

    var body: some View {
        VStack(alignment: .center, spacing: 10) {
            // 1. Connection alert (only when disconnected/retrying)
            if let note = state.brainNote, state.status != .connected {
                connectionStrip(note)
            }

            // 2. Risky action confirmation card
            if let c = buddy.confirm {
                confirmCard(c)
            }

            // 3. Keep detailed answers selectable. Short replies and transcripts use the platter.
            if let b = buddy.bubble, !state.showScreenCaptions || !b.usesScreenCaption {
                liveResponseCard(b)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            // 4. Optional expandable inline drawer
            if drawer == .ink {
                inkDrawerCard
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            } else if drawer == .api {
                apiDrawerCard
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            } else if drawer == .activity {
                activityDrawerCard
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            // 5. Core Skydive-style slim floating bar (always anchored at bottom)
            mainFloatingBar
        }
        .padding(.horizontal, 18)
        .padding(.top, 14)
        .padding(.bottom, 16)
        .frame(width: barWidth + 36)
        .fixedSize(horizontal: false, vertical: true)
        .background(
            GeometryReader { g in
                Color.clear
                    .onAppear { onHeightChange(g.size.height) }
                    .onChange(of: g.size.height) { _, h in onHeightChange(h) }
            }
        )
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: drawer)
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: buddy.bubble?.text)
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: buddy.confirm?.id)
    }

    // MARK: - Live Phase Info

    var phaseDisplay: (label: String, color: Color, busy: Bool) {
        switch state.status {
        case .off: return ("OFFLINE", .secondary, false)
        case .connecting: return ("SYNC", P.hold, false)
        case .unreachable: return ("RETRY", P.cutaway, false)
        case .connected:
            if state.vadSpeaking {
                return ("HEARING", P.sky, false)
            }
            let raw = buddy.labelText.trimmingCharacters(in: .whitespacesAndNewlines)
            let word = raw.isEmpty ? state.label.word : raw
            let col = miniSkydivePhaseColor(state: state.label, text: word)
            let busy = state.current != nil || state.label == .working || state.label == .thinking
            if !state.live && !busy {
                return ("PAUSED", P.hold, false)
            }
            if !word.isEmpty && state.label != .idle {
                return (word.uppercased(), col, busy)
            }
            return state.live ? ("LIVE", P.landed, false) : ("PAUSED", P.hold, false)
        }
    }

    // MARK: - Main Slim Skydive Floating Bar (52pt capsule)

    var mainFloatingBar: some View {
        let info = phaseDisplay
        let hasText = !state.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty

        return HStack(spacing: 10) {
            // Left: Live Voice & Vision toggle pill with real-time waveform
            Button {
                if state.live {
                    state.stop()
                    state.setLive(false)
                } else {
                    state.setLive(true)
                }
            } label: {
                HStack(spacing: 7) {
                    ZStack {
                        Circle()
                            .fill(state.live ? info.color.opacity(0.18) : Color.primary.opacity(0.08))
                            .frame(width: 30, height: 30)
                        if state.live {
                            BarWaveform(speaking: state.vadSpeaking, level: state.micLevel, color: info.color)
                        } else {
                            Image(systemName: "mic.slash.fill")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(.secondary)
                        }
                    }
                    Text(info.label)
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundStyle(state.live ? info.color : .secondary)
                        .lineLimit(1)
                        .frame(maxWidth: 116, alignment: .leading)
                        .fixedSize(horizontal: true, vertical: false)
                        .padding(.trailing, 4)
                }
                .padding(.leading, 3)
                .padding(.trailing, 6)
                .frame(height: 36)
                .background(Capsule().fill(state.live ? info.color.opacity(0.15) : Color.primary.opacity(0.08)))
                .overlay(Capsule().strokeBorder(state.live ? info.color.opacity(0.72) : Color.primary.opacity(0.30), lineWidth: 1.2))
                .clipShape(Capsule())
            }
            .buttonStyle(.plain)
            .help(state.live ? "Click to pause 24/7 voice & vision (⌃Space)" : "Click to start 24/7 voice & vision (⌃Space)")

            // Center: Direct inline prompt input
            TextField(info.busy ? "Ask Mini-Skydive…" : "Ask Mini-Skydive, or just speak…", text: $state.draft)
                .textFieldStyle(.plain)
                .font(.system(size: 13.5, weight: .regular))
                .foregroundStyle(.primary)
                .focused($inputFocused)
                .onSubmit {
                    if hasText { state.ask(state.draft) }
                }

            // Primary action: Stop (when running) OR Send (when text entered)
            if info.busy && !hasText {
                Button { state.stop() } label: {
                    HStack(spacing: 4) {
                        RoundedRectangle(cornerRadius: 1.5).fill(.white).frame(width: 7, height: 7)
                        Text("Stop").font(.system(size: 11.5, weight: .semibold)).foregroundStyle(.white)
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(Capsule().fill(P.cutaway))
                }
                .buttonStyle(.plain)
                .help("Stop current action (Esc twice)")
            } else if hasText {
                Button { state.ask(state.draft) } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 12, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 30, height: 30)
                        .background(
                            Circle().fill(
                                LinearGradient(colors: [P.canopy, P.sky], startPoint: .topLeading, endPoint: .bottomTrailing)
                            )
                        )
                }
                .buttonStyle(.plain)
            }

            // Subtle divider
            Rectangle()
                .fill(Color.primary.opacity(0.12))
                .frame(width: 0.8, height: 20)

            // Right: Compact drawer toggles
            HStack(spacing: 4) {
                barIconButton("paintbrush.pointed", active: drawer == .ink || buddy.drawModeActive || buddy.hasVisibleInk,
                              help: "Screen ink and captions (⌥D to draw)") {
                    drawer = (drawer == .ink) ? .none : .ink
                }
                barIconButton("key.horizontal", active: drawer == .api, help: "API URL, Model & Token") {
                    drawer = (drawer == .api) ? .none : .api
                }
                barIconButton("list.bullet.rectangle", active: drawer == .activity, help: "Active & Recent Runs") {
                    drawer = (drawer == .activity) ? .none : .activity
                }
                barIconButton("gearshape", active: false, help: "Settings", action: openSettings)
            }
        }
        .padding(.horizontal, 9)
        .frame(width: barWidth, height: 52)
        .background(
            Capsule()
                .fill(.regularMaterial)
                .shadow(color: Color.black.opacity(0.22), radius: 10, y: 4)
        )
        .overlay(
            Capsule()
                .stroke(
                    LinearGradient(
                        colors: [
                            (state.vadSpeaking || inputFocused ? P.sky : P.canopy).opacity(state.vadSpeaking || inputFocused ? 0.95 : 0.72),
                            (state.vadSpeaking || inputFocused ? P.canopy : P.sky).opacity(state.vadSpeaking || inputFocused ? 0.90 : 0.60),
                        ],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: state.vadSpeaking || inputFocused ? 1.8 : 1.5
                )
        )
    }

    func barIconButton(_ icon: String, active: Bool, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(active ? P.canopy : .secondary)
                .frame(width: 28, height: 28)
                .background(Circle().fill(active ? P.canopy.opacity(0.14) : Color.clear))
        }
        .buttonStyle(.plain)
        .help(help)
    }

    // MARK: - Live Transcript / Assistant Reply Card

    func liveResponseCard(_ b: BuddyModel.Bubble) -> some View {
        let isTranscript = b.style == .transcript
        let accent = isTranscript ? P.sky : P.canopy
        let count = max(0, min(b.text.count, b.visible(at: buddy.pose.time)))
        let shown = String(b.text.prefix(count))

        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Circle().fill(accent).frame(width: 6, height: 6)
                Text(isTranscript ? "LIVE VOICE" : "MINI-SKYDIVE")
                    .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(accent)
                Spacer()
                Button { buddy.bubble = nil } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 9.5, weight: .semibold))
                        .foregroundStyle(.secondary)
                        .frame(width: 18, height: 18)
                        .background(Circle().fill(Color.primary.opacity(0.06)))
                }
                .buttonStyle(.plain)
            }

            // Reserve the final text height so the card stays steady as the reply appears.
            let bodyBlock = ZStack(alignment: .topLeading) {
                Text(b.text)
                    .font(.system(size: 13.5, weight: .regular))
                    .lineSpacing(3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .hidden()
                Text(shown)
                    .font(.system(size: 13.5, weight: .regular))
                    .foregroundStyle(isTranscript ? .secondary : .primary)
                    .lineSpacing(3)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }

            if state.showScreenCaptions || b.text.count > 260 {
                ScrollView { bodyBlock }
                    .frame(height: 220)
            } else {
                bodyBlock
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .frame(width: barWidth)
        .fixedSize(horizontal: false, vertical: true)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(.regularMaterial)
                .shadow(color: Color.black.opacity(0.20), radius: 10, y: 4)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(accent.opacity(0.72), lineWidth: 1.4)
        )
        .opacity(b.opacity(at: buddy.pose.time))
    }

    // MARK: - Screen ink and captions

    var inkDrawerCard: some View {
        VStack(spacing: 10) {
            HStack(spacing: 12) {
                Toggle("Draw on Screen (⌥D)", isOn: Binding(
                    get: { buddy.drawModeActive },
                    set: { state.overlay.setDrawMode($0) }
                ))
                .frame(width: 184)
                Spacer(minLength: 0)
                Picker("Tool", selection: Binding(get: { buddy.inkTool }, set: state.setInkTool)) {
                    Text("Pen").tag(InkTool.pen)
                    Text("Marker").tag(InkTool.marker)
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .tint(P.canopy)
                .frame(width: 118)
                HStack(spacing: 4) {
                    ForEach(InkPalette.names, id: \.self) { name in
                        inkSwatch(name)
                    }
                }
            }
            Divider()
            HStack(spacing: 10) {
                Toggle("Captions for Replies", isOn: $state.showScreenCaptions)
                    .frame(width: 196)
                Spacer()
                Button(action: state.clearScreenInk) {
                    Label("Clear Ink", systemImage: "eraser")
                }
                .buttonStyle(SecondaryButton())
                .help("Clear screen ink, labels and captions (Esc)")
            }
        }
        .font(.system(size: 12, weight: .medium))
        .toggleStyle(CanopySwitch())
        .padding(14)
        .frame(width: barWidth)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(.regularMaterial)
                .shadow(color: Color.black.opacity(0.20), radius: 10, y: 4)
        )
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(P.canopy.opacity(0.58), lineWidth: 1.4))
    }

    func inkSwatch(_ name: String) -> some View {
        let selected = buddy.inkColor == name
        return Button { state.setInkColor(name) } label: {
            Circle()
                .fill(Color(nsColor: InkPalette.color(name)))
                .overlay(Circle().stroke(.primary.opacity(0.2), lineWidth: 0.8))
                .frame(width: 17, height: 17)
                .frame(width: 24, height: 24)
                .overlay(Circle().stroke(selected ? P.canopy : .clear, lineWidth: 2))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(name.capitalized)
        .accessibilityAddTraits(selected ? .isSelected : [])
        .help(name.capitalized)
    }

    // MARK: - Risky Confirmation Card

    func confirmCard(_ c: BuddyModel.Confirm) -> some View {
        let secs = Int(c.remaining(at: buddy.pose.time).rounded(.up))
        return HStack(spacing: 10) {
            Image(systemName: "exclamationmark.shield.fill")
                .font(.system(size: 14))
                .foregroundStyle(P.hold)
            Text(c.summary)
                .font(.system(size: 12.5, weight: .semibold))
                .lineLimit(1)
            Text("\(secs)s")
                .font(.system(size: 11, design: .monospaced).monospacedDigit())
                .foregroundStyle(.secondary)
            Spacer()
            Button("Cancel") { buddy.answerConfirm(false) }
                .buttonStyle(SecondaryButton())
            Button("Run Now") { buddy.answerConfirm(true) }
                .buttonStyle(PrimaryButton())
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(width: barWidth)
        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(.regularMaterial).shadow(color: Color.black.opacity(0.20), radius: 10, y: 4))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(P.hold.opacity(0.82), lineWidth: 1.5))
    }

    // MARK: - Connection Alert Strip

    func connectionStrip(_ note: String) -> some View {
        let failed: Bool = { if case .unreachable = state.status { return true }; return false }()
        return HStack(spacing: 8) {
            if failed {
                Image(systemName: "wifi.exclamationmark").foregroundStyle(P.cutaway)
            } else {
                ProgressView().controlSize(.mini)
            }
            Text(note).font(.system(size: 11.5)).foregroundStyle(.secondary).lineLimit(1)
            Spacer()
            if failed {
                Button("Retry") { state.connect() }
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(P.canopy)
                    .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 8)
        .frame(width: barWidth)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(.regularMaterial))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).stroke(P.cutaway.opacity(0.35), lineWidth: 0.8))
    }

    // MARK: - Inline API Drawer

    var apiDrawerCard: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Text("API & MODEL CONFIGURATION")
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .foregroundStyle(P.canopy)
                Spacer()
                if let banner = state.configSaveBanner {
                    Text(banner).font(.system(size: 11, weight: .semibold)).foregroundStyle(P.landed)
                }
                Button { drawer = .none } label: {
                    Image(systemName: "xmark").font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
            }

            Text("VISION REASONING LLM")
                .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                .foregroundStyle(.secondary)

            Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 6) {
                GridRow {
                    Text("Base URL").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                    TextField("https://api.example.com/v1", text: $state.llmBaseURL)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 11.5, design: .monospaced))
                }
                GridRow {
                    Text("Model").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                    TextField("your-vision-model", text: $state.model)
                        .textFieldStyle(.roundedBorder)
                        .font(.system(size: 11.5, design: .monospaced))
                }
                GridRow {
                    Text("LLM Key").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                    HStack(spacing: 6) {
                        SecureField(state.hasSavedLLMToken ? "Saved (paste to replace)" : "sk-...", text: $state.llmTokenInput)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 11.5, design: .monospaced))
                        if state.hasSavedLLMToken {
                            Image(systemName: "checkmark.circle.fill")
                                .font(.system(size: 11))
                                .foregroundStyle(P.landed)
                            Button("Clear") { state.clearLLMToken() }
                                .font(.system(size: 10.5))
                                .foregroundStyle(.secondary)
                                .buttonStyle(.plain)
                        }
                    }
                }
            }

            Divider().opacity(0.35)

            HStack {
                Text("SPEECH / ASR")
                    .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(.secondary)
                Spacer()
                Picker("", selection: $state.asrMode) {
                    Text("Built-in Local").tag("local")
                    Text("Remote API").tag("http")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .controlSize(.small)
                .frame(width: 196)
            }

            if state.asrMode == "local" {
                HStack(spacing: 6) {
                    Image(systemName: "waveform.circle.fill")
                        .font(.system(size: 12))
                        .foregroundStyle(P.landed)
                    Text("SenseVoice-Small int8 · On-device streaming (~20ms, no API key needed)")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                }
            } else {
                Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 6) {
                    GridRow {
                        Text("ASR URL").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                        TextField("https://api.siliconflow.cn/v1/audio/transcriptions", text: $state.asrEndpoint)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 11.5, design: .monospaced))
                    }
                    GridRow {
                        Text("ASR Model").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                        TextField("FunAudioLLM/SenseVoiceSmall", text: $state.asrModel)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 11.5, design: .monospaced))
                    }
                    GridRow {
                        Text("ASR Key").font(.system(size: 11, weight: .medium)).foregroundStyle(.secondary)
                        HStack(spacing: 6) {
                            SecureField(state.hasSavedASRToken ? "Saved (paste to replace)" : "sk-... (independent ASR key)", text: $state.asrTokenInput)
                                .textFieldStyle(.roundedBorder)
                                .font(.system(size: 11.5, design: .monospaced))
                            if state.hasSavedASRToken {
                                Image(systemName: "checkmark.circle.fill")
                                    .font(.system(size: 11))
                                    .foregroundStyle(P.landed)
                                Button("Clear") { state.clearASRToken() }
                                    .font(.system(size: 10.5))
                                    .foregroundStyle(.secondary)
                                    .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }

            HStack {
                Button("All Settings...") { drawer = .none; openSettings() }
                    .font(.system(size: 11.5)).foregroundStyle(.secondary).buttonStyle(.plain)
                Spacer()
                Button("Save & Apply") { state.brainSettingsChanged() }
                    .buttonStyle(PrimaryButton())
            }
        }
        .padding(14)
        .frame(width: barWidth)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(.regularMaterial)
                .shadow(color: Color.black.opacity(0.20), radius: 10, y: 4)
        )
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(P.canopy.opacity(0.58), lineWidth: 1.4))
    }

    // MARK: - Activity & Recent Runs Drawer

    var activityDrawerCard: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Text(state.current != nil ? "ACTIVE TASK" : "RECENT RUNS")
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .foregroundStyle(P.canopy)
                Spacer()
                Button("Full History") { drawer = .none; openHistory() }
                    .font(.system(size: 11, weight: .medium)).foregroundStyle(P.canopy).buttonStyle(.plain)
                Button { NSApp.terminate(nil) } label: {
                    Text("Quit").font(.system(size: 11, weight: .medium)).foregroundStyle(P.cutaway)
                }
                .buttonStyle(.plain)
                .padding(.leading, 8)
                Button { drawer = .none } label: {
                    Image(systemName: "xmark").font(.system(size: 10, weight: .semibold)).foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .padding(.leading, 4)
            }

            if let t = state.current {
                VStack(alignment: .leading, spacing: 5) {
                    Text(t.title).font(.system(size: 12.5, weight: .semibold)).lineLimit(1)
                    ForEach(t.steps.suffix(4)) { s in
                        HStack(spacing: 7) {
                            StepGlyph(status: s.status)
                            Text(s.text).font(.system(size: 11.5)).lineLimit(1)
                            Spacer()
                            if s.totalMs > 0 {
                                Text(String(format: "%.1fs", s.totalMs / 1000))
                                    .font(.system(size: 10.5, design: .monospaced)).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
            } else if state.recent.isEmpty {
                Text("No runs yet — speak or type below to get started.")
                    .font(.system(size: 12)).foregroundStyle(.secondary)
            } else {
                ForEach(state.recent.prefix(4)) { t in
                    HStack(spacing: 8) {
                        Circle().fill(t.landed ? P.landed : P.cutaway).frame(width: 6, height: 6)
                        Text(t.title).font(.system(size: 12)).lineLimit(1).truncationMode(.middle)
                        Spacer()
                        Text(ago(t.started)).font(.system(size: 10.5, design: .monospaced)).foregroundStyle(.secondary)
                    }
                }
            }

            HStack(spacing: 12) {
                Text("⌃Space Voice · ⌥Space Show/Hide Bar · Esc×2 Pause")
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(.secondary)
                Spacer()
            }
            .padding(.top, 2)
        }
        .padding(14)
        .frame(width: barWidth)
        .background(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(.regularMaterial)
                .shadow(color: Color.black.opacity(0.20), radius: 10, y: 4)
        )
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(P.canopy.opacity(0.58), lineWidth: 1.4))
    }

    func ago(_ d: Date) -> String {
        let s = Date().timeIntervalSince(d)
        if s < 60 { return "now" }
        if s < 3600 { return "\(max(1, Int(s / 60)))m" }
        if s < 86400 { return "\(Int(s / 3600))h" }
        let f = DateFormatter(); f.dateFormat = "EEE"; return f.string(from: d)
    }
}

/// Compact 4-bar animated waveform inside the Mini-Skydive Floating Bar.
private struct BarWaveform: View {
    let speaking: Bool
    let level: Double
    let color: Color

    var body: some View {
        TimelineView(.animation(minimumInterval: 0.08)) { ctx in
            let t = ctx.date.timeIntervalSinceReferenceDate
            HStack(spacing: 2.2) {
                ForEach(0..<4, id: \.self) { i in
                    let w: [Double] = [0.55, 1.0, 0.82, 0.50]
                    let wave = 0.28 + 0.24 * abs(sin(t * (speaking ? 10.0 : 3.2) + Double(i) * 1.1))
                    let boost = min(1.0, level * 1.7 + (speaking ? 0.42 : 0.0))
                    let h = max(4, min(16, (wave + boost * 0.72) * w[i] * 16))
                    Capsule().fill(color).frame(width: 2.4, height: h)
                }
            }
        }
    }
}
