import AppKit
import CoreGraphics
import CoreImage
import CoreMedia
import CoreVideo
import Foundation
import ImageIO
import ScreenCaptureKit
import UniformTypeIdentifiers

public struct CapturedFrameMeta: Equatable, Sendable {
    public let sequence: UInt32
    public let displayId: Int
    public let width: Int
    public let height: Int
    public let changedRect: [Int] // [x, y, w, h] in frame pixels
}

/// Fast grid-based visual change estimator on downsampled grayscale tiles.
public final class FrameDiffEstimator {
    private let gridW = 64
    private let gridH = 36
    private var previousLuma: [UInt8]?

    public init() {}

    public func reset() {
        previousLuma = nil
    }

    /// Estimate changed bounding box `[x, y, w, h]` in full-frame pixel coordinates.
    public func changedRect(for cgImage: CGImage, frameWidth: Int, frameHeight: Int) -> [Int] {
        guard frameWidth > 0, frameHeight > 0 else { return [0, 0, 0, 0] }
        let sample = Self.downsampleGrayscale(cgImage, width: gridW, height: gridH)
        defer { previousLuma = sample }
        guard let prev = previousLuma, prev.count == sample.count else {
            return [0, 0, frameWidth, frameHeight]
        }
        return Self.computeChangedRect(
            previous: prev,
            current: sample,
            gridWidth: gridW,
            gridHeight: gridH,
            frameWidth: frameWidth,
            frameHeight: frameHeight
        )
    }

    public static func computeChangedRect(
        previous: [UInt8],
        current: [UInt8],
        gridWidth: Int,
        gridHeight: Int,
        frameWidth: Int,
        frameHeight: Int,
        pixelThreshold: Int = 14
    ) -> [Int] {
        guard previous.count == current.count, previous.count == gridWidth * gridHeight else {
            return [0, 0, frameWidth, frameHeight]
        }
        var minX = gridWidth
        var minY = gridHeight
        var maxX = -1
        var maxY = -1

        for y in 0..<gridHeight {
            let row = y * gridWidth
            for x in 0..<gridWidth {
                let diff = abs(Int(current[row + x]) - Int(previous[row + x]))
                if diff >= pixelThreshold {
                    if x < minX { minX = x }
                    if x > maxX { maxX = x }
                    if y < minY { minY = y }
                    if y > maxY { maxY = y }
                }
            }
        }

        if maxX < minX || maxY < minY {
            return [0, 0, 0, 0]
        }

        let scaleX = Double(frameWidth) / Double(gridWidth)
        let scaleY = Double(frameHeight) / Double(gridHeight)
        let rx = max(0, Int(floor(Double(minX) * scaleX)))
        let ry = max(0, Int(floor(Double(minY) * scaleY)))
        let rw = min(frameWidth - rx, max(1, Int(ceil(Double(maxX - minX + 1) * scaleX))))
        let rh = min(frameHeight - ry, max(1, Int(ceil(Double(maxY - minY + 1) * scaleY))))
        return [rx, ry, rw, rh]
    }

    private static func downsampleGrayscale(_ image: CGImage, width: Int, height: Int) -> [UInt8] {
        var bytes = [UInt8](repeating: 0, count: width * height)
        let colorSpace = CGColorSpaceCreateDeviceGray()
        bytes.withUnsafeMutableBytes { buf in
            if let ctx = CGContext(
                data: buf.baseAddress,
                width: width,
                height: height,
                bitsPerComponent: 8,
                bytesPerRow: width,
                space: colorSpace,
                bitmapInfo: CGImageAlphaInfo.none.rawValue
            ) {
                ctx.interpolationQuality = .low
                ctx.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            }
        }
        return bytes
    }
}

/// Clean-room ScreenCaptureKit live screen stream producing JPEG frames and change metadata.
public final class ScreenCaptureEngine: NSObject, SCStreamOutput, SCStreamDelegate {
    public var onFrame: ((Data, CapturedFrameMeta) -> Void)?
    public var onError: ((String) -> Void)?

    public private(set) var latestFrameSize: CGSize = .zero
    public private(set) var activeDisplayId: CGDirectDisplayID = CGMainDisplayID()

    private let sampleQueue = DispatchQueue(label: "ai.miniskydive.capture", qos: .userInitiated)
    private let ciContext = CIContext(options: [.useSoftwareRenderer: false])
    private let diffEstimator = FrameDiffEstimator()

    private var stream: SCStream?
    private var sequence: UInt32 = 0
    private var includeOwnWindows: Bool = false
    private var maxEdge: Int = 1470
    private var jpegQuality: CGFloat = 0.55
    private var lastEmitTime: CFAbsoluteTime = 0
    private let minIntervalSeconds: CFAbsoluteTime = 0.22 // up to ~4.5 FPS during motion

