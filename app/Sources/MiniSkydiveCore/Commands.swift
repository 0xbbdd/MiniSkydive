import Foundation

/// Line-command grammar, mirror of `skydive_agent/actions/parser.py`.
///
///     move X Y            click X Y [left|right|middle] [xN]     double X Y
///     drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
///     press KEY[+KEY]     hold KEY | release KEY                  wait MS
///     hold mouse [left|right|middle] | release mouse
///     inspect X Y W H     say "short spoken reply"                done "summary"
///     task add "..." | task activate ID | task done ID | note "..."
///
///     pen|marker X1 Y1 X2 Y2 ... [color=...] [width=N] [ttl=MS]
///     label X Y "text" [color=...] [bg=on|off] [ttl=MS]   caption "text" [ttl=MS]   clear
///
/// Lenient like the Python parser: bullets, numbering, backticks, commas,
/// `click(10, 20)` and smart quotes are accepted; prose returns nil.
public enum MouseButton: String, Codable, Sendable { case left, right, middle }

/// One screenshot pixel. Overlay points are never pointer targets.
public struct InkPoint: Codable, Equatable, Sendable {
    public let x: Int
    public let y: Int
    public init(x: Int, y: Int) { self.x = x; self.y = y }
}

public enum Command: Equatable, Sendable {
    case move(x: Int, y: Int)
    case click(x: Int, y: Int, button: MouseButton, count: Int)
    case double(x: Int, y: Int)
    case drag(x1: Int, y1: Int, x2: Int, y2: Int)
    case scroll(x: Int, y: Int, dx: Int, dy: Int)
    case type(text: String)
    case press(keys: [String])
    case hold(key: String)
    case release(key: String)  // "all" releases everything
    case holdMouse(button: MouseButton)
    case releaseMouse
    case wait(ms: Int)
    case inspect(x: Int, y: Int, w: Int, h: Int)
    case pen(points: [InkPoint], color: String?, width: Double?, ttlMs: Int?)
    case marker(points: [InkPoint], color: String?, width: Double?, ttlMs: Int?)
    case label(x: Int, y: Int, text: String, color: String?, bg: Bool, ttlMs: Int?)
    case caption(text: String, ttlMs: Int?)
    case clearInk
    case say(text: String)
    case done(text: String)
    case note(text: String)
    case taskAdd(text: String)
    case taskActivate(id: Int)
    case taskDone(id: Int)

    public var verb: String {
        switch self {
        case .move: return "move"
        case .click: return "click"
        case .double: return "double"
        case .drag: return "drag"
        case .scroll: return "scroll"
        case .type: return "type"
        case .press: return "press"
        case .hold, .holdMouse: return "hold"
        case .release, .releaseMouse: return "release"
        case .wait: return "wait"
        case .inspect: return "inspect"
        case .pen: return "pen"
        case .marker: return "marker"
        case .label: return "label"
        case .caption: return "caption"
        case .clearInk: return "clear"
        case .say: return "say"
        case .done: return "done"
        case .note: return "note"
        case .taskAdd, .taskActivate, .taskDone: return "task"
        }
    }

    /// Commands that change the outside world.
    public var isMutating: Bool { ["click", "double", "drag", "type", "press", "hold", "scroll"].contains(verb) }

    /// The screenshot point a pointer command acts on (first point for drag).
    public var point: (x: Int, y: Int)? {
        switch self {
        case .move(let x, let y), .click(let x, let y, _, _), .double(let x, let y), .scroll(let x, let y, _, _):
            return (x, y)
        case .drag(let x1, let y1, _, _): return (x1, y1)
        case .inspect(let x, let y, let w, let h): return (x + w / 2, y + h / 2)
        default: return nil
        }
    }
}

public struct ParsedLine: Equatable, Sendable {
    public var raw: String
    public var index: Int
    public var result: Result
    public enum Result: Equatable, Sendable {
        case command(Command)
        case rejected(String)
    }
    public var command: Command? { if case .command(let c) = result { return c }; return nil }
}

