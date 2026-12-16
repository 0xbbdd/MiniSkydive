import Foundation

/// Pure logic for starting the local brain from the app: which provider spec,
/// which keys, which command, and what to tell the user when it fails.
/// The process itself lives in MiniSkydiveClient/BrainProcess.swift.
public enum BrainLaunch {
    /// A provider the app offers, with the brain's vendor prefix and key name.
    public struct Provider: Equatable, Sendable {
        public let name: String  // shown in the UI and stored in UserDefaults
        public let vendor: String  // brain spec prefix
        public let keyAccount: String?  // Keychain account = env var name
        public let defaultModel: String
        public let keyHint: String  // where to get a key, plain words
        /// Replays a fixed script without looking at the screen: dry run only.
        public var scripted: Bool { vendor == "fake" }
    }

    /// The mode a session really gets. The Demo model is always a dry run (its
    /// script would click and type blindly), and Drive needs consent.
    public static func effectiveMode(requested: InputMode, provider name: String, driveConsent: Bool) -> InputMode {
        if provider(named: name).scripted { return .dryRun }
        if requested == .drive && !driveConsent { return .background }
        return requested
    }

    public static let providers: [Provider] = [
        Provider(name: "OpenAI-Compatible", vendor: "deepseek", keyAccount: nil,
                 defaultModel: "your-vision-model", keyHint: "Any OpenAI-compatible Vision LLM API"),
        Provider(name: "Qwen-Compatible", vendor: "qwen4", keyAccount: nil,
                 defaultModel: "your-vision-model", keyHint: "OpenAI-compatible endpoint"),
    ]

    /// Optional Keychain accounts forwarded to the local brain as env vars when set.
    public static var keyAccounts: [String] {
        ["SKYDIVE_API_TOKEN", "SKYDIVE_LLM_API_KEY", "SKYDIVE_ASR_TOKEN", "SKYDIVE_ASR_API_KEY", "SKYDIVE_DS_LLM_API_KEY", "SKYDIVE_DS_ASR_API_KEY"]
    }

    public static func provider(named name: String) -> Provider {
        providers.first { $0.name.lowercased() == name.lowercased() } ?? providers[0]
    }

    /// "OpenRouter" + "google/gemini-3.1-flash-lite" -> "openrouter:google/gemini-3.1-flash-lite".
    public static func spec(provider name: String, model: String) -> String {
        let p = provider(named: name)
        let m = model.trimmingCharacters(in: .whitespacesAndNewlines)
        return "\(p.vendor):\(m.isEmpty ? p.defaultModel : m)"
    }

    /// Host and port when the brain URL points at this Mac (the only case the app starts a brain).
    public static func localEndpoint(_ urlString: String) -> (host: String, port: Int)? {
        guard let u = URL(string: urlString), let host = u.host?.lowercased(),
              ["127.0.0.1", "localhost", "::1"].contains(host) else { return nil }
        return (host == "localhost" ? "127.0.0.1" : host, u.port ?? 8790)
    }

    /// Where `make app` / `scripts/install.sh` recorded the brain.
    public struct Install: Codable, Equatable, Sendable {
        public var python: String?
        public var root: String?
        public init(python: String? = nil, root: String? = nil) {
            self.python = python
            self.root = root
        }
    }

    public struct Command: Equatable, Sendable {
        public var executable: String
        public var arguments: [String]
    }

    public enum LaunchError: Error, Equatable {
        case notInstalled
    }

    /// The repo root when the app runs from `<root>/app/build/Mini-Skydive.app`.
    public static func rootNextTo(bundlePath: String) -> String {
        URL(fileURLWithPath: bundlePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().path
    }

    /// The embedded backend directory inside a standalone `.dmg` / `.app` bundle.
    public static func bundledBackend(bundlePath: String) -> String {
        URL(fileURLWithPath: bundlePath).appendingPathComponent("Contents/Resources/backend").path
    }

    /// Pick the command: recorded venv Python, then the venv next to the app,
    /// then the per-user DMG runtime venv, then `uv run` in the repo or embedded backend.
    /// `exists` is injected for tests.
    public static func command(install: Install?, bundlePath: String, uvCandidates: [String],
                               host: String, port: Int, providerSpec: String,
                               appSupportDir: String? = nil,
                               exists: (String) -> Bool) throws -> Command {
        let parts = providerSpec.split(separator: ":", maxSplits: 1).map(String.init)
        let dialect = (parts.first?.lowercased() == "qwen4") ? "qwen4" : "deepseek"
        let model = parts.count > 1 && !parts[1].isEmpty
            ? parts[1]
            : "your-vision-model"
        let cfgName = "config.toml"

        let nearRoot = rootNextTo(bundlePath: bundlePath)
        let embedded = bundledBackend(bundlePath: bundlePath)
        let roots = [install?.root, nearRoot, embedded].compactMap { $0 }.filter { exists($0 + "/pyproject.toml") }
        let root = roots.first
        var serve = ["-m", "skydive_agent.cli", "serve", "--host", host, "--port", String(port),
                     "--dialect", dialect, "--model", model]
        if let root, exists(root + "/" + cfgName) {
            serve += ["--config", root + "/" + cfgName]
        }
        var pythons: [String?] = [install?.python] + roots.map { $0 + "/.venv/bin/python" }
        if let appSupportDir {
            pythons.append(appSupportDir + "/venv/bin/python")
        }
        if let py = pythons.compactMap({ $0 }).first(where: exists) {
            return Command(executable: py, arguments: serve)
        }
        if let root, let uv = uvCandidates.first(where: exists) {
            return Command(executable: uv, arguments: ["run", "--quiet", "--project", root, "python"] + serve)
        }
        throw LaunchError.notInstalled
    }

    public static let notInstalledMessage =
        "Skydive-Agent could not find its Python backend (.venv). Run ./install.sh in the project folder."

    /// Turn the tail of the brain's log into one plain sentence.
    public static func explain(logTail: String, port: Int) -> String {
        let t = logTail
        if t.contains("No module named") || t.contains("ModuleNotFoundError") {
            return "The brain's Python setup is incomplete. Run: ./install.sh"
        }
        if t.contains("already in use") || t.contains("Address already in use") || t.contains("Errno 48") {
            return "Port \(port) is taken by another program. Quit it, or change the brain URL in Settings."
        }
        if t.contains("must be private") {
            return "The config folder has overly broad permissions. Run: chmod 700 on it."
        }
        if t.contains("requires a different Python") || t.contains("SyntaxError") {
            return "The brain needs Python 3.11 or newer. Run: ./install.sh"
        }
        let last = t.split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.last { !$0.isEmpty }
        if let last, !last.isEmpty {
            return "The brain stopped: \(last.prefix(160))"
        }
        return "The brain did not start. See ~/Library/Logs/Skydive-Agent/brain.log"
    }
}
