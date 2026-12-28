import CoreGraphics
import Foundation
import Testing
@testable import MiniSkydiveKit

@Suite("MiniSkydiveKit Clean-Room Tests")
struct MiniSkydiveKitTests {

    @Test("Drive changes send explicit consent and invalidate queued desktop input")
    func driveModeChanges() {
        var mode = SessionDriveMode(enabled: false)
        #expect(mode.wireValue == "dry-run")
        #expect(mode.update(false) == nil)
        #expect(!mode.allows("drive", receivedAt: mode.revision))
        #expect(mode.allows("dry-run", receivedAt: mode.revision))

        let on = mode.update(true)
        #expect(on?["mode"] as? String == "drive")
        #expect(on?["drive_consent"] as? Bool == true)
        let queued = mode.revision
        #expect(mode.allows("drive", receivedAt: queued))

        let off = mode.update(false)
        #expect(off?["mode"] as? String == "dry-run")
        #expect(off?["drive_consent"] as? Bool == false)
        #expect(!mode.allows("drive", receivedAt: queued))
        _ = mode.update(true)
        #expect(!mode.allows("drive", receivedAt: queued))
    }

    @Test("MediaPacketCodec encodes and decodes big-endian >BdI headers accurately")
    func mediaPacketRoundTrip() {
        let payload = Data([0xDE, 0xAD, 0xBE, 0xEF])
        let encoded = MediaPacketCodec.encode(channel: .jpegFrame, timestamp: 12.345, sequence: 42, payload: payload)
        #expect(encoded.count == 13 + payload.count)

        let decoded = MediaPacketCodec.decodeHeader(encoded)
        #expect(decoded != nil)
        #expect(decoded?.channel == MediaChannel.jpegFrame.rawValue)
        #expect(abs((decoded?.timestamp ?? 0) - 12.345) < 1e-6)
        #expect(decoded?.sequence == 42)
        #expect(encoded.subdata(in: 13..<encoded.count) == payload)
    }

    @Test("BrainLauncher prefers embedded DMG Python, then legacy bootstrap, then brain.json, then ancestor venv")
    func brainLauncherResolutionOrder() {
        let allInOne = BrainLauncher.resolvePlan(
            bundlePath: "/Applications/MiniSkydive.app",
            supportDir: "/Users/test/Library/Application Support/Skydive-Agent",
            installRecord: nil,
            fileExists: { path in
                path == "/Applications/MiniSkydive.app/Contents/Resources/backend/config.toml"
                    || path == "/Applications/MiniSkydive.app/Contents/Resources/backend/python/bin/python3"
            }
        )
        #expect(allInOne?.pythonExecutable == "/Applications/MiniSkydive.app/Contents/Resources/backend/python/bin/python3")
        #expect(allInOne?.workingDirectory == "/Users/test/Library/Application Support/Skydive-Agent")
        #expect(allInOne?.bootstrapScript == nil)

        let embedded = BrainLauncher.resolvePlan(
            bundlePath: "/Applications/MiniSkydive.app",
            supportDir: "/Users/test/Library/Application Support/Skydive-Agent",
            installRecord: nil,
            fileExists: { path in
                path == "/Applications/MiniSkydive.app/Contents/Resources/backend/config.toml"
                    || path == "/Applications/MiniSkydive.app/Contents/Resources/backend/setup_runtime.sh"
            }
        )
        #expect(embedded?.pythonExecutable == "/Users/test/Library/Application Support/Skydive-Agent/venv/bin/python")
        #expect(embedded?.workingDirectory == "/Users/test/Library/Application Support/Skydive-Agent")
        #expect(embedded?.bootstrapScript == "/Applications/MiniSkydive.app/Contents/Resources/backend/setup_runtime.sh")

        let record = BrainLauncher.InstallRecord(python: "/repo/.venv/bin/python", root: "/repo")
        let fromRecord = BrainLauncher.resolvePlan(
            bundlePath: "/tmp/Other.app",
            supportDir: "/tmp/support",
            installRecord: record,
            fileExists: { path in
                path == "/repo/.venv/bin/python" || path == "/repo/config.toml"
            }
        )
        #expect(fromRecord?.pythonExecutable == "/repo/.venv/bin/python")
        #expect(fromRecord?.configPath == "/repo/config.toml")
        #expect(fromRecord?.bootstrapScript == nil)
    }

