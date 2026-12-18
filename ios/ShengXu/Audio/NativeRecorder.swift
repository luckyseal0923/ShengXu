import AVFoundation
import AudioToolbox
import Foundation
import ShengXuCore

/// Main-actor audio-session lifetime; neither a view disappearing nor keyboard
/// focus changes owns the engine. File IO and resampling use a separate queue.
@MainActor final class NativeRecorder {
    let events: AsyncStream<CaptureEvent>
    private let continuation: AsyncStream<CaptureEvent>.Continuation
    private var engine = AVAudioEngine()
    private var pipe: AudioPipe?
    private var observers: [NSObjectProtocol] = []
    private var tapInstalled = false
    private var wantsRecording = false
    private var systemInterrupted = false
    private var fileFailed = false
    var route: String { AVAudioSession.sharedInstance().currentRoute.inputs.map(\.portName).joined(separator: "、") }
    init() {
        let stream = AsyncStream<CaptureEvent>.makeStream(bufferingPolicy: .bufferingNewest(100))
        events = stream.stream; continuation = stream.continuation
        let center = NotificationCenter.default
        observers.append(center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
            let raw = note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt ?? 0
            let options = note.userInfo?[AVAudioSessionInterruptionOptionKey] as? UInt ?? 0
            Task { @MainActor [weak self] in self?.interruption(raw, options: options) }
        })
        observers.append(center.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in guard let self else { return }; self.continuation.yield(.route(self.route)) }
        })
        observers.append(center.addObserver(forName: .AVAudioEngineConfigurationChange, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.wantsRecording, !self.systemInterrupted else { return }
                do { try self.rebuildInput(); self.continuation.yield(.resumed) }
                catch { self.captureFailed(error.localizedDescription) }
            }
        })
        observers.append(center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.wantsRecording else { return }
                self.engine = AVAudioEngine(); self.tapInstalled = false
                do { try self.resume() } catch { self.captureFailed(error.localizedDescription) }
            }
        })
    }
    func start(url: URL) async throws {
        guard !wantsRecording else { return }
        let granted = await AVAudioApplication.requestRecordPermission()
        guard granted else { throw ClientError.server(403, "請在 iPhone／iPad 設定允許聲緒使用麥克風。") }
        try FileManager.default.setAttributes([.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication], ofItemAtPath: url.deletingLastPathComponent().path)
        let newPipe = try AudioPipe(url: url, continuation: continuation)
        pipe = newPipe; wantsRecording = true; systemInterrupted = false; fileFailed = false
        do {
            try FileManager.default.setAttributes([.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication], ofItemAtPath: url.path)
            try configureSession(); try rebuildInput()
        } catch {
            wantsRecording = false; engine.stop()
            if tapInstalled { engine.inputNode.removeTap(onBus: 0); tapInstalled = false }
            _ = try? await newPipe.finish(); pipe = nil
            try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
            throw error
        }
        continuation.yield(.route(route))
    }
    private func configureSession() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker, .allowBluetoothHFP])
        try session.setPreferredSampleRate(48_000)
        try session.setActive(true)
    }
    private func rebuildInput() throws {
        engine.stop()
        let input = engine.inputNode
        if tapInstalled { input.removeTap(onBus: 0); tapInstalled = false }
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0, let pipe else { throw ClientError.invalidAudio }
        input.installTap(onBus: 0, bufferSize: 2048, format: format) { buffer, _ in pipe.accept(buffer) }
        tapInstalled = true; engine.prepare(); try engine.start()
    }
    func pauseAfterFailure() { fileFailed = true; systemInterrupted = true; engine.pause() }
    func resume() throws {
        guard wantsRecording else { return }
        guard !fileFailed else { throw ClientError.invalidAudio }
        try configureSession(); systemInterrupted = false; try rebuildInput(); continuation.yield(.resumed)
    }
    private func interruption(_ raw: UInt, options: UInt) {
        guard wantsRecording else { return }
        if AVAudioSession.InterruptionType(rawValue: raw) == .began {
            systemInterrupted = true; engine.pause()
            continuation.yield(.interrupted("系統暫停收音，原音已保留；中斷期間無法補錄。"))
        } else if AVAudioSession.InterruptionOptions(rawValue: options).contains(.shouldResume) {
            do { try resume() } catch { captureFailed(error.localizedDescription) }
        } else { continuation.yield(.interrupted("系統中斷已結束，請按「恢復收音」。")) }
    }
    private func captureFailed(_ message: String) {
        systemInterrupted = true; engine.pause()
        continuation.yield(fileFailed ? .failed(message) : .interrupted("收音裝置暫時中斷：" + message))
    }
    func stop() async throws -> UInt64 {
        wantsRecording = false; engine.stop()
        if tapInstalled { engine.inputNode.removeTap(onBus: 0); tapInstalled = false }
        let old = pipe; pipe = nil
        let bytes = try await old?.finish() ?? 0
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        return bytes
    }
    deinit { for observer in observers { NotificationCenter.default.removeObserver(observer) } }
}
