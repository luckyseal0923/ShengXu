import AVFoundation
import Foundation

public struct AudioPacket: Sendable { public let data: Data; public let totalBytes: UInt64; public let level: Double }
public enum CaptureEvent: Sendable {
    case packet(AudioPacket), interrupted(String), resumed, failed(String), route(String)
}

// The copied buffer is exclusively owned by the IO queue after enqueueing.
private final class OwnedPCM: @unchecked Sendable {
    let value: AVAudioPCMBuffer
    init(_ value: AVAudioPCMBuffer) { self.value = value }
}
public final class AudioPipe: @unchecked Sendable {
    private let queue = DispatchQueue(label: "org.shengxu.capture-file", qos: .userInitiated)
    private let continuation: AsyncStream<CaptureEvent>.Continuation
    private let file: WaveFile
    private var converter: AVAudioConverter?
    private var inputFormat: AVAudioFormat?
    private let output = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16_000, channels: 1, interleaved: false)!
    private var packet = Data()
    private var failed = false
    private var finished = false
    private let backlogLock = NSLock()
    private var queued = 0
    private var overflowed = false
    public init(url: URL, continuation: AsyncStream<CaptureEvent>.Continuation) throws { self.continuation = continuation; file = try WaveFile(url: url) }
    public func accept(_ buffer: AVAudioPCMBuffer) {
        backlogLock.lock()
        if overflowed { backlogLock.unlock(); return }
        if queued >= 64 {
            overflowed = true; backlogLock.unlock()
            continuation.yield(.failed("原音儲存處理跟不上，已保留收到的片段。")); return
        }
        queued += 1; backlogLock.unlock()
        guard let copy = AVAudioPCMBuffer(pcmFormat: buffer.format, frameCapacity: buffer.frameLength) else {
            backlogLock.lock(); queued -= 1; overflowed = true; backlogLock.unlock()
            continuation.yield(.failed("收音暫存不足，請核對已錄片段。")); return
        }
        copy.frameLength = buffer.frameLength
        let buffers = buffer.format.isInterleaved ? 1 : Int(buffer.format.channelCount)
        let samples = Int(buffer.frameLength) * (buffer.format.isInterleaved ? Int(buffer.format.channelCount) : 1)
        let copied: Bool
        switch buffer.format.commonFormat {
        case .pcmFormatFloat32: copied = copyChannels(buffer.floatChannelData, copy.floatChannelData, buffers: buffers, samples: samples)
        case .pcmFormatInt16: copied = copyChannels(buffer.int16ChannelData, copy.int16ChannelData, buffers: buffers, samples: samples)
        case .pcmFormatInt32: copied = copyChannels(buffer.int32ChannelData, copy.int32ChannelData, buffers: buffers, samples: samples)
        default: copied = false
        }
        guard copied else {
            backlogLock.lock(); queued -= 1; overflowed = true; backlogLock.unlock()
            continuation.yield(.failed("麥克風音訊格式無法處理，請核對已錄片段。")); return
        }
        let owned = OwnedPCM(copy)
        queue.async {
            self.convert(owned.value)
            self.backlogLock.lock(); self.queued -= 1; self.backlogLock.unlock()
        }
    }
    private func convert(_ buffer: AVAudioPCMBuffer) {
        guard !failed, !finished else { return }
        do {
            if inputFormat != buffer.format {
                try drainConverter()
                inputFormat = buffer.format; converter = AVAudioConverter(from: buffer.format, to: output)
                converter?.primeMethod = .none
            }
            guard let converter, let converted = AVAudioPCMBuffer(pcmFormat: output,
                frameCapacity: AVAudioFrameCount(ceil(Double(buffer.frameLength) * 16_000 / buffer.format.sampleRate)) + 64) else { throw ClientError.invalidAudio }
            var delivered = false, error: NSError?
            let result = converter.convert(to: converted, error: &error) { _, status in
                if delivered { status.pointee = .noDataNow; return nil }
                delivered = true; status.pointee = .haveData; return buffer
            }
            if let error { throw error }
            guard result != .error else { throw ClientError.invalidAudio }
            try appendConverted(converted)
        } catch { failed = true; continuation.yield(.failed("原音寫入中斷：\(error.localizedDescription)")) }
    }
    private func appendConverted(_ converted: AVAudioPCMBuffer) throws {
        if let samples = converted.int16ChannelData?.pointee, converted.frameLength > 0 {
            packet.append(Data(bytes: samples, count: Int(converted.frameLength) * 2))
            while packet.count >= 3200 { let data = Data(packet.prefix(3200)); packet.removeFirst(3200); try write(data) }
        }
    }
    private func drainConverter() throws {
        guard let converter else { return }
        // Sample-rate conversion retains a short filter tail. Flush it before a
        // route change or stop so the original file and live PCM keep all frames.
        for _ in 0..<16 {
            guard let out = AVAudioPCMBuffer(pcmFormat: output, frameCapacity: 4096) else { throw ClientError.invalidAudio }
            var error: NSError?
            let result = converter.convert(to: out, error: &error) { _, status in status.pointee = .endOfStream; return nil }
            if let error { throw error }
            guard result != .error else { throw ClientError.invalidAudio }
            try appendConverted(out)
            if result == .endOfStream || out.frameLength == 0 { return }
        }
        throw ClientError.invalidAudio
    }
    private func write(_ data: Data) throws {
        try file.append(data)
        let energy = data.withUnsafeBytes { raw -> Double in
            let samples = raw.bindMemory(to: Int16.self)
            return samples.reduce(0.0) { $0 + pow(Double($1) / 32768, 2) } / Double(max(1, samples.count))
        }
        continuation.yield(.packet(.init(data: data, totalBytes: file.bytes, level: sqrt(energy))))
    }
    public func finish() async throws -> UInt64 {
        try await withCheckedThrowingContinuation { result in
            queue.async {
                do {
                    if !self.finished {
                        if !self.failed { try self.drainConverter() }
                        if !self.packet.isEmpty, !self.failed { try self.write(self.packet); self.packet.removeAll() }
                        try self.file.finish(); self.finished = true
                    }
                    result.resume(returning: self.file.bytes)
                } catch { result.resume(throwing: error) }
            }
        }
    }
}

private func copyChannels<T>(_ source: UnsafePointer<UnsafeMutablePointer<T>>?, _ target: UnsafePointer<UnsafeMutablePointer<T>>?, buffers: Int, samples: Int) -> Bool {
    guard let source, let target else { return false }
    for channel in 0..<buffers { target[channel].update(from: source[channel], count: samples) }
    return true
}
