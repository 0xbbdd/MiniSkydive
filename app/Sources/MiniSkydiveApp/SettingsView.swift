import MiniSkydiveClient
import MiniSkydiveCore
import SwiftUI

/// Settings: 700 x 520, sidebar + grouped forms (opens directly to API & Model configuration).
struct SettingsView: View {
    enum Pane: String, CaseIterable, Identifiable {
        case models = "API & Model", general = "General", voice = "Voice", safety = "Safety", shortcuts = "Shortcuts", privacy = "Privacy", about = "About"
        var id: String { rawValue }
        var icon: (String, Color) {
            switch self {
            case .models: return ("key.horizontal.fill", P.sky)
            case .general: return ("gearshape.fill", .gray)
            case .voice: return ("mic.fill", P.canopy)
            case .safety: return ("shield.fill", P.hold)
            case .shortcuts: return ("command", .gray)
            case .privacy: return ("lock.fill", P.landed)
            case .about: return ("info", .gray)
            }
        }
    }

    @ObservedObject var state: AppState
    @State var pane: Pane? = .models

    var body: some View {
        NavigationSplitView {
            List(Pane.allCases, selection: $pane) { p in
                Label {
                    Text(p.rawValue).font(T.body)
                } icon: {
                    Image(systemName: p.icon.0).font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
                        .frame(width: 20, height: 20)
                        .background(RoundedRectangle(cornerRadius: 5).fill(p.icon.1.opacity(0.85)))
                }
                .tag(p)
            }
            .navigationSplitViewColumnWidth(170)
        } detail: {
            Group {
                switch pane ?? .models {
                case .models: models
                case .general: general
                case .safety: safety
                case .privacy: privacy
                case .shortcuts: shortcuts
                case .voice: voice
                case .about: about
                }
            }
            .formStyle(.grouped)
            .toggleStyle(CanopySwitch())
            .safeAreaInset(edge: .top, spacing: 0) {
                Text((pane ?? .models).rawValue).font(T.title).foregroundStyle(P.ink)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 20).padding(.top, 14)
            }
        }
        .tint(P.canopy)
        .frame(width: 700, height: 520)
    }

    var models: some View {
        Form {
            Section(header: FormHeader("Vision Reasoning LLM (OpenAI-Compatible)")) {
                LabeledContent("API Base URL") {
                    TextField("https://api.example.com/v1", text: $state.llmBaseURL)
                        .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 310)
                        .onSubmit { state.brainSettingsChanged() }
                }
                LabeledContent("Model") {
                    TextField("your-vision-model", text: $state.model)
                        .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 310)
                        .onSubmit { state.brainSettingsChanged() }
                }
                LabeledContent("Vision LLM API Key") {
                    HStack(spacing: 8) {
                        SecureField(state.hasSavedLLMToken ? "Saved in Keychain (paste to replace)" : "sk-...", text: $state.llmTokenInput)
                            .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 220)
                            .onSubmit { state.brainSettingsChanged() }
                        if state.hasSavedLLMToken {
                            Image(systemName: "checkmark.circle.fill").foregroundStyle(P.landed)
                                .help("Vision LLM API Key saved in login Keychain")
                            Button("Clear") { state.clearLLMToken() }
                                .buttonStyle(.borderless)
                                .font(T.caption)
                        }
                    }
                }
            }

            Section(header: FormHeader("Speech Recognition / ASR")) {
                Picker("ASR Engine", selection: $state.asrMode) {
                    Text("Built-in Local (SenseVoice-Small int8)").tag("local")
                    Text("Remote OpenAI-Compatible API").tag("http")
                }
                .pickerStyle(.segmented)
                .onChange(of: state.asrMode) { _, _ in state.brainSettingsChanged() }

                if state.asrMode == "local" {
                    Text("Runs SenseVoice-Small int8 locally on-device (~20ms partial streaming, zero API key required).")
                        .font(T.callout).foregroundStyle(P.ink2)
                } else {
                    LabeledContent("ASR Endpoint") {
                        TextField("https://api.siliconflow.cn/v1/audio/transcriptions", text: $state.asrEndpoint)
                            .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 310)
                            .onSubmit { state.brainSettingsChanged() }
                    }
                    LabeledContent("ASR Model") {
                        TextField("FunAudioLLM/SenseVoiceSmall", text: $state.asrModel)
                            .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 310)
                            .onSubmit { state.brainSettingsChanged() }
                    }
                    LabeledContent("ASR API Key") {
                        HStack(spacing: 8) {
                            SecureField(state.hasSavedASRToken ? "Saved in Keychain (paste to replace)" : "sk-... (independent ASR key)", text: $state.asrTokenInput)
                                .font(T.mono).textFieldStyle(.roundedBorder).frame(width: 220)
                                .onSubmit { state.brainSettingsChanged() }
                            if state.hasSavedASRToken {
                                Image(systemName: "checkmark.circle.fill").foregroundStyle(P.landed)
                                    .help("ASR API Key saved in login Keychain")
                                Button("Clear") { state.clearASRToken() }
                                    .buttonStyle(.borderless)
                                    .font(T.caption)
                            }
                        }
                    }
                }
                HStack {
                    if let banner = state.configSaveBanner {
                        Label(banner, systemImage: "checkmark.circle.fill")
                            .font(T.callout).foregroundStyle(P.landed)
                    } else {
                        Text("Tokens are stored in your macOS login Keychain and applied live via /v1/config.")
                            .font(T.callout).foregroundStyle(P.ink2)
                    }
                    Spacer()
                    Button("Save & Apply") { state.brainSettingsChanged() }
                        .buttonStyle(.borderedProminent)
                }
            }

            brainConnectionSection
        }
    }

    var brainConnectionSection: some View {
        Section(header: FormHeader("Local Runtime")) {
            LabeledContent("Runtime WS") {
                HStack(spacing: 8) {
                    statusDot
                    TextField("", text: $state.brainURL).font(T.mono).textFieldStyle(.roundedBorder).frame(width: 230)
                    if case .unreachable = state.status { Button("Retry") { state.connect() } }
                }
            }
            if let note = state.brainNote {
                Text(note).font(T.callout).foregroundStyle(P.ink2).textSelection(.enabled)
            }
            Toggle(isOn: $state.autoStartBrain) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Start local runtime automatically")
                    Text("When nothing answers at a local URL, Mini-Skydive starts its backend automatically.")
                        .font(T.callout).foregroundStyle(P.ink2)
                }
            }
        }
    }

    var general: some View {
        Form {
            Section(header: FormHeader("Behaviour")) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack {
                        Text("Speed")
                        Spacer()
                        Text("Careful").font(T.caption).foregroundStyle(P.ink3)
                        Slider(value: $state.speed, in: 0...1, step: 0.5).frame(width: 150)
                        Text("Fast").font(T.caption).foregroundStyle(P.ink3)
                    }
                    Text("Careful waits for the screen to settle after every step.").font(T.callout).foregroundStyle(P.ink2)
                }
                Toggle("Show Dynamic Island HUD", isOn: $state.showBuddy)
                Toggle("Highlight active display", isOn: $state.followCursor)
                Toggle("Show replies in Liquid-Glass captions", isOn: $state.showScreenCaptions)
            }
            safetySection
        }
    }

    var safetySection: some View {
        Section(header: FormHeader("Safety")) {
            Toggle("Confirm before sending, deleting or paying", isOn: $state.confirmRisky)
            Stepper(value: $state.countdown, in: 1...10) {
                HStack { Text("Countdown"); Spacer(); Text("\(state.countdown) s").font(T.mono.monospacedDigit()).foregroundStyle(P.ink2) }
            }
            LabeledContent("Stop") { Text("Esc twice, always on").foregroundStyle(P.ink2) }
        }
    }

    var statusDot: some View {
        let (text, color): (String, Color) = {
            switch state.status {
            case .connected: return ("Connected", P.landed)
            case .connecting: return ("Connecting", P.hold)
            case .unreachable: return ("Not reachable", P.cutaway)
            case .off: return ("Not connected", P.ink3)
            }
        }()
        return HStack(spacing: 5) {
            Circle().fill(color).frame(width: 6, height: 6)
            Text(text).font(T.caption).foregroundStyle(P.ink2)
        }
    }

    var safety: some View { Form { safetySection } }

    var privacy: some View {
        Form {
            Section(header: FormHeader("What the model sees")) {
                Toggle("Let the assistant see its own window", isOn: $state.letModelSeeOwnWindow)
                Text("Off: hidden from the assistant's own vision while remaining visible in screen recordings.").font(T.callout).foregroundStyle(P.ink2)
            }
            Section(header: FormHeader("Permissions")) {
                permissionRow("Screen Recording", CGPreflightScreenCaptureAccess(), "Privacy_ScreenCapture")
                permissionRow("Accessibility", AXIsProcessTrusted(), "Privacy_Accessibility")
                permissionRow("Microphone", MicStreamer.permission == .authorized, "Privacy_Microphone")
            }
        }
    }

    func permissionRow(_ name: String, _ ok: Bool, _ pane: String) -> some View {
        LabeledContent(name) {
            HStack {
                Image(systemName: ok ? "checkmark.circle.fill" : "circle").foregroundStyle(ok ? P.landed : P.ink3)
                Button("Open") { PermissionsModel.open(pane) }
            }
        }
    }

    var shortcuts: some View {
        Form {
            Section(header: FormHeader("Keys")) {
                LabeledContent("Mute / resume voice") { Keycap(text: "⌃Space") }
                LabeledContent("Show / hide panel") { Keycap(text: "⌥Space") }
                LabeledContent("Toggle screen draw") { Keycap(text: "⌥D") }
                LabeledContent("Clear screen ink") { Keycap(text: "Esc") }
                LabeledContent("Stop everything") { Keycap(text: "Esc Esc") }
            }
        }
    }

    var voice: some View {
        Form {
            Section(header: FormHeader("Voice")) {
                LabeledContent("Microphone") { Text("System default").foregroundStyle(P.ink2) }
                LabeledContent("Listening mode") { Text("24/7 Always-On Voice Activity").foregroundStyle(P.ink2) }
                Text("Mini-Skydive listens continuously while Live is enabled — just speak and it acts immediately. Press ⌃Space anytime to mute.").font(T.callout).foregroundStyle(P.ink2)
            }
        }
    }

    var about: some View {
        Form {
            Section {
                HStack(spacing: 12) {
                    DropMark(size: 36)
                    VStack(alignment: .leading) {
                        Text("Mini-Skydive").font(T.title)
                        Text("You Speak, I Act — An open-source Skydive style desktop agent.").font(T.callout).foregroundStyle(P.ink2)
                    }
                }
            }
        }
    }
}
