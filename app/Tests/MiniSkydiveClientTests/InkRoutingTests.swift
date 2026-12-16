import CoreGraphics
import Testing
@testable import MiniSkydiveClient
@testable import MiniSkydiveCore

/// No windows, connection, capture, event tap installation or OS input.
@Suite struct InkRoutingTests {
    @Test func pixelMappingAndNormalizedFallback() {
        let bounds = CGRect(x: 0, y: 0, width: 1440, height: 900)
        let other = DisplayGeometry(id: 2, x: -1600, y: 10, widthPt: 1600, heightPt: 1000, scale: 2)
        let frame = Mapping(shotW: 800, shotH: 500, display: other)
        #expect(ClientSession.inkPoint(400, 250, mapping: frame, bounds: bounds) == CGPoint(x: -799, y: 511))
        #expect(ClientSession.inkPoint(0.25, 0.5, mapping: nil, bounds: bounds) == CGPoint(x: 360, y: 450))
        #expect(bounds.contains(ClientSession.inkPoint(1, 1, mapping: nil, bounds: bounds)))
    }

    @MainActor @Test func linesFinishSynchronouslyWithoutFrameOrInput() {
        let session = ClientSession(config: SessionConfig(), overlay: OverlayController())
        var outcomes = [ExecOutcome]()
        session.events.commandDone = { _, outcome in outcomes.append(outcome) }
        for line in ["pen 10 20 30 40", "marker 0 0 1 2", "label 1 2 hi", "caption hello", "clear"] {
            session.queue.append(WireCommand(cmdID: line, line: line, frameSeq: 1, mode: "dry-run"))
            session.pump()
            #expect(!session.busy)
        }
        #expect(outcomes.count == 5)
        #expect(outcomes.allSatisfy { $0.ok && $0.via == "overlay" && $0.planned.isEmpty })
    }

    @MainActor @Test func captionsAndClearBeforeFirstFrame() {
        let overlay = OverlayController()
        let session = ClientSession(config: SessionConfig(), overlay: overlay)
        let long = JSONValue.string(String(repeating: "花", count: 181))
        let live = Envelope(type: EventType.liveTranscript, ts: 0, data: ["text": long, "role": "agent"])
        // Default preserves the Floating Bar card UX for say & live.transcript.
        #expect(!overlay.captionsEnabled)
        session.handle(live)
        #expect(overlay.model.bubble?.style == .say)

        // Opt-in routes concise replies and live transcripts to the Liquid-Glass platter.
        overlay.captionsEnabled = true
        session.handle(Envelope(type: EventType.say, ts: 1, data: ["text": "你好"]))
        #expect(overlay.model.bubble?.usesScreenCaption == true)
        session.handle(Envelope(type: EventType.inkDraw, ts: 2, data: ["shape": "clear", "params": [:]]))
        #expect(overlay.model.bubble == nil)
        session.handle(Envelope(type: EventType.say, ts: 3, data: ["text": long]))
        #expect(overlay.model.bubble?.usesScreenCaption == false)
        session.handle(live)
        #expect(overlay.model.bubble?.usesScreenCaption == true)
    }

    @MainActor @Test func escapeStillReachesKillSwitch() {
        let overlay = OverlayController()
        let tap = UserInputTap(clock: SessionClock())
        tap.overlay = overlay
        tap.agentBusy = { true }
        overlay.model.drawModeActive = true
        #expect(tap.handle(ObservedInput(kind: .keyDown, keyCode: Keys.escapeKeyCode, time: 1)) == .ignore)
        overlay.clearInk()
        #expect(!overlay.model.drawModeActive)
        #expect(tap.handle(ObservedInput(kind: .keyDown, keyCode: Keys.escapeKeyCode, time: 1.5)) == .killAll)
    }
}
