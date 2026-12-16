import SwiftUI

/// Mini-Skydive orbital ring silhouette used across app icons and indicators.
public struct DropShape: Shape {
    public init() {}
    public func path(in rect: CGRect) -> Path {
        let inset = rect.width * 0.10
        return Path(ellipseIn: rect.insetBy(dx: inset, dy: inset))
    }
}

/// Accent color resolver for Mini-Skydive status phases (`Action`, `Planning`, `Search`, `Tool`, `Listening`).
public func openSkydivePhaseColor(state: BuddyState, text: String) -> Color {
    let lower = text.lowercased()
    if lower.contains("plan") || state == .thinking {
        return Color(red: 0.545, green: 0.361, blue: 0.965) // Violet
    }
    if lower.contains("search") {
        return Color(red: 0.024, green: 0.714, blue: 0.831) // Cyan
    }
    if lower.contains("tool") {
        return Color(red: 0.063, green: 0.725, blue: 0.506) // Emerald
    }
    if lower.contains("action") || state == .working {
        return Color(red: 0.388, green: 0.400, blue: 0.945) // Electric Indigo
    }
    switch state {
    case .listening: return Color(red: 0.133, green: 0.827, blue: 0.933) // Bright Cyan
    case .waiting, .paused: return Theme.Palette.hold
    case .error: return Theme.Palette.cutaway
    case .done: return Theme.Palette.landed
    default: return Theme.Palette.canopy
    }
}

/// Compact animated orbital emblem rendered inside the Mini-Skydive Dynamic Island HUD.
public struct BuddyView: View {
    public let state: BuddyState
    public var micLevel: Double = 0
    public var time: Double = 0
    public var breath: Double = 0
    public var burst: Double? = nil
    public var phaseText: String = ""

    public init(state: BuddyState, micLevel: Double = 0, time: Double = 0, breath: Double = 0, burst: Double? = nil, phaseText: String = "") {
        self.state = state
        self.micLevel = micLevel
        self.time = time
        self.breath = breath
        self.burst = burst
        self.phaseText = phaseText
    }

    public var body: some View {
        let accent = openSkydivePhaseColor(state: state, text: phaseText)
        let reduce = Theme.Motion.reduce
        ZStack {
            // Subtle ambient ring
            Circle()
                .fill(accent.opacity(0.16))
                .frame(width: 22, height: 22)

            if state == .listening {
                // Live 3-bar acoustic waveform inside the island
                HStack(spacing: 2) {
                    ForEach(0..<3, id: \.self) { idx in
                        let w = idx == 1 ? 1.0 : 0.65
                        let wave = reduce ? 0.55 : (0.35 + 0.30 * abs(sin(time * 5.2 + Double(idx) * 1.15)))
                        let h = max(4, min(13, (wave + micLevel * 0.85) * 13 * w))
                        Capsule()
                            .fill(accent)
                            .frame(width: 2.3, height: h)
                    }
                }
            } else if state == .paused || state == .waiting {
                Image(systemName: "pause.fill")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(accent)
            } else if state == .error {
                Image(systemName: "exclamationmark")
                    .font(.system(size: 9.5, weight: .black))
                    .foregroundStyle(accent)
            } else if state == .done {
                Image(systemName: "checkmark")
                    .font(.system(size: 9, weight: .bold))
                    .foregroundStyle(accent)
            } else {
                // Spinning luminous orbital arc for Action / Planning / Search / Tool
                Circle()
                    .stroke(accent.opacity(0.28), lineWidth: 1.8)
                    .frame(width: 15, height: 15)
                Circle()
                    .trim(from: 0.0, to: 0.36)
                    .stroke(
                        AngularGradient(colors: [accent.opacity(0.1), accent, .white], center: .center),
                        style: StrokeStyle(lineWidth: 2.0, lineCap: .round)
                    )
                    .frame(width: 15, height: 15)
                    .rotationEffect(.degrees(reduce ? 0 : (time * 260).truncatingRemainder(dividingBy: 360)))
                Circle()
                    .fill(.white)
                    .frame(width: 3.5, height: 3.5)
            }
        }
        .frame(width: 22, height: 22)
        .accessibilityHidden(true)
    }
}

/// Mini-Skydive Obsidian Dynamic Island status dock (anchored top-center, never chases cursor).
public struct LabelPill: View {
    public let state: BuddyState
    public let text: String
    public var time: Double = 0
    public var micLevel: Double = 0
    public var onStop: () -> Void

    public init(state: BuddyState, text: String, time: Double = 0, micLevel: Double = 0, onStop: @escaping () -> Void) {
        self.state = state
        self.text = text
        self.time = time
        self.micLevel = micLevel
        self.onStop = onStop
    }

