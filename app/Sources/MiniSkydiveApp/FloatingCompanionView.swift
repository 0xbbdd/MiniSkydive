import MiniSkydiveKit
import SwiftUI

/// Sleek minimalist Skydive-style draggable floating capsule (`560pt`) with upward-expanding
/// reply cards and quick Ink / API / Activity drawers.
struct FloatingCompanionView: View {
    @ObservedObject var vm: MiniSkydiveViewModel
    var openSettings: () -> Void
    var openHistory: () -> Void
    var onHeightChange: (CGFloat) -> Void

    @FocusState private var inputFocused: Bool
    @State private var drawer: DrawerKind = .none

    enum DrawerKind { case none, ink, api, activity }

    private let barWidth: CGFloat = 560

    // High-contrast Obsidian Glass palette
    private let glassFill = Color(red: 0.08, green: 0.10, blue: 0.14).opacity(0.92)
    private let cardBorder = Color.white.opacity(0.24)
    private let accentSky = Color(red: 0.22, green: 0.74, blue: 0.97)
    private let accentMint = Color(red: 0.16, green: 0.78, blue: 0.56)
    private let accentAmber = Color(red: 0.96, green: 0.65, blue: 0.14)
    private let accentRose = Color(red: 0.96, green: 0.28, blue: 0.42)
    private let accentPurple = Color(red: 0.68, green: 0.44, blue: 0.98)

    var body: some View {
        VStack(alignment: .center, spacing: 10) {
            if let note = vm.connectionNote, vm.connection != .connected {
                connectionBanner(note)
            }

            if let b = vm.bubble, !b.usesScreenCaption {
                bubbleCard(b)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            switch drawer {
            case .none:
                EmptyView()
            case .ink:
                inkDrawer
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            case .api:
                apiDrawer
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            case .activity:
                activityDrawer
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }

            mainCapsule
        }
        .padding(.horizontal, 18)
        .padding(.top, 12)
        .padding(.bottom, 14)
        .frame(width: barWidth + 36)
        .fixedSize(horizontal: false, vertical: true)
        .background(
            GeometryReader { geo in
                Color.clear
                    .onAppear { onHeightChange(geo.size.height) }
                    .onChange(of: geo.size.height) { _, h in onHeightChange(h) }
            }
        )
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: drawer)
        .animation(.spring(response: 0.24, dampingFraction: 0.86), value: vm.bubble?.id)
    }

    // MARK: - Phase Badge Info

    private var phaseMeta: (label: String, color: Color, busy: Bool) {
        switch vm.connection {
        case .offline: return ("OFFLINE", .gray, false)
        case .connecting: return ("SYNC", accentAmber, false)
        case .unreachable: return ("RETRY", accentRose, false)
        case .connected:
            if vm.isSpeaking {
                return ("HEARING", accentSky, false)
            }
            let busy = vm.activeTask != nil || vm.phase == .working
            let word = vm.phaseLabel.trimmingCharacters(in: .whitespacesAndNewlines)
            if !vm.liveEnabled && !busy {
                return ("PAUSED", accentAmber, false)
            }
            let lower = word.lowercased()
            if lower.contains("plan") || lower.contains("think") {
                return (word.uppercased(), accentPurple, true)
            }
            if lower.contains("search") || lower.contains("recall") {
                return (word.uppercased(), accentSky, true)
            }
            if lower.contains("tool") || lower.contains("bash") {
                return (word.uppercased(), accentAmber, true)
            }
            if lower.contains("action") || busy {
                return ((word.isEmpty ? "ACTION" : word.uppercased()), accentSky, true)
            }
            return vm.liveEnabled ? ("LIVE", accentMint, false) : ("PAUSED", accentAmber, false)
        }
    }

    // MARK: - Main Slim Capsule