public enum CommandParser {
    public static let maxWaitMs = 10_000
    public static let maxTypeChars = 2_000
    static let verbs: Set<String> = [
        "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
        "wait", "inspect", "say", "done", "task", "note",
        "pen", "marker", "label", "caption", "clear",
    ]
    static let verbAliases: [String: String] = [
        "doubleclick": "double", "double_click": "double", "dblclick": "double",
        "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
        "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait",
        "finish": "done", "write": "type",
        "draw": "pen", "ink_pen": "pen", "highlight": "marker", "ink_marker": "marker",
        "annotate": "label", "subtitle": "caption", "clear_ink": "clear",
        "clear_overlay": "clear", "clear_draw": "clear",
    ]
    static let stringVerbs: Set<String> = ["type", "say", "done", "note"]

    static func unquote(_ text: String) -> String {
        let s = text.trimmingCharacters(in: .whitespaces)
        guard s.count >= 2, let f = s.first, f == s.last, f == "\"" || f == "'" else { return s }
        let inner = Array(s.dropFirst().dropLast())
        var out = ""
        var i = 0
        while i < inner.count {
            let ch = inner[i]
            if ch == "\\", i + 1 < inner.count {
                let n = inner[i + 1]
                switch n {
                case "n": out.append("\n")
                case "t": out.append("\t")
                case "\"", "'", "\\": out.append(n)
                default: out.append("\\"); out.append(n)
                }
                i += 2
                continue
            }
            out.append(ch)
            i += 1
        }
        return out
    }