    @Test("QuartzActionExecutor parses all supported wire commands and maps Retina coordinates")
    func wireCommandParsingAndMapping() {
        #expect(QuartzActionExecutor.parse(line: "click 735 478") == .click(x: 735, y: 478, button: "left", clicks: 1))
        #expect(QuartzActionExecutor.parse(line: "click 100 200 right") == .click(x: 100, y: 200, button: "right", clicks: 1))
        #expect(QuartzActionExecutor.parse(line: "double 320 180") == .click(x: 320, y: 180, button: "left", clicks: 2))
        #expect(QuartzActionExecutor.parse(line: "drag 10 20 300 400") == .drag(x1: 10, y1: 20, x2: 300, y2: 400))
        #expect(QuartzActionExecutor.parse(line: "scroll 500 500 0 -120") == .scroll(x: 500, y: 500, dx: 0, dy: -120))
        #expect(QuartzActionExecutor.parse(line: "type \"你好 MiniSkydive\"") == .typeText("你好 MiniSkydive"))
        #expect(QuartzActionExecutor.parse(line: "press cmd+shift+p") == .press(keys: ["cmd", "shift", "p"]))
        #expect(QuartzActionExecutor.parse(line: "wait 450") == .wait(milliseconds: 450))
        #expect(QuartzActionExecutor.parse(line: "done \"all set\"") == .done("all set"))

        let pt = QuartzActionExecutor.mapToDisplayPoint(
            x: 1470, y: 956,
            frameSize: CGSize(width: 2940, height: 1912),
            displayBounds: CGRect(x: 0, y: 0, width: 1470, height: 956)
        )
        #expect(abs(pt.x - 735.0) < 0.01)
        #expect(abs(pt.y - 478.0) < 0.01)
    }

    @Test("QuartzActionExecutor scrolls down for dy > 0 and right for dx > 0, matching the wire protocol")
    func scrollDirectionMatchesProtocol() {
        // Quartz: positive wheel1 = up, positive wheel2 = left. Wire: positive dy = down, positive dx = right.
        let down = QuartzActionExecutor.quartzWheelDeltas(dx: 0, dy: 400)
        #expect(down.wheel1 == -400 && down.wheel2 == 0)
        let up = QuartzActionExecutor.quartzWheelDeltas(dx: 0, dy: -120)
        #expect(up.wheel1 == 120 && up.wheel2 == 0)
        let right = QuartzActionExecutor.quartzWheelDeltas(dx: 80, dy: 0)
        #expect(right.wheel1 == 0 && right.wheel2 == -80)
    }

    @Test("FrameDiffEstimator detects localized visual change bounding rect")
    func frameDiffRectDetection() {
        let gridW = 16
        let gridH = 10
        let prev = [UInt8](repeating: 40, count: gridW * gridH)
        var curr = prev
        // Mutate a localized patch at (x=4..6, y=2..3)
        for y in 2...3 {
            for x in 4...6 {
                curr[y * gridW + x] = 200
            }
        }
        let rect = FrameDiffEstimator.computeChangedRect(
            previous: prev,
            current: curr,
            gridWidth: gridW,
            gridHeight: gridH,
            frameWidth: 1600,
            frameHeight: 1000
        )
        #expect(rect == [400, 200, 300, 200])

        let identical = FrameDiffEstimator.computeChangedRect(
            previous: prev,
            current: prev,
            gridWidth: gridW,
            gridHeight: gridH,
            frameWidth: 1600,
            frameHeight: 1000
        )
        #expect(identical == [0, 0, 0, 0])

        // Two tiny distant corner pixels must produce a tiny true changeRatio (< 2%), NOT a 90% bounding box
        var twoCorners = prev
        twoCorners[1 * gridW + 0] = 220
        twoCorners[(gridH - 1) * gridW + (gridW - 1)] = 220
        let cornerMetrics = FrameDiffEstimator.computeChangedMetrics(
            previous: prev,
            current: twoCorners,
            gridWidth: gridW,
            gridHeight: gridH,
            frameWidth: 1600,
            frameHeight: 1000,
            skipMenuBarRow: true
        )
        #expect(cornerMetrics.ratio > 0.0)
        #expect(cornerMetrics.ratio < 0.02)

        // Menu-bar row 0 and bottom-center Floating Bar zone must produce 0.0 ratio
        var hudOnly = prev
        hudOnly[0 * gridW + 14] = 250 // menu bar clock / ClashX speed
        hudOnly[(gridH - 1) * gridW + (gridW / 2)] = 250 // floating bar center
        let hudMetrics = FrameDiffEstimator.computeChangedMetrics(
            previous: prev,
            current: hudOnly,
            gridWidth: gridW,
            gridHeight: gridH,
            frameWidth: 1600,
            frameHeight: 1000,
            skipMenuBarRow: true
        )
        #expect(hudMetrics.ratio == 0.0)
    }

