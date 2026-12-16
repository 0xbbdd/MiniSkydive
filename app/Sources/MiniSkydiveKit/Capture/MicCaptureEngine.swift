import AVFoundation
import Foundation

/// Clean-room AVAudioEngine microphone streamer outputting 24 kHz mono PCM16 chunks
/// and live normalized RMS levels for the Floating Bar waveform.
public final class MicCaptureEngine {
    public var onPCMChunk: ((Data, Float) -> Void)?
    public var onError: ((String) -> Void)?

    public private(set) var isRunning: Bool = false
    public var isMuted: Bool = false

    private let engine = AVAudioEngine()
    private let targetFormat: AVAudioFormat
    private var converter: AVAudioConverter?
    private let lock = NSLock()

    public init() {
        self.targetFormat = AVAudioFormat(
            commonFormat: .pcmFormatInt16,
            sampleRate: 24_000,
            channels: 1,
            interleaved: true
        )!
    }

    public func start() {
        lock.lock()
        defer { lock.unlock() }
        if isRunning { return }

        let status = AVCaptureDevice.authorizationStatus(for: .audio)
        if status == .denied || status == .restricted {
            onError?("Microphone permission denied in System Settings")
            return
        }

        let inputNode = engine.inputNode
        let hwFormat = inputNode.outputFormat(forBus: 0)
        guard hwFormat.sampleRate > 0, hwFormat.channelCount > 0 else {
            onError?("No audio input device available")
            return
        }

        guard let conv = AVAudioConverter(from: hwFormat, to: targetFormat) else {
            onError?("Could not initialize 24 kHz audio resampler")
            return
        }
        converter = conv

        let tapBufferFrames = AVAudioFrameCount(max(512, Int(hwFormat.sampleRate * 0.04)))
        inputNode.removeTap(onBus: 0)
        inputNode.installTap(onBus: 0, bufferSize: tapBufferFrames, format: hwFormat) { [weak self] buffer, _ in
            self?.processInputBuffer(buffer)
        }

        do {
            engine.prepare()
            try engine.start()
            isRunning = true
        } catch {
            inputNode.removeTap(onBus: 0)
            onError?("Microphone engine failed to start: \(error.localizedDescription)")
        }
    }

    public func stop() {
        lock.lock()
        defer { lock.unlock() }
        guard isRunning else { return }
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        isRunning = false
    }

    private func processInputBuffer(_ inputBuffer: AVAudioPCMBuffer) {
        guard !isMuted else {
            onPCMChunk?(Data(), 0)
            return
        }
        guard let converter else { return }

        let ratio = targetFormat.sampleRate / max(1.0, inputBuffer.format.sampleRate)
        let capacity = AVAudioFrameCount(max(256, Int(ceil(Double(inputBuffer.frameLength) * ratio)) + 64))
        guard let outBuffer = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: capacity) else { return }

        var supplied = false
        var convError: NSError?
        let status = converter.convert(to: outBuffer, error: &convError) { _, outStatus in
            if supplied {
                outStatus.pointee = .noDataNow
                return nil
            }
            supplied = true
            outStatus.pointee = .haveData
            return inputBuffer
        }

        guard status != .error, convError == nil, outBuffer.frameLength > 0,
              let channelPtr = outBuffer.int16ChannelData?[0] else {
            return
        }

        let sampleCount = Int(outBuffer.frameLength)
        let byteCount = sampleCount * MemoryLayout<Int16>.size
        let pcmData = Data(bytes: channelPtr, count: byteCount)

        var sumSq: Double = 0
        for i in 0..<sampleCount {
            let s = Double(channelPtr[i]) / 32768.0
            sumSq += s * s
        }
        let rms = sqrt(sumSq / Double(max(1, sampleCount)))
        // Boost gently into visual 0...1 range
        let visualLevel = Float(min(1.0, rms * 6.5))

        onPCMChunk?(pcmData, visualLevel)
    }
}
