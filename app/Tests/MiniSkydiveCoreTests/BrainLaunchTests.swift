import Testing
@testable import MiniSkydiveCore

@Suite struct BrainLaunchTests {
    @Test func providerSpecUsesModelOrDefault() {
        #expect(BrainLaunch.spec(provider: "OpenAI-Compatible", model: "") == "deepseek:your-vision-model")
        #expect(BrainLaunch.spec(provider: "OpenAI-Compatible", model: "  ") == "deepseek:your-vision-model")
        #expect(BrainLaunch.spec(provider: "Qwen-Compatible", model: "custom-qwen") == "qwen4:custom-qwen")
        #expect(BrainLaunch.spec(provider: "OpenAI-Compatible", model: "custom-model") == "deepseek:custom-model")
        #expect(BrainLaunch.providers.first?.name == "OpenAI-Compatible")
        #expect(BrainLaunch.provider(named: "OpenAI-Compatible").keyAccount == nil)
    }

    @Test func onlyLocalURLsAreStarted() {
        let a = BrainLaunch.localEndpoint("ws://127.0.0.1:8790/v1/session")
        #expect(a?.host == "127.0.0.1" && a?.port == 8790)
        let b = BrainLaunch.localEndpoint("ws://localhost:9000/v1/session")
        #expect(b?.host == "127.0.0.1" && b?.port == 9000)
        #expect(BrainLaunch.localEndpoint("ws://localhost/v1/session")!.port == 8790)
        #expect(BrainLaunch.localEndpoint("wss://brain.example.com/v1/session") == nil)
        #expect(BrainLaunch.localEndpoint("not a url") == nil)
    }

    let app = "/src/skydive-agent/app/build/Skydive-Agent.app"

    func command(_ install: BrainLaunch.Install?, files: Set<String>) throws -> BrainLaunch.Command {
        try BrainLaunch.command(install: install, bundlePath: app, uvCandidates: ["/u/.local/bin/uv", "/opt/homebrew/bin/uv"],
                                host: "127.0.0.1", port: 8790, providerSpec: "deepseek:your-vision-model", exists: { files.contains($0) })
    }

    @Test func prefersRecordedVenvThenVenvNextToTheApp() throws {
        #expect(BrainLaunch.rootNextTo(bundlePath: app) == "/src/skydive-agent")
        let recorded = try command(.init(python: "/x/.venv/bin/python", root: "/x"), files: ["/x/.venv/bin/python", "/x/pyproject.toml"])
        #expect(recorded.executable == "/x/.venv/bin/python")
        #expect(recorded.arguments == ["-m", "skydive_agent.cli", "serve", "--host", "127.0.0.1", "--port", "8790", "--dialect", "deepseek", "--model", "your-vision-model"])
        let near = try command(nil, files: ["/src/skydive-agent/pyproject.toml", "/src/skydive-agent/.venv/bin/python"])
        #expect(near.executable == "/src/skydive-agent/.venv/bin/python")
    }

    @Test func fallsBackToUvThenExplains() throws {
        let uv = try command(nil, files: ["/src/skydive-agent/pyproject.toml", "/opt/homebrew/bin/uv"])
        #expect(uv.executable == "/opt/homebrew/bin/uv")
        #expect(Array(uv.arguments.prefix(5)) == ["run", "--quiet", "--project", "/src/skydive-agent", "python"])
        #expect(throws: BrainLaunch.LaunchError.notInstalled) { try command(nil, files: ["/opt/homebrew/bin/uv"]) }
        #expect(throws: BrainLaunch.LaunchError.notInstalled) { try command(.init(python: "/gone/python"), files: []) }
    }

    @Test func resolvesStandaloneDmgBundledBackendAndPerUserVenv() throws {
        let dmgApp = "/Applications/Mini-Skydive.app"
        let backend = BrainLaunch.bundledBackend(bundlePath: dmgApp)
        let support = "/Users/demo/Library/Application Support/Skydive-Agent"
        let files: Set<String> = [
            backend + "/pyproject.toml",
            backend + "/config.toml",
            support + "/venv/bin/python",
        ]
        let cmd = try BrainLaunch.command(
            install: nil, bundlePath: dmgApp, uvCandidates: [],
            host: "127.0.0.1", port: 8790, providerSpec: "deepseek:your-vision-model",
            appSupportDir: support, exists: { files.contains($0) }
        )
        #expect(cmd.executable == support + "/venv/bin/python")
        #expect(cmd.arguments.contains(backend + "/config.toml"))
    }

    @Test func explainsCommonFailuresInPlainWords() {
        #expect(BrainLaunch.explain(logTail: "ModuleNotFoundError: No module named 'websockets'", port: 8790).contains("./install.sh"))
        #expect(BrainLaunch.explain(logTail: "error: port 8790 is already in use.", port: 8790).hasPrefix("Port 8790 is taken"))
        #expect(BrainLaunch.explain(logTail: "boom\nValueError: bad provider\n\n", port: 1) == "The brain stopped: ValueError: bad provider")
        #expect(BrainLaunch.explain(logTail: "", port: 1).contains("brain.log"))
    }
}