    public override init() {
        super.init()
    }

    public func currentDisplays() -> [DisplayDescriptor] {
        let screens = NSScreen.screens
        if screens.isEmpty {
            let b = CGDisplayBounds(CGMainDisplayID())
            return [DisplayDescriptor(id: Int(CGMainDisplayID()), width: Int(b.width), height: Int(b.height), scale: 2.0)]
        }
        return screens.map { screen in
            let num = (screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.intValue ?? Int(CGMainDisplayID())
            return DisplayDescriptor(
                id: num,
                width: Int(screen.frame.width),
                height: Int(screen.frame.height),
                scale: Double(screen.backingScaleFactor)
            )
        }
    }

    public func start(includeOwnWindows: Bool = false) async {
        self.includeOwnWindows = includeOwnWindows
        await stop()

        guard CGPreflightScreenCaptureAccess() else {
            onError?("Screen Recording permission not granted")
            return
        }

        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: true)
            let mainId = CGMainDisplayID()
            guard let display = content.displays.first(where: { $0.displayID == mainId }) ?? content.displays.first else {
                onError?("No active display available for capture")
                return
            }
            activeDisplayId = display.displayID

            let myPid = ProcessInfo.processInfo.processIdentifier
            let excludedApps: [SCRunningApplication] = includeOwnWindows
                ? []
                : content.applications.filter { $0.processID == myPid }

            let filter = SCContentFilter(display: display, excludingApplications: excludedApps, exceptingWindows: [])
            let cfg = SCStreamConfiguration()

            let (outW, outH) = Self.scaledDimensions(
                width: display.width,
                height: display.height,
                maxEdge: maxEdge
            )
            cfg.width = outW
            cfg.height = outH
            cfg.pixelFormat = kCVPixelFormatType_32BGRA
            cfg.minimumFrameInterval = CMTime(value: 1, timescale: 8)
            cfg.queueDepth = 3
            cfg.showsCursor = true

            diffEstimator.reset()
            let scStream = SCStream(filter: filter, configuration: cfg, delegate: self)
            try scStream.addStreamOutput(self, type: .screen, sampleHandlerQueue: sampleQueue)
            try await scStream.startCapture()
            self.stream = scStream
        } catch {
            onError?("Screen capture start failed: \(error.localizedDescription)")
        }
    }

    public func stop() async {
        guard let existing = stream else { return }
        stream = nil
        try? await existing.stopCapture()
    }

    public static func scaledDimensions(width: Int, height: Int, maxEdge: Int) -> (Int, Int) {
        guard width > 0, height > 0 else { return (1280, 800) }
        let longest = max(width, height)
        if longest <= maxEdge {
            return (width & ~1, height & ~1)
        }
        let ratio = Double(maxEdge) / Double(longest)
        let w = max(2, Int(round(Double(width) * ratio)) & ~1)
        let h = max(2, Int(round(Double(height) * ratio)) & ~1)
        return (w, h)
    }

    public func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid else { return }
        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sampleBuffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
           let statusRaw = attachments.first?[.status] as? Int,
           let status = SCFrameStatus(rawValue: statusRaw),
           status != .complete {
            return
        }
        let now = CFAbsoluteTimeGetCurrent()
        if (now - lastEmitTime) < minIntervalSeconds { return }

        guard let pixelBuffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let ciImage = CIImage(cvPixelBuffer: pixelBuffer)
        let rect = ciImage.extent
        guard rect.width > 0, rect.height > 0,
              let cgImage = ciContext.createCGImage(ciImage, from: rect) else {
            return
        }

        let w = cgImage.width
        let h = cgImage.height
        let changed = diffEstimator.changedRect(for: cgImage, frameWidth: w, frameHeight: h)

        // Always emit the first frame; afterwards emit on change or periodic 1.2s heartbeat
        let isFirst = (sequence == 0)
        let hasChange = changed[2] > 0 && changed[3] > 0
        if !isFirst && !hasChange && (now - lastEmitTime) < 1.2 {
            return
        }

        guard let jpegData = Self.encodeJPEG(cgImage, quality: jpegQuality) else { return }
        lastEmitTime = now
        sequence &+= 1
        latestFrameSize = CGSize(width: w, height: h)

        let meta = CapturedFrameMeta(
            sequence: sequence,
            displayId: Int(activeDisplayId),
            width: w,
            height: h,
            changedRect: changed
        )
        onFrame?(jpegData, meta)
    }

    public func stream(_ stream: SCStream, didStopWithError error: Error) {
        onError?("Screen capture stopped: \(error.localizedDescription)")
    }

    private static func encodeJPEG(_ image: CGImage, quality: CGFloat) -> Data? {
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else {
            return nil
        }
        let opts = [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary
        CGImageDestinationAddImage(dest, image, opts)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return data as Data
    }
}