    @Test("InkDrawInstruction parses extended colors and projects Retina norm_points accurately")
    func inkParsingAndProjection() {
        let raw: [String: Any] = [
            "shape": "pen",
            "color": "emerald",
            "ttl_ms": 9000,
            "params": [
                "points": [[735, 478], [1470, 956]],
                "norm_points": [[0.25, 0.5], [0.75, 0.5]],
                "frame_w": 2940,
                "frame_h": 1912,
                "width": 5.5,
            ],
        ]
        let inst = SkydiveSessionClient.parseInkInstruction(from: raw)
        #expect(inst != nil)
        #expect(inst?.shape == "pen")
        #expect(inst?.color == "emerald")
        #expect(inst?.ttlMs == 9000)

        let projected = OverlayController.projectPoints(
            instruction: inst!,
            displaySize: CGSize(width: 1470, height: 956)
        )
        #expect(projected.count == 2)
        #expect(abs(projected[0].x - 367.5) < 0.01)
        #expect(abs(projected[0].y - 478.0) < 0.01)
        #expect(abs(projected[1].x - 1102.5) < 0.01)
        #expect(abs(projected[1].y - 478.0) < 0.01)
    }

    @Test("InkPalette resolves ink, coral, brown, and hex colors accurately without sky fallback")
    func inkPaletteColors() {
        let ink = InkPalette.color("ink").usingColorSpace(.sRGB)!
        #expect(ink.redComponent < 0.15 && ink.greenComponent < 0.20 && ink.blueComponent < 0.30)

        let coral = InkPalette.color("coral").usingColorSpace(.sRGB)!
        #expect(coral.redComponent > 0.90 && coral.greenComponent < 0.50 && coral.blueComponent < 0.45)

        let sky = InkPalette.color("sky").usingColorSpace(.sRGB)!
        #expect(abs(ink.blueComponent - sky.blueComponent) > 0.5)

        let hex = InkPalette.color("#123456").usingColorSpace(.sRGB)!
        #expect(abs(hex.redComponent - (0x12 / 255.0)) < 0.01)
        #expect(abs(hex.greenComponent - (0x34 / 255.0)) < 0.01)
        #expect(abs(hex.blueComponent - (0x56 / 255.0)) < 0.01)
    }

    @Test("MicCaptureEngine skips AVAudioEngine cleanly without crashing when no default input device exists (Issue #27)")
    func micCaptureSkipsWithoutDefaultInputDevice() {
        let engine = MicCaptureEngine(defaultInputDeviceAvailable: { false })
        var receivedError: String?
        engine.onError = { msg in
            receivedError = msg
        }

        engine.start()

        #expect(engine.isRunning == false)
        #expect(engine.voiceProcessingActive == false)
        #expect(receivedError?.contains("No default microphone input device") == true)

        // Calling stop() after skipped start must also remain a safe no-op
        engine.stop()
        #expect(engine.isRunning == false)
    }

    @Test("Secondary display coordinate mapping handles right-side and negative left/top multi-monitor origins")
    func secondaryDisplayCoordinateMapping() {
        // Right-side 4K Retina secondary monitor at Quartz origin (1920, 0), 2560x1440 pt, captured at 3840x2160 px
        let rightMonitor = CGRect(x: 1920, y: 0, width: 2560, height: 1440)
        let ptRight = QuartzActionExecutor.mapToDisplayPoint(
            x: 1920, y: 1080,
            frameSize: CGSize(width: 3840, height: 2160),
            displayBounds: rightMonitor
        )
        #expect(abs(ptRight.x - (1920.0 + 1280.0)) < 0.01)
        #expect(abs(ptRight.y - 720.0) < 0.01)

        // Left/top negative-origin secondary monitor at (-1920, -1080), 1920x1080 pt, captured at 1920x1080 px
        let negMonitor = CGRect(x: -1920, y: -1080, width: 1920, height: 1080)
        let ptNeg = QuartzActionExecutor.mapToDisplayPoint(
            x: 480, y: 270,
            frameSize: CGSize(width: 1920, height: 1080),
            displayBounds: negMonitor
        )
        #expect(abs(ptNeg.x - (-1440.0)) < 0.01)
        #expect(abs(ptNeg.y - (-810.0)) < 0.01)
    }

    @Test("SpeechOutputEngine detects Chinese vs English language tags and supports safe silent stop")
    func speechOutputLanguageDetectionAndStop() {
        #expect(SpeechOutputEngine.detectBCP47Language(for: "你好，副屏现在显示的是终端窗口") == "zh-CN")
        #expect(SpeechOutputEngine.detectBCP47Language(for: "Opened the terminal window on your secondary monitor.") == "en-US")

        let tts = SpeechOutputEngine()
        #expect(tts.isSpeaking == false)
        // Whitespace-only input must never trigger audio output
        tts.speakNative(text: "   \n  ")
        #expect(tts.isSpeaking == false)
        tts.stop()
        #expect(tts.isSpeaking == false)
    }
}