    static func clean(_ line: String) -> String {
        var s = line
        for (a, b) in [("“", "\""), ("”", "\""), ("„", "\""), ("‘", "'"), ("’", "'")] {
            s = s.replacingOccurrences(of: a, with: b)
        }
        s = s.trimmingCharacters(in: .whitespaces)
        // strip one prefix: bullets, "1." / "1)", or backticks
        if let r = s.range(of: #"^(?:[-*•>]+\s*|\d+[.)]\s+|`+)"#, options: .regularExpression) {
            s.removeSubrange(r)
        }
        while s.hasSuffix("`") { s.removeLast() }
        s = s.trimmingCharacters(in: .whitespaces)
        // click(10, 20) -> click 10, 20
        if let r = s.range(of: #"^([A-Za-z_]+)\((.*)\)\s*;?$"#, options: .regularExpression), r == s.startIndex..<s.endIndex,
            let open = s.firstIndex(of: "("), let close = s.lastIndex(of: ")")
        {
            s = String(s[..<open]) + " " + String(s[s.index(after: open)..<close])
        }
        return s
    }

    static func isNumber(_ t: String) -> Bool {
        t.range(of: #"^-?\d+(?:\.\d+)?$"#, options: .regularExpression) != nil
    }

    static func nums(_ tokens: [String], _ n: Int) -> [Int]? {
        guard tokens.count >= n else { return nil }
        var out: [Int] = []
        for t in tokens.prefix(n) {
            guard isNumber(t), let d = Double(t),
                  d >= Double(Int32.min), d <= Double(Int32.max) else { return nil }
            out.append(Int(d.rounded(.toNearestOrEven)))
        }
        return out
    }

    /// Parse one line. nil for blank lines, comments and prose.
    public static func parse(_ line: String, width: Int? = nil, height: Int? = nil, index: Int = 0) -> ParsedLine? {
        let s = clean(line)
        if s.isEmpty || s.hasPrefix("#") || s.hasPrefix("//") { return nil }
        guard let vr = s.range(of: #"^[A-Za-z_]+"#, options: .regularExpression) else { return nil }
        let verbWord = String(s[vr])
        let rest = String(s[vr.upperBound...]).trimmingCharacters(in: .whitespaces)
        // \b after verb: next char must not be a word char
        if let next = s[vr.upperBound...].first, next.isNumber { return nil }
        let verbRaw = verbWord.lowercased()
        let verb = verbAliases[verbRaw] ?? verbRaw
        guard verbs.contains(verb) else { return nil }

        func ok(_ c: Command) -> ParsedLine { ParsedLine(raw: s, index: index, result: .command(c)) }
        func bad(_ r: String) -> ParsedLine { ParsedLine(raw: s, index: index, result: .rejected(r)) }
        func inBounds(_ x: Int, _ y: Int) -> Bool {
            guard let w = width, let h = height else { return x >= 0 && y >= 0 }
            return x >= 0 && x < w && y >= 0 && y < h
        }

        if verb == "clear" { return rest.isEmpty ? ok(.clearInk) : bad("clear takes no arguments") }
        if ["pen", "marker", "label", "caption"].contains(verb) {
            guard let command = overlay(verb, rest, width: width, height: height) else {
                return bad("invalid \(verb) arguments")
            }
            return ok(command)
        }

        if stringVerbs.contains(verb) {
            var r = rest
            let quoted = r.count >= 2 && (r.first == "\"" || r.first == "'") && r.last == r.first
            if !quoted, verbWord.first?.isUppercase == true { return nil }
            if r.hasPrefix(":") { r = String(r.dropFirst()).trimmingCharacters(in: .whitespaces) }
            let text = unquote(r)
            switch verb {
            case "type":
                if text.isEmpty { return bad("type needs text") }
                if text.count > maxTypeChars { return bad("type text longer than \(maxTypeChars) chars") }
                return ok(.type(text: text))
            case "say": return ok(.say(text: text))
            case "done": return ok(.done(text: text))
            default: return ok(.note(text: text))
            }
        }

        let tokens = rest.split(whereSeparator: { $0 == " " || $0 == "," || $0 == "\t" }).map(String.init)
        let firstIsNum = tokens.first.map { $0.range(of: #"^-?\d"#, options: .regularExpression) != nil } ?? false

        switch verb {
        case "move", "double":
            guard let xy = nums(tokens, 2) else { return firstIsNum ? bad("\(verb) needs X Y") : nil }
            if !inBounds(xy[0], xy[1]) { return bad("point \(xy[0]),\(xy[1]) outside screenshot") }
            return ok(verb == "move" ? .move(x: xy[0], y: xy[1]) : .double(x: xy[0], y: xy[1]))
        case "click":
            guard let xy = nums(tokens, 2) else { return firstIsNum ? bad("click needs X Y") : nil }
            if !inBounds(xy[0], xy[1]) { return bad("point \(xy[0]),\(xy[1]) outside screenshot") }
            var button: MouseButton = (verbRaw == "rightclick" || verbRaw == "right_click") ? .right : .left
            var count = 1
            for t in tokens.dropFirst(2) {
                let tl = t.lowercased()
                if let b = MouseButton(rawValue: tl) {
                    button = b
                } else if tl.range(of: #"^x\d+$"#, options: .regularExpression) != nil, let n = Int(tl.dropFirst()) {
                    count = n
                } else {
                    return bad("unknown click option '\(t)'")
                }
            }
            if !(1...3).contains(count) { return bad("click count must be 1-3") }
            return ok(.click(x: xy[0], y: xy[1], button: button, count: count))
        case "drag":
            guard let v = nums(tokens, 4) else { return bad("drag needs X1 Y1 X2 Y2") }
            if !(inBounds(v[0], v[1]) && inBounds(v[2], v[3])) { return bad("drag point outside screenshot") }
            return ok(.drag(x1: v[0], y1: v[1], x2: v[2], y2: v[3]))
        case "scroll":
            guard let v = nums(tokens, 4) else { return bad("scroll needs X Y DX DY") }
            if !inBounds(v[0], v[1]) { return bad("scroll point outside screenshot") }
            return ok(.scroll(x: v[0], y: v[1], dx: v[2], dy: v[3]))
        case "inspect":
            guard let v = nums(tokens, 4) else { return bad("inspect needs X Y W H") }
            if v[2] <= 0 || v[3] <= 0 { return bad("inspect needs positive W H") }
            return ok(.inspect(x: v[0], y: v[1], w: v[2], h: v[3]))
        case "press":
            guard let first = tokens.first else { return bad("press needs KEY[+KEY]") }
            let combo = rest.contains("+") ? Keys.parseCombo(rest.replacingOccurrences(of: " ", with: "")) : Keys.parseCombo(first)
            guard let keys = combo else { return bad("unknown key in '\(rest)'") }
            return ok(.press(keys: keys))
        case "hold", "release":
            guard let first = tokens.first else { return bad("\(verb) needs KEY") }
            if first.lowercased() == "mouse" {
                if verb == "release" { return ok(.releaseMouse) }
                let b = tokens.count > 1 ? tokens[1].lowercased() : "left"
                guard let button = MouseButton(rawValue: b) else { return bad("unknown mouse button '\(tokens[1])'") }
                return ok(.holdMouse(button: button))
            }
            if verb == "release", first.lowercased() == "all" { return ok(.release(key: "all")) }
            guard let key = Keys.normalize(first) else { return bad("unknown key '\(first)'") }
            return ok(verb == "hold" ? .hold(key: key) : .release(key: key))
        case "wait":
            guard let v = nums(tokens, 1) else { return bad("wait needs MS") }
            if !(0...maxWaitMs).contains(v[0]) { return bad("wait must be 0-\(maxWaitMs) ms") }
            return ok(.wait(ms: v[0]))
        case "task":
            let parts = rest.split(separator: " ", maxSplits: 1).map(String.init)
            let sub = parts.first?.lowercased() ?? ""
            let tail = parts.count > 1 ? parts[1] : ""
            switch sub {
            case "add":
                let text = unquote(tail)
                if text.isEmpty { return bad("task add needs text") }
                return ok(.taskAdd(text: text))
            case "activate", "done":
                let tid = tail.trimmingCharacters(in: .whitespaces).trimmingCharacters(in: CharacterSet(charactersIn: "\""))
                guard let id = Int(tid), id >= 0 else { return bad("task \(sub) needs a numeric ID") }
                return ok(sub == "activate" ? .taskActivate(id: id) : .taskDone(id: id))
            default:
                return bad("task needs add|activate|done")
            }
        default:
            return nil
        }
    }
}

extension CommandParser {
    private static let inkColors: Set<String> = [
        "coral", "amber", "sky", "mint", "violet", "white", "ink",
        "red", "yellow", "blue", "green", "purple", "pink", "orange",
        "gold", "emerald", "rose", "cyan", "gray", "grey", "black",
    ]

    private static func overlay(_ verb: String, _ rest: String, width: Int?, height: Int?) -> Command? {
        // Peel off trailing options only. Keep spaces, commas, apostrophes and
        // option-like words inside quoted strings intact until unquoting.
        var body = rest[...]
        var color: String?, diameter: Double?, ttl: Int?, background: Bool?
        while let split = body.lastIndex(where: { $0.isWhitespace }) {
            let suffix = body[body.index(after: split)...]
            guard let eq = suffix.firstIndex(of: "="), suffix.last != "\"", suffix.last != "'" else { break }
            let value = String(suffix[suffix.index(after: eq)...])
            switch suffix[..<eq].lowercased() {
            case "ttl":
                guard ttl == nil, let ms = Int(value), ms >= 0 else { return nil }
                ttl = ms
            case "color" where verb != "caption":
                guard color == nil else { return nil }
                if inkColors.contains(value.lowercased()) { color = value.lowercased() }
                else if value.range(of: #"^#[0-9A-Fa-f]{6}$"#, options: .regularExpression) != nil { color = value }
                else { return nil }
            case "bg" where verb == "label":
                guard background == nil, ["on", "off"].contains(value.lowercased()) else { return nil }
                background = value.lowercased() == "on"
            case "width" where verb == "pen" || verb == "marker":
                guard diameter == nil, let d = Double(value), d.isFinite, d > 0 else { return nil }
                diameter = d
            default: return nil
            }
            body = body[..<split]
            while body.last?.isWhitespace == true { body.removeLast() }
        }

        func point(_ sx: Substring, _ sy: Substring) -> InkPoint? {
            guard var x = Double(sx), var y = Double(sy), x.isFinite, y.isFinite else { return nil }
            if sx.contains("."), sy.contains("."), (0...1).contains(x), (0...1).contains(y) {
                x *= Double(width ?? 1001) - 1
                y *= Double(height ?? 1001) - 1
            }
            guard let px = Int(exactly: x.rounded(.toNearestOrEven)),
                  let py = Int(exactly: y.rounded(.toNearestOrEven)),
                  px >= 0, py >= 0, px < (width ?? Int.max), py < (height ?? Int.max) else { return nil }
            return InkPoint(x: px, y: py)
        }
        func separator(_ c: Character) -> Bool { c.isWhitespace || "(),，[];".contains(c) }
        if verb == "pen" || verb == "marker" {
            let numbers = body.split(whereSeparator: separator)
            guard numbers.count >= 4, numbers.count.isMultiple(of: 2) else { return nil }
            var points: [InkPoint] = []
            for i in stride(from: 0, to: numbers.count, by: 2) {
                guard let p = point(numbers[i], numbers[i + 1]) else { return nil }
                points.append(p)
            }
            return verb == "pen" ? .pen(points: points, color: color, width: diameter, ttlMs: ttl)
                                 : .marker(points: points, color: color, width: diameter, ttlMs: ttl)
        }

        func message(_ raw: Substring) -> String? {
            if let first = raw.first, first == "\"" || first == "'", raw.last != first { return nil }
            let text = unquote(String(raw))
            return text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? nil : text
        }
        if verb == "caption" {
            guard let text = message(body) else { return nil }
            return .caption(text: text, ttlMs: ttl)
        }
        let fields = body.split(maxSplits: 2, whereSeparator: separator)
        guard fields.count == 3, let p = point(fields[0], fields[1]), let text = message(fields[2]) else { return nil }
        return .label(x: p.x, y: p.y, text: text, color: color, bg: background ?? true, ttlMs: ttl)
    }
}

/// Feed streamed text; get complete, validated lines back immediately.
public struct LineParser {
    public var width: Int?
    public var height: Int?
    public private(set) var buffer = ""
    public private(set) var count = 0
    public private(set) var prose: [String] = []
    var inFence = false

    public init(width: Int? = nil, height: Int? = nil) {
        self.width = width
        self.height = height
    }

    public mutating func feed(_ chunk: String) -> [ParsedLine] {
        buffer += chunk
        var out: [ParsedLine] = []
        while let nl = buffer.firstIndex(of: "\n") {
            let line = String(buffer[..<nl])
            buffer = String(buffer[buffer.index(after: nl)...])
            out += handle(line)
        }
        return out
    }

    public mutating func flush() -> [ParsedLine] {
        let line = buffer
        buffer = ""
        return line.trimmingCharacters(in: .whitespaces).isEmpty ? [] : handle(line)
    }

    mutating func handle(_ rawLine: String) -> [ParsedLine] {
        var line = rawLine
        let stripped = line.trimmingCharacters(in: .whitespaces)
        if stripped.hasPrefix("```") {
            inFence.toggle()
            let rest = String(stripped.drop(while: { $0 == "`" })).trimmingCharacters(in: .whitespaces)
            let isTag = rest.range(of: #"^[A-Za-z0-9_-]+$"#, options: .regularExpression) != nil
            if rest.isEmpty || (isTag && !CommandParser.verbs.contains(rest.lowercased())) { return [] }
            line = rest
        }
        guard let p = CommandParser.parse(line, width: width, height: height, index: count) else {
            if !stripped.isEmpty { prose.append(stripped) }
            return []
        }
        count += 1
        return [p]
    }
}
