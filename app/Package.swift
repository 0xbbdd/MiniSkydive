// swift-tools-version: 6.0
// Mini-Skydive macOS client. Builds with Command Line Tools only (no Xcode):
//   swift build && swift test
import Foundation
import PackageDescription

let v5: [SwiftSetting] = [.swiftLanguageMode(.v5)]

// With Command Line Tools only, swift-testing's Testing.framework lives outside
// the default search path. Add it when present (no-op under full Xcode).
let cltFrameworks = "/Library/Developer/CommandLineTools/Library/Developer/Frameworks"
let cltUsrLib = "/Library/Developer/CommandLineTools/Library/Developer/usr/lib"
let hasCLTTesting = FileManager.default.fileExists(atPath: cltFrameworks + "/Testing.framework")
// The CLT copy of _Testing_Foundation ships without a module, so the
// Testing+Foundation cross-import overlay is turned off.
let testSwift: [SwiftSetting] = v5 + (hasCLTTesting
    ? [.unsafeFlags(["-F", cltFrameworks, "-Xfrontend", "-disable-cross-import-overlays"])] : [])
let testLink: [LinkerSetting] = hasCLTTesting ? [.unsafeFlags([
    "-F", cltFrameworks,
    "-Xlinker", "-rpath", "-Xlinker", cltFrameworks,
    "-Xlinker", "-rpath", "-Xlinker", cltUsrLib,
])] : []

let package = Package(
    name: "MiniSkydive",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "MiniSkydiveCore", targets: ["MiniSkydiveCore"]),
        .library(name: "MiniSkydiveClient", targets: ["MiniSkydiveClient"]),
        .executable(name: "MiniSkydiveApp", targets: ["MiniSkydiveApp"]),
    ],
    targets: [
        // Pure Foundation: protocol, parser, mapping, event planning, kill switch.
        .target(name: "MiniSkydiveCore", swiftSettings: v5),
        // macOS frameworks: capture, audio, executor, input tap, overlay, session.
        .target(
            name: "MiniSkydiveClient",
            dependencies: ["MiniSkydiveCore"],
            swiftSettings: v5,
            linkerSettings: [
                .linkedFramework("ScreenCaptureKit"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("ApplicationServices"),
                .linkedFramework("AppKit"),
                .linkedFramework("Carbon"),
                .linkedFramework("Metal"),
                .linkedFramework("MetalKit"),
                .linkedFramework("QuartzCore"),
                .linkedFramework("CoreText"),
                .linkedFramework("NaturalLanguage"),
            ]
        ),
        .executableTarget(
            name: "MiniSkydiveApp",
            dependencies: ["MiniSkydiveCore", "MiniSkydiveClient"],
            swiftSettings: v5,
            linkerSettings: [.linkedFramework("Carbon"), .linkedFramework("Security")]
        ),
        .testTarget(name: "MiniSkydiveCoreTests", dependencies: ["MiniSkydiveCore"], swiftSettings: testSwift, linkerSettings: testLink),
        .testTarget(
            name: "MiniSkydiveClientTests", dependencies: ["MiniSkydiveCore", "MiniSkydiveClient"],
            swiftSettings: testSwift, linkerSettings: testLink),
    ]
)