    private var mainCapsule: some View {
        let meta = phaseMeta
        let hasDraft = !vm.draftText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty

        return HStack(spacing: 10) {
            // Live voice toggle + animated waveform
            Button {
                if vm.liveEnabled {
                    vm.stopCurrentTask()
                    vm.setLive(false)
                } else {
                    vm.setLive(true)
                }
            } label: {
                HStack(spacing: 7) {
                    ZStack {
                        Circle()
                            .fill(vm.liveEnabled ? meta.color.opacity(0.20) : Color.white.opacity(0.08))
                            .frame(width: 30, height: 30)
                        if vm.liveEnabled {
                            LiveWaveformBars(speaking: vm.isSpeaking, level: vm.micLevel, color: meta.color)
                        } else {
                            Image(systemName: "mic.slash.fill")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(.white.opacity(0.65))
                        }
                    }
                    Text(meta.label)
                        .font(.system(size: 10, weight: .bold, design: .rounded))
                        .foregroundStyle(meta.color)
                        .tracking(0.5)
                        .lineLimit(1)
                }
                .padding(.leading, 4)
                .padding(.trailing, 8)
                .padding(.vertical, 4)
                .background(
                    Capsule()
                        .fill(Color.white.opacity(0.06))
                        .overlay(Capsule().stroke(meta.color.opacity(0.32), lineWidth: 1))
                )
            }
            .buttonStyle(.plain)
            .help(vm.liveEnabled ? "Pause 7×24 voice & screen watch (⌃Space)" : "Resume 7×24 voice & screen watch (⌃Space)")

            // Inline prompt field
            TextField("Ask MiniSkydive or speak anytime…", text: $vm.draftText)
                .textFieldStyle(.plain)
                .font(.system(size: 13.5, weight: .regular))
                .foregroundStyle(.white)
                .focused($inputFocused)
                .onSubmit { vm.submitDraft() }

            // Stop or Send button
            if meta.busy {
                Button {
                    vm.stopCurrentTask()
                } label: {
                    Image(systemName: "stop.fill")
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(.white)
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(accentRose))
                }
                .buttonStyle(.plain)
                .help("Stop current task (Esc)")
            } else if hasDraft {
                Button {
                    vm.submitDraft()
                } label: {
                    Image(systemName: "arrow.up")
                        .font(.system(size: 12, weight: .bold))
                        .foregroundStyle(.black)
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(accentSky))
                }
                .buttonStyle(.plain)
                .help("Send command")
            }

            Divider()
                .frame(height: 18)
                .background(Color.white.opacity(0.18))

            // Quick drawer icon buttons: Ink, API, Activity, Settings
            iconButton(
                systemName: vm.overlay.model.drawModeActive ? "paintbrush.pointed.fill" : "paintbrush",
                active: drawer == .ink || vm.overlay.model.drawModeActive,
                tint: accentSky,
                tip: "Draw on screen & captions (⌥D)"
            ) {
                drawer = (drawer == .ink) ? .none : .ink
            }

            iconButton(
                systemName: "key.horizontal",
                active: drawer == .api,
                tint: accentMint,
                tip: "Configure Vision LLM & ASR API"
            ) {
                drawer = (drawer == .api) ? .none : .api
                if drawer == .api {
                    Task { await vm.syncConfigFromBackend() }
                }
            }

            iconButton(
                systemName: "clock.arrow.circlepath",
                active: drawer == .activity,
                tint: accentPurple,
                tip: "Recent tasks & memory"
            ) {
                drawer = (drawer == .activity) ? .none : .activity
            }

            iconButton(
                systemName: "gearshape",
                active: false,
                tint: .white,
                tip: "Open full settings"
            ) {
                openSettings()
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .frame(width: barWidth, height: 52)
        .background(
            Capsule()
                .fill(glassFill)
                .overlay(Capsule().stroke(cardBorder, lineWidth: 1.1))
                .shadow(color: .black.opacity(0.45), radius: 16, y: 6)
        )
    }

