import AVFoundation
import Foundation

/// Converts any PCM buffer to 24 kHz mono 16-bit little-endian samples.
public final class PCMConverter {
    public static let outputFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 24_000, channels: 1, interleaved: true)!
    public let inputFormat: AVAudioFormat
    let monoSourceFormat: AVAudioFormat?
    let converter: AVAudioConverter

    public init?(from input: AVAudioFormat) {
        // Apple Silicon VoiceProcessingIO exposes multi-channel (e.g. 7-ch) deinterleaved Float32
        // without a channel layout; AVAudioConverter silently outputs all zeros unless we extract
        // channel 0 (the AEC-processed mono voice stream) first.
        if input.channelCount > 1,
           input.commonFormat == .pcmFormatFloat32,
           !input.isInterleaved,
           let mono = AVAudioFormat(standardFormatWithSampleRate: input.sampleRate, channels: 1),
           let c = AVAudioConverter(from: mono, to: Self.outputFormat) {
            inputFormat = input
            monoSourceFormat = mono
            converter = c
            return
        }
        guard let c = AVAudioConverter(from: input, to: Self.outputFormat) else { return nil }
        if input.channelCount > 1 {
            c.channelMap = [0]
        }
        inputFormat = input
        monoSourceFormat = nil
        converter = c
    }

    public func convert(_ buffer: AVAudioPCMBuffer) -> [Int16] {
        var source = buffer
        if let monoFmt = monoSourceFormat,
           let src = buffer.floatChannelData,
           buffer.frameLength > 0,
           let monoBuf = AVAudioPCMBuffer(pcmFormat: monoFmt, frameCapacity: buffer.frameLength),
           let dst = monoBuf.floatChannelData {
            monoBuf.frameLength = buffer.frameLength
            memcpy(dst[0], src[0], Int(buffer.frameLength) * MemoryLayout<Float>.size)
            source = monoBuf
        }
        let ratio = Self.outputFormat.sampleRate / source.format.sampleRate
        let capacity = AVAudioFrameCount(Double(source.frameLength) * ratio + 32)
        guard let out = AVAudioPCMBuffer(pcmFormat: Self.outputFormat, frameCapacity: capacity) else { return [] }
        var fed = false
        var err: NSError?
        converter.convert(to: out, error: &err) { _, status in
            if fed {
                status.pointee = .noDataNow
                return nil
            }
            fed = true
            status.pointee = .haveData
            return source
        }
        guard err == nil, let p = out.int16ChannelData else { return [] }
        return Array(UnsafeBufferPointer(start: p[0], count: Int(out.frameLength)))
    }
}

/// Collects samples and emits fixed-size chunks (default 40 ms at 24 kHz).
public struct PCMChunker {
    public let samplesPerChunk: Int
    var pending: [Int16] = []

    public init(chunkMs: Int = 40, sampleRate: Int = 24_000) {
        precondition((20...40).contains(chunkMs), "chunks are 20-40 ms")
        samplesPerChunk = sampleRate * chunkMs / 1000
    }

    /// Little-endian PCM16 chunks ready to send.
    public mutating func push(_ samples: [Int16]) -> [Data] {
        pending += samples
        var out: [Data] = []
        while pending.count >= samplesPerChunk {
            let chunk = pending.prefix(samplesPerChunk)
            pending.removeFirst(samplesPerChunk)
            out.append(Self.littleEndian(Array(chunk)))
        }
        return out
    }

    public mutating func flush() -> Data? {
        guard !pending.isEmpty else { return nil }
        defer { pending.removeAll() }
        return Self.littleEndian(pending)
    }

    public static func littleEndian(_ s: [Int16]) -> Data {
        var d = Data(capacity: s.count * 2)
        for v in s {
            let u = UInt16(bitPattern: v)
            d.append(UInt8(u & 0xFF))
            d.append(UInt8(u >> 8))
        }
        return d
    }
}

/// RMS level in 0...1 (dBFS -50...0 mapped linearly), drives the listening rings.
public enum AudioLevel {
    public static func rms(_ s: [Int16]) -> Double {
        guard !s.isEmpty else { return 0 }
        var sum = 0.0
        for v in s { let f = Double(v) / 32768; sum += f * f }
        return (sum / Double(s.count)).squareRoot()
    }

    public static func level(_ s: [Int16]) -> Double {
        let r = rms(s)
        guard r > 0 else { return 0 }
        let db = 20 * log10(r)
        return min(1, max(0, (db + 50) / 50))
    }
}

/// Microphone -> 24 kHz mono PCM16 chunks. Starting it opens the mic (and may
/// prompt for permission); nothing starts it until the user holds the talk key.
public final class MicStreamer {
    let engine = AVAudioEngine()
    var converter: PCMConverter?
    var chunker = PCMChunker()
    public var onChunk: ((Data) -> Void)?
    public var onLevel: ((Double) -> Void)?
    public private(set) var running = false

    public init() {}

    public static var permission: AVAuthorizationStatus { AVCaptureDevice.authorizationStatus(for: .audio) }

    /// Enable macOS VoiceProcessingIO hardware/system Acoustic Echo Cancellation (AEC)
    /// so speaker playback from the Mac does not trigger VAD.
    public var echoCancellation = true
    public private(set) var voiceProcessingActive = false

    public func start() throws {
        guard !running else { return }
        let input = engine.inputNode
        if echoCancellation {
            do {
                try input.setVoiceProcessingEnabled(true)
                input.isVoiceProcessingBypassed = false
                input.isVoiceProcessingAGCEnabled = true
                // Keep system AEC active without aggressively ducking/muffling music or videos
                input.voiceProcessingOtherAudioDuckingConfiguration = AVAudioVoiceProcessingOtherAudioDuckingConfiguration(
                    enableAdvancedDucking: false,
                    duckingLevel: .min
                )
                voiceProcessingActive = true
            } catch {
                voiceProcessingActive = false
                NSLog("Skydive-Agent: VoiceProcessing AEC unavailable (%@); using raw mic", error.localizedDescription)
            }
        }
        // Let AVAudioEngine choose the node's native format after VoiceProcessing is enabled;
        // handle(_:) adapts PCMConverter dynamically if sample rate or channels change.
        let fmt = input.outputFormat(forBus: 0)
        let tapFormat: AVAudioFormat? = (fmt.sampleRate > 0 && fmt.channelCount > 0) ? fmt : nil
        converter = tapFormat.flatMap { PCMConverter(from: $0) }
        input.installTap(onBus: 0, bufferSize: 1024, format: tapFormat) { [weak self] buf, _ in self?.handle(buf) }
        engine.prepare()
        try engine.start()
        running = true
    }

    public func stop() {
        guard running else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        running = false
        if let tail = chunker.flush() { onChunk?(tail) }
    }

    /// Public so tests can feed generated buffers without a microphone.
    public func handle(_ buf: AVAudioPCMBuffer) {
        if converter == nil || converter?.inputFormat != buf.format {
            converter = PCMConverter(from: buf.format)
        }
        guard let samples = converter?.convert(buf), !samples.isEmpty else { return }
        onLevel?(AudioLevel.level(samples))
        for c in chunker.push(samples) { onChunk?(c) }
    }
}