    public var body: some View {
        let accent = openSkydivePhaseColor(state: state, text: text)
        let displayWord = text.isEmpty ? state.word : text

        HStack(spacing: 9) {
            BuddyView(state: state, micLevel: micLevel, time: time, phaseText: displayWord)

            HStack(spacing: 6) {
                Text("Mini-Skydive")
                    .font(.system(size: 11.5, weight: .semibold, design: .rounded))
                    .foregroundStyle(Color.white.opacity(0.88))

                Text(displayWord.uppercased())
                    .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(accent)
                    .padding(.horizontal, 6.5)
                    .padding(.vertical, 2.5)
                    .background(Capsule().fill(accent.opacity(0.16)))
                    .overlay(Capsule().stroke(accent.opacity(0.45), lineWidth: 0.7))
            }

            Button(action: onStop) {
                ZStack {
                    Circle().fill(Color.white.opacity(0.10))
                    RoundedRectangle(cornerRadius: 1.5)
                        .fill(Color.white.opacity(0.90))
                        .frame(width: 7, height: 7)
                }
                .frame(width: 20, height: 20)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Stop Mini-Skydive")
        }
        .padding(.leading, 8)
        .padding(.trailing, 7)
        .frame(height: 34)
        .background(
            Capsule()
                .fill(Theme.Palette.islandFill)
                .shadow(color: Color.black.opacity(0.36), radius: 14, y: 6)
                .shadow(color: accent.opacity(0.22), radius: 8, y: 2)
        )
        .overlay(
            Capsule()
                .stroke(
                    LinearGradient(
                        colors: [accent.opacity(0.65), Color.white.opacity(0.16), accent.opacity(0.25)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: 1.0
                )
        )
        .fixedSize()
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Mini-Skydive, \(displayWord)")
    }
}

/// Obsidian confirmation capsule replacing the island when a risky action asks approval.
public struct ConfirmPill: View {
    public let summary: String
    public let remaining: Double
    public let total: Double
    public var hovering = false
    public var onApprove: () -> Void
    public var onCancel: () -> Void

    public init(summary: String, remaining: Double, total: Double, hovering: Bool = false,
                onApprove: @escaping () -> Void, onCancel: @escaping () -> Void)
    {
        self.summary = summary
        self.remaining = remaining
        self.total = total
        self.hovering = hovering
        self.onApprove = onApprove
        self.onCancel = onCancel
    }

    public var body: some View {
        let secs = Int(remaining.rounded(.up))
        HStack(spacing: 9) {
            ZStack {
                Circle().stroke(Color.white.opacity(0.15), lineWidth: 2.2)
                Circle().trim(from: 0, to: total > 0 ? remaining / total : 0)
                    .stroke(Theme.Palette.hold, style: StrokeStyle(lineWidth: 2.2, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Text("\(secs)").font(Theme.Typography.monoStrong).foregroundStyle(.white)
            }
            .frame(width: 22, height: 22)
            Text(summary).font(Theme.Typography.label).foregroundStyle(.white).lineLimit(1)
            Text("\(secs)s").font(Theme.Typography.callout.monospacedDigit()).foregroundStyle(Color.white.opacity(0.65))
            Rectangle().fill(Color.white.opacity(0.18)).frame(width: 0.5, height: 18)
            Button("Cancel", action: onCancel)
                .buttonStyle(PillTextButton(color: .white, filled: true))
                .keyboardShortcut(.cancelAction)
            Button("Run Now", action: onApprove)
                .buttonStyle(PillTextButton(color: Theme.Palette.sky, filled: false))
                .keyboardShortcut(.defaultAction)
        }
        .padding(.horizontal, 10)
        .frame(height: 38)
        .background(
            Capsule()
                .fill(Theme.Palette.islandFill)
                .shadow(color: Color.black.opacity(0.40), radius: 16, y: 6)
        )
        .overlay(Capsule().stroke(Theme.Palette.hold.opacity(0.65), lineWidth: 1.0))
        .fixedSize()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Mini-Skydive wants to \(summary.lowercased()) in \(secs) seconds")
        .accessibilityAction(named: "Cancel", onCancel)
        .accessibilityAction(named: "Run Now", onApprove)
    }
}

struct PillTextButton: ButtonStyle {
    let color: Color
    let filled: Bool
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Theme.Typography.label)
            .foregroundStyle(color)
            .padding(.horizontal, 9)
            .frame(height: 24)
            .background(Capsule().fill(filled ? Color.white.opacity(configuration.isPressed ? 0.22 : 0.12) : .clear))
            .contentShape(Capsule())
    }
}

/// Sleek Obsidian Glass notification card anchored directly beneath the Mini-Skydive Island (no comic tail).
public struct SpeechBubble: View {
    public let bubble: BuddyModel.Bubble
    public let time: Double
    public let tailOnLeft: Bool

    public init(bubble: BuddyModel.Bubble, time: Double, tailOnLeft: Bool = true) {
        self.bubble = bubble
        self.time = time
        self.tailOnLeft = tailOnLeft
    }

    public var body: some View {
        let count = max(0, min(bubble.text.count, bubble.visible(at: time)))
        let shown = String(bubble.text.prefix(count))
        let isTranscript = bubble.style == .transcript
        let accent = isTranscript ? Theme.Palette.sky : Theme.Palette.canopyHi
        let maxW: CGFloat = isTranscript ? 360 : 480

        VStack(alignment: .leading, spacing: 5) {
            HStack(spacing: 6) {
                Circle()
                    .fill(accent)
                    .frame(width: 5.5, height: 5.5)
                    .shadow(color: accent.opacity(0.8), radius: 3)
                Text(isTranscript ? "LIVE VOICE" : "MINI-SKYDIVE")
                    .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(accent)
                Spacer(minLength: 0)
            }

            HStack(alignment: .top, spacing: 2) {
                Text(shown)
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(isTranscript ? Color.white.opacity(0.86) : Color.white.opacity(0.96))
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                if isTranscript {
                    Rectangle()
                        .fill(Theme.Palette.sky)
                        .frame(width: 1.8, height: 15)
                        .opacity(time.truncatingRemainder(dividingBy: 0.9) < 0.45 ? 1 : 0)
                }
            }
            .lineLimit(isTranscript ? 3 : 18)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .frame(minWidth: 200, maxWidth: maxW, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .background(
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .fill(Theme.Palette.islandFill)
                .shadow(color: Color.black.opacity(0.38), radius: 18, y: 8)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 15, style: .continuous)
                .stroke(
                    LinearGradient(
                        colors: [accent.opacity(0.55), Color.white.opacity(0.12)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: 0.9
                )
        )
        .opacity(bubble.opacity(at: time))
        .offset(y: -4 * (1 - bubble.opacity(at: time)))
        .accessibilityHidden(true)
    }
}