    private func iconButton(
        systemName: String,
        active: Bool,
        tint: Color,
        tip: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 13.5, weight: .medium))
                .foregroundStyle(active ? tint : .white.opacity(0.78))
                .frame(width: 28, height: 28)
                .background(
                    Circle().fill(active ? tint.opacity(0.18) : Color.clear)
                )
        }
        .buttonStyle(.plain)
        .help(tip)
    }

    // MARK: - Connection Alert

    private func connectionBanner(_ note: String) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "wifi.exclamationmark")
                .foregroundStyle(accentAmber)
            Text(note)
                .font(.system(size: 12))
                .foregroundStyle(.white.opacity(0.9))
                .lineLimit(2)
            Spacer()
            Button("Reconnect") {
                vm.bootAndConnect()
            }
            .buttonStyle(.borderedProminent)
            .controlSize(.mini)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 9)
        .frame(width: barWidth)
        .background(cardSurface)
    }

    // MARK: - Live Transcript / Reply Card

    private func bubbleCard(_ b: LiveBubble) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(b.isTranscript ? "LIVE VOICE" : "MINISKYDIVE")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(b.isTranscript ? accentSky : accentMint)
                    .tracking(0.6)
                Spacer()
                Button {
                    vm.dismissBubble()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.55))
                }
                .buttonStyle(.plain)
            }
            ScrollView {
                Text(b.text)
                    .font(.system(size: 13))
                    .foregroundStyle(.white.opacity(0.95))
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxHeight: 160)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(width: barWidth)
        .background(cardSurface)
    }

    // MARK: - Ink Drawer

    private var inkDrawer: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("SCREEN INK & CAPTIONS")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(accentSky)
                Spacer()
                Button(vm.overlay.model.drawModeActive ? "Done Drawing" : "Draw on Screen (⌥D)") {
                    vm.overlay.toggleDrawMode()
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)

                Button("Clear (Esc)") {
                    vm.overlay.clearInk()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }

            HStack(spacing: 12) {
                Picker("Brush", selection: Binding(
                    get: { vm.overlay.model.inkTool },
                    set: { vm.overlay.setDrawMode(vm.overlay.model.drawModeActive, tool: $0) }
                )) {
                    Text("Pen").tag(InkToolKind.pen)
                    Text("Marker").tag(InkToolKind.marker)
                }
                .pickerStyle(.segmented)
                .frame(width: 150)

                HStack(spacing: 6) {
                    ForEach(InkPalette.names, id: \.self) { name in
                        Button {
                            vm.overlay.setDrawMode(vm.overlay.model.drawModeActive, color: name)
                        } label: {
                            Circle()
                                .fill(InkPalette.swiftUIColor(name))
                                .frame(width: 16, height: 16)
                                .overlay(
                                    Circle().stroke(
                                        vm.overlay.model.inkColor == name ? Color.white : Color.clear,
                                        lineWidth: 2
                                    )
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }

                Spacer()

                Toggle("Bottom Captions", isOn: $vm.routeRepliesToCaptions)
                    .toggleStyle(.switch)
                    .controlSize(.mini)
                    .foregroundStyle(.white.opacity(0.85))
            }
        }
        .padding(14)
        .frame(width: barWidth)
        .background(cardSurface)
    }

    // MARK: - Quick API & Model Drawer

    private var apiDrawer: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("API & MODEL CONFIGURATION")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(accentMint)
                Spacer()
                if let banner = vm.configBanner {
                    Text(banner)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(banner.hasPrefix("Saved") ? accentMint : accentRose)
                }
            }

            Group {
                drawerField("Vision URL", text: $vm.llmBaseURL, placeholder: "https://api.example.com/v1")
                drawerField("Vision Model", text: $vm.llmModel, placeholder: "your-vision-model")
                drawerSecureField(
                    "Vision Key",
                    text: $vm.llmTokenInput,
                    placeholder: vm.hasSavedLLMToken ? "Saved (paste to replace)" : "sk-...",
                    hasSaved: vm.hasSavedLLMToken,
                    onClear: { vm.applyConfig(clearLLMToken: true) }
                )
            }

            Divider().background(Color.white.opacity(0.16))

            HStack {
                Text("ASR Engine")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.78))
                    .frame(width: 82, alignment: .leading)
                Picker("", selection: $vm.asrMode) {
                    Text("Built-in Local (SenseVoice int8)").tag("local")
                    Text("Remote API").tag("http")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
            }

            if vm.asrMode == "local" {
                Text("On-device SenseVoice-Small int8 (~20ms partial streaming, zero ASR API key needed).")
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.65))
            } else {
                drawerField("ASR URL", text: $vm.asrEndpoint, placeholder: "https://api.siliconflow.cn/v1/audio/transcriptions")
                drawerField("ASR Model", text: $vm.asrModel, placeholder: "FunAudioLLM/SenseVoiceSmall")
                drawerSecureField(
                    "ASR Key",
                    text: $vm.asrTokenInput,
                    placeholder: vm.hasSavedASRToken ? "Saved (paste to replace)" : "Independent ASR key",
                    hasSaved: vm.hasSavedASRToken,
                    onClear: { vm.applyConfig(clearASRToken: true) }
                )
            }

            HStack {
                Button("Full Settings…") {
                    drawer = .none
                    openSettings()
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                Spacer()

                Button(vm.isSavingConfig ? "Applying…" : "Save & Apply") {
                    vm.applyConfig()
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.small)
                .disabled(vm.isSavingConfig)
            }
        }
        .padding(14)
        .frame(width: barWidth)
        .background(cardSurface)
    }

    private func drawerField(_ label: String, text: Binding<String>, placeholder: String) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(.white.opacity(0.78))
                .frame(width: 82, alignment: .leading)
            TextField(placeholder, text: text)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12, design: .monospaced))
        }
    }

    private func drawerSecureField(
        _ label: String,
        text: Binding<String>,
        placeholder: String,
        hasSaved: Bool,
        onClear: @escaping () -> Void
    ) -> some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(.white.opacity(0.78))
                .frame(width: 82, alignment: .leading)
            SecureField(placeholder, text: text)
                .textFieldStyle(.roundedBorder)
                .font(.system(size: 12, design: .monospaced))
            if hasSaved {
                Button("Clear", action: onClear)
                    .buttonStyle(.borderless)
                    .font(.system(size: 11))
                    .foregroundStyle(accentRose)
            }
        }
    }

    // MARK: - Activity Drawer

    private var activityDrawer: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("RECENT RUNS")
                    .font(.system(size: 10, weight: .bold, design: .rounded))
                    .foregroundStyle(accentPurple)
                Spacer()
                Button("Open History…") {
                    drawer = .none
                    openHistory()
                }
                .buttonStyle(.borderless)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(accentSky)
            }

            if vm.tasks.isEmpty {
                Text("No runs yet in this session. Speak or type a command to begin.")
                    .font(.system(size: 12))
                    .foregroundStyle(.white.opacity(0.6))
                    .padding(.vertical, 6)
            } else {
                ForEach(vm.tasks.prefix(5)) { task in
                    HStack(spacing: 8) {
                        Circle()
                            .fill(task.isActive ? accentSky : (task.state == "done" ? accentMint : accentAmber))
                            .frame(width: 7, height: 7)
                        Text(task.title)
                            .font(.system(size: 12.5))
                            .foregroundStyle(.white.opacity(0.92))
                            .lineLimit(1)
                        Spacer()
                        Text(task.state.uppercased())
                            .font(.system(size: 9.5, weight: .semibold, design: .rounded))
                            .foregroundStyle(.white.opacity(0.55))
                    }
                    .padding(.vertical, 2)
                }
            }
        }
        .padding(14)
        .frame(width: barWidth)
        .background(cardSurface)
    }

    private var cardSurface: some View {
        RoundedRectangle(cornerRadius: 16, style: .continuous)
            .fill(glassFill)
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .stroke(cardBorder, lineWidth: 1.0)
            )
            .shadow(color: .black.opacity(0.42), radius: 14, y: 6)
    }
}

/// Compact 4-bar real-time audio waveform inside the Floating Bar live toggle.
struct LiveWaveformBars: View {
    let speaking: Bool
    let level: Float
    let color: Color

    var body: some View {
        HStack(spacing: 2) {
            ForEach(0..<4, id: \.self) { idx in
                let scale: CGFloat = {
                    let weights: [CGFloat] = [0.55, 1.0, 0.85, 0.60]
                    let amp = speaking ? max(0.35, CGFloat(level)) : max(0.18, CGFloat(level) * 0.6)
                    return max(4, min(16, 4 + 12 * amp * weights[idx]))
                }()
                Capsule()
                    .fill(color)
                    .frame(width: 2.5, height: scale)
            }
        }
        .animation(.easeOut(duration: 0.08), value: level)
    }
}
