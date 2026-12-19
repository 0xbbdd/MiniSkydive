import AVFoundation
import Foundation

/// Clean-room AVAudioEngine microphone streamer outputting 24 kHz mono PCM16 chunks
/// with macOS hardware Acoustic Echo Cancellation (AEC) and live RMS levels for the Floating Bar.
public final class MicCaptureEngine {
    public var onPCMChunk: ((Data, Float) -> Void)?
    public var onError: ((String) -> Void)?

    public private(set) var isRunning: Bool = false
    public var isMuted: Bool = false
    public var echoCancellation: Bool = true
    public private(set) var voiceProcessingActive: Bool = false
    public private(set) var isDeliveringZeroSilence: Bool = false

    private let engine = AVAudioEngine()
    private let targetFormat: AVAudioFormat
    private var converter: AVAudioConverter?
    private var monoSourceFormat: AVAudioFormat?
    private var activeInputFormat: AVAudioFormat?
    private var isRequestingPermission: Bool = false
    private var consecutiveZeroBuffers: Int = 0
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
        if isRunning {
            lock.unlock()
            return
        }

        let status = AVCaptureDevice.authorizationStatus(for: .audio)
        switch status {
        case .denied, .restricted:
            lock.unlock()
            onError?("Microphone permission denied — enable MiniSkydive in System Settings → Privacy & Security → Microphone")
            return
        case .notDetermined:
            if isRequestingPermission {
                lock.unlock()
                return
            }
            isRequestingPermission = true
            lock.unlock()
            AVCaptureDevice.requestAccess(for: .audio) { [weak self] granted in
                guard let self else { return }
                self.lock.lock()
                self.isRequestingPermission = false
                self.lock.unlock()
                if granted {
                    DispatchQueue.main.async { self.start() }
                } else {
                    self.onError?("Microphone permission denied — enable MiniSkydive in System Settings → Privacy & Security → Microphone")
                }
            }
            return
        case .authorized:
            break
        @unknown default:
            break
        }

        let inputNode = engine.inputNode
        if echoCancellation {
            do {
                try inputNode.setVoiceProcessingEnabled(true)
                inputNode.isVoiceProcessingBypassed = false
                inputNode.isVoiceProcessingAGCEnabled = true
                inputNode.voiceProcessingOtherAudioDuckingConfiguration = AVAudioVoiceProcessingOtherAudioDuckingConfiguration(
                    enableAdvancedDucking: false,
                    duckingLevel: .min
                )
                voiceProcessingActive = true
            } catch {
                voiceProcessingActive = false
                NSLog("MiniSkydive: VoiceProcessing AEC unavailable (%@); using raw mic", error.localizedDescription)
            }
        }

        let hwFormat = inputNode.outputFormat(forBus: 0)
        let tapFormat: AVAudioFormat? = (hwFormat.sampleRate > 0 && hwFormat.channelCount > 0) ? hwFormat : nil
        if let tf = tapFormat {
            configureConverter(for: tf)
        }

        let tapBufferFrames = AVAudioFrameCount(max(512, Int((tapFormat?.sampleRate ?? 48_000) * 0.04)))
        inputNode.removeTap(onBus: 0)
        inputNode.installTap(onBus: 0, bufferSize: tapBufferFrames, format: tapFormat) { [weak self] buffer, _ in
            self?.processInputBuffer(buffer)
        }

        do {
            engine.prepare()
            try engine.start()
            isRunning = true
            consecutiveZeroBuffers = 0
            isDeliveringZeroSilence = false
            lock.unlock()
        } catch {
            inputNode.removeTap(onBus: 0)
            lock.unlock()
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

    private func configureConverter(for input: AVAudioFormat) {
        // Apple Silicon VoiceProcessingIO exposes multi-channel (e.g. 7-ch) deinterleaved Float32
        // without a channel layout; AVAudioConverter silently outputs all zeros unless we extract
        // channel 0 (the AEC-processed mono voice stream) first.
        if input.channelCount > 1,
           input.commonFormat == .pcmFormatFloat32,
           !input.isInterleaved,
           let mono = AVAudioFormat(standardFormatWithSampleRate: input.sampleRate, channels: 1),
           let conv = AVAudioConverter(from: mono, to: targetFormat) {
            activeInputFormat = input
            monoSourceFormat = mono
            converter = conv
            return
        }
        if let conv = AVAudioConverter(from: input, to: targetFormat) {
            if input.channelCount > 1 {
                conv.channelMap = [0]
            }
            activeInputFormat = input
            monoSourceFormat = nil
            converter = conv
        }
    }

    private func processInputBuffer(_ inputBuffer: AVAudioPCMBuffer) {
        guard !isMuted else {
            onPCMChunk?(Data(), 0)
            return
        }
        if converter == nil || activeInputFormat != inputBuffer.format {
            configureConverter(for: inputBuffer.format)
        }
        guard let converter else { return }

        var source = inputBuffer
        if let monoFmt = monoSourceFormat,
           let src = inputBuffer.floatChannelData,
           inputBuffer.frameLength > 0,
           let monoBuf = AVAudioPCMBuffer(pcmFormat: monoFmt, frameCapacity: inputBuffer.frameLength),
           let dst = monoBuf.floatChannelData {
            monoBuf.frameLength = inputBuffer.frameLength
            memcpy(dst[0], src[0], Int(inputBuffer.frameLength) * MemoryLayout<Float>.size)
            source = monoBuf
        }

        let ratio = targetFormat.sampleRate / max(1.0, source.format.sampleRate)
        let capacity = AVAudioFrameCount(max(256, Int(ceil(Double(source.frameLength) * ratio)) + 64))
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
            return source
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
        if sumSq == 0 {
            consecutiveZeroBuffers += 1
            if consecutiveZeroBuffers == 75 {
                isDeliveringZeroSilence = true
                onError?("Microphone is muted by macOS Privacy — toggle MiniSkydive OFF → ON in System Settings → Microphone, then Relaunch")
            }
        } else {
            consecutiveZeroBuffers = 0
            if isDeliveringZeroSilence {
                isDeliveringZeroSilence = false
            }
        }
        let rms = sqrt(sumSq / Double(max(1, sampleCount)))
        // Boost gently into visual 0...1 range
        let visualLevel = Float(min(1.0, rms * 6.5))

        onPCMChunk?(pcmData, visualLevel)
    }
}
