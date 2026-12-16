import Testing
@testable import MiniSkydiveCore

@Suite struct InkCommandTests {
    func parse(_ line: String) -> Command? { CommandParser.parse(line)?.command }

    @Test func strokes() {
        let points = [InkPoint(x: 100, y: 200), InkPoint(x: 550, y: 750)]
        for verb in ["pen", "draw", "ink_pen"] {
            #expect(parse("\(verb) (100, 200) (0.55,0.75) width=3.25 color=#Df0088 ttl=500")
                    == .pen(points: points, color: "#Df0088", width: 3.25, ttlMs: 500))
        }
        for verb in ["marker", "highlight", "ink_marker"] {
            #expect(parse("\(verb) 100 200 550 750 color=amber")
                    == .marker(points: points, color: "amber", width: nil, ttlMs: nil))
        }
    }

    @Test func textAndOptions() {
        #expect(parse(#"annotate (60, 40) "It's a 花瓣,  color=sky" bg=off ttl=0 color=Red"#)
                == .label(x: 60, y: 40, text: "It's a 花瓣,  color=sky", color: "red", bg: false, ttlMs: 0))
        #expect(parse("label 1 2 It's here")
                == .label(x: 1, y: 2, text: "It's here", color: nil, bg: true, ttlMs: nil))
        #expect(parse(#"caption "花开了 \"Hi\" ttl=3" ttl=2300"#)
                == .caption(text: "花开了 \"Hi\" ttl=3", ttlMs: 2300))
        #expect(parse("subtitle It's a sunny day") == .caption(text: "It's a sunny day", ttlMs: nil))
        for line in ["clear", "clear_ink", "clear_overlay", "clear_draw"] {
            #expect(parse(line) == .clearInk)
        }
    }

    @Test func streamedOverlayNeverPostsInput() throws {
        var parser = LineParser(width: 801, height: 501)
        var lines = parser.feed("pen 0 1 2 3\nmarker (0,0) (4,5)\nlabel 0.5 0.5 \"点")
        lines += parser.feed("击\"\ncaption \"这里\"\nclear")
        lines += parser.flush()
        let commands = lines.compactMap(\.command)
        #expect(commands.map(\.verb) == ["pen", "marker", "label", "caption", "clear"])
        #expect(commands.contains(.label(x: 400, y: 250, text: "点击", color: nil, bg: true, ttlMs: nil)))
        var held = HeldState()
        held.button = .left
        held.keys = ["shift"]
        let before = held
        for command in commands {
            #expect(!command.isMutating)
            #expect(command.point == nil)
            let events = try EventPlanner.plan(command, mapping: nil, held: &held)
            #expect(events.isEmpty)
            #expect(held == before)
        }
    }

    @Test func malformedCommands() {
        for line in ["pen 1 2 3", "marker 1 2 3 4 width=nan", "pen 1 2 3 4 color=#ff",
                     "label 50 50", "label 1 2 test bg=maybe", "caption \"\"", "caption hello ttl=-1",
                     "clear all files", "marker 1 2 3 4 5", "pen 0 0 1e900 0"] {
            #expect(parse(line) == nil)
        }
    }
}
