import SwiftUI
import UIKit
import ShengXuCore

@MainActor final class AppModel: ObservableObject {
    enum Phase: Equatable { case idle, preparing, recording, interrupted, saving }
    @Published var credentials: Credentials?
    @Published var authenticated = false
    @Published var loading = true
    @Published var working = false
    @Published var message = ""
    @Published var settings: ModelSettings?
    @Published var meetings: [Meeting] = []
    @Published var drafts: [RecordingDraft] = []
    @Published var active: RecordingDraft?
    @Published var phase: Phase = .idle
    @Published var canResume = false
    @Published var level = 0.0
    @Published var inputRoute = ""
    @Published var liveStatus = "開始錄音後，文字與講者會在此更新。"
    @Published var partial = ""
    @Published var partialSpeaker: Int?
    @Published var partialTentative = false
    @Published var speech: Transcript?
    @Published var currentMeeting: String?
    @Published var uploadProgress: Double?
    @Published var lastDuration = 0.0
    @Published var provider: Provider = .local
    @Published var topic = ""
    @Published var selectedASR = ""
    let recorder = NativeRecorder()
    private(set) var api: ShengXuAPI?
    private(set) var store: DraftStore?
    private var uploads: UploadService?
    private var live: LiveConnection?
    private var transfer: Task<String, Error>?
    private var backgroundTransfer: UIBackgroundTaskIdentifier = .invalid
    private var lastPacket: UInt64 = 0
    private var lastSaved: UInt64 = 0
    private var connectTask: Task<Void, Never>?
    private var polling: Task<Void, Never>?
    private let secure = SecureSession()
    var capturing: Bool { phase == .recording || phase == .interrupted || phase == .preparing }
    var busy: Bool { capturing || phase == .saving || working }
    var duration: Double { active?.duration ?? lastDuration }
    init() {
        do {
            let root = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("Recordings", isDirectory: true)
            store = try DraftStore(root: root)
            try FileManager.default.setAttributes([.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication], ofItemAtPath: root.path)
            var resource = URLResourceValues(); resource.isExcludedFromBackup = true; var dir = root; try dir.setResourceValues(resource)
        } catch { message = "無法建立原音保存資料夾：\(error.localizedDescription)" }
        Task { await consumeAudio() }
    }
    func bootstrap() async {
        defer { loading = false }
        do {
            guard let saved = try secure.read() else { return }
            configure(saved); authenticated = true
            if let store { drafts = try await store.recover(owner: saved.owner, server: saved.server) }
            do {
                let renewed = try await api!.validateSession(); credentials = renewed; try secure.save(renewed)
                await refresh()
            } catch ClientError.signedOut { authenticated = false; message = ClientError.signedOut.localizedDescription }
            catch { message = "暫時無法連線，可在本機錄音；原音會保留待補傳。" }
        } catch { message = error.localizedDescription }
    }
    private func configure(_ value: Credentials) {
        credentials = value; let api = ShengXuAPI(server: value.server, credentials: value); self.api = api
        if let store { uploads = UploadService(api: api, store: store) }
    }
    func login(server: String, username: String, password: String, newPassword: String?) async {
        guard !working else { return }; working = true; defer { working = false }
        do {
            let address = try ServerAddress(server), api = ShengXuAPI(server: address)
            let value = try await api.login(username: username, password: password, newPassword: newPassword)
            try secure.save(value); configure(value); authenticated = true; message = ""
            if let store { drafts = try await store.recover(owner: value.owner, server: value.server) }
            await refresh()
        } catch { message = error.localizedDescription }
    }
    func logout() async {
        guard !busy else { message = "請先結束錄音或等待補傳完成。"; return }
        do { try await api?.logout() } catch { message = "已移除此裝置的登入資訊；伺服器登出尚未確認。" }
        secure.remove(); authenticated = false; credentials = nil; api = nil; settings = nil; meetings = []; drafts = []
        polling?.cancel(); currentMeeting = nil; speech = nil
    }
    func refresh() async {
        guard let api else { return }
        do {
            async let list = api.meetings(); async let config = api.settings()
            meetings = try await list; settings = try await config
            if selectedASR.isEmpty { selectedASR = settings?.local.asr_model ?? "" }
            if let value = await api.currentCredentials() { credentials = value; try? secure.save(value) }
            await loadDrafts()
        } catch { message = error.localizedDescription }
    }
    func warmModels() async {
        guard !busy, let api, provider == .local else { return }; working = true; defer { working = false }
        liveStatus = "地端模型準備中…"
        do { try await api.warm(selectedASR.isEmpty ? nil : selectedASR); liveStatus = "地端模型已準備，可以開始錄音。" }
        catch { liveStatus = error.localizedDescription }
    }
    func start() async {
        guard !busy, let api, let credentials, let store else { return }
        phase = .preparing; lastDuration = 0; canResume = false; message = ""; speech = nil; currentMeeting = nil; partial = ""; lastPacket = 0; lastSaved = 0
        var draft = RecordingDraft(owner: credentials.owner, server: credentials.server, topic: topic.trimmingCharacters(in: .whitespacesAndNewlines),
            provider: provider, asrModel: selectedASR.isEmpty ? nil : selectedASR,
            summarize: provider == .local ? settings?.local.summary == true : settings?.gemini == true)
        do {
            try await store.save(draft); active = draft
            let live = LiveConnection(); self.live = live
            Task { await self.consumeLive(live) }
            let audioURL = try await store.audioURL(draft.id)
            try await recorder.start(url: audioURL)
            phase = .recording; inputRoute = recorder.route
            liveStatus = "原音已在裝置錄製，正在連接即時逐字稿…"
            let id = draft.id
            connectTask = Task {
                do {
                    let meeting = try await api.createMeeting(draft)
                    guard self.active?.id == id, self.capturing else { return }
                    self.active?.meetingID = meeting.id; self.currentMeeting = meeting.id
                    if let value = self.active { try await store.save(value) }
                    try await live.connect(api: api, meeting: meeting.id)
                    self.beginPolling(meeting.id)
                } catch {
                    await live.stop(); self.liveStatus = "即時辨識尚未連線：\(error.localizedDescription) 原音持續在裝置保存。"
                }
            }
        } catch {
            _ = try? await recorder.stop(); await live?.stop(); live = nil
            draft.state = .interrupted; draft.error = error.localizedDescription; try? await store.save(draft)
            active = nil; phase = .idle; message = error.localizedDescription; await loadDrafts()
        }
    }
    private func consumeAudio() async {
        for await event in recorder.events {
            guard active != nil else { continue }
            switch event {
            case .packet(let packet):
                level = packet.level; active?.pcmBytes = packet.totalBytes
                if lastPacket + UInt64(packet.data.count) != packet.totalBytes {
                    await live?.stop(); liveStatus = "即時音訊曾延遲，已停止即時送件；完整原音仍在裝置保存。"
                } else { await live?.enqueue(packet.data) }
                lastPacket = packet.totalBytes
                if packet.totalBytes - lastSaved >= 32_000, capturing, let active {
                    lastSaved = packet.totalBytes; try? await store?.save(active)
                }
            case .failed(let reason):
                guard phase != .saving else { continue }
                recorder.pauseAfterFailure(); canResume = false; phase = .interrupted
                message = reason + " 請結束這筆錄音並核對裝置原檔。"
                active?.interruptions.append("\(Date().ISO8601Format()) \(reason)")
                if let active { try? await store?.save(active) }
            case .interrupted(let reason):
                guard phase != .saving else { continue }
                phase = .interrupted; canResume = true; message = reason
                active?.interruptions.append("\(Date().ISO8601Format()) \(reason)")
                if let active { try? await store?.save(active) }
            case .resumed: if phase == .interrupted { phase = .recording; message = "收音已恢復，請留意即時連線狀態。" }
            case .route(let route): inputRoute = route
            }
        }
    }
    private func consumeLive(_ connection: LiveConnection) async {
        for await update in connection.updates {
            guard live === connection else { continue }
            switch update {
            case .disconnected(let reason): liveStatus = reason
            case .event(let event):
                switch event.kind {
                case "ready": liveStatus = "即時逐字稿已連接，同一講者沿用編號；會後校正全稿。"
                case "partial": partial = event.text ?? ""; partialSpeaker = event.speaker ?? event.hint; partialTentative = event.speaker == nil
                case "turns", "refresh": await refreshTranscript()
                case "status": liveStatus = event.text ?? liveStatus
                case "health": liveStatus = "即時連線已收到伺服器回應。"
                default: break
                }
            }
        }
    }
    func resumeCapture() { do { try recorder.resume() } catch { message = error.localizedDescription } }
    func stop() async {
        guard capturing, let store, var draft = active else { return }
        phase = .saving
        do {
            draft.pcmBytes = try await recorder.stop()
            // Merge edits made while the last IO buffers were being flushed.
            draft.meetingID = active?.meetingID; draft.marks = active?.marks ?? draft.marks; draft.interruptions = active?.interruptions ?? draft.interruptions
            lastDuration = draft.duration
            draft.state = .pendingUpload; try await store.save(draft)
            connectTask?.cancel(); await live?.stop(); live = nil; partial = ""
            active = nil; phase = .idle; message = "原音已保存在裝置，正在上傳與校正全稿。"
            await upload(draft)
        } catch {
            draft.state = .interrupted; draft.error = error.localizedDescription; try? await store.save(draft)
            active = nil; phase = .idle; message = "原音保存尚需確認：\(error.localizedDescription)"; await loadDrafts()
        }
    }
    func upload(_ draft: RecordingDraft) async {
        guard !working, let uploads else { return }; working = true; uploadProgress = 0
        backgroundTransfer = UIApplication.shared.beginBackgroundTask(withName: "補傳聲緒原音") { [weak self] in
            Task { @MainActor [weak self] in self?.transfer?.cancel(); self?.endBackgroundTransfer() }
        }
        defer { working = false; uploadProgress = nil; transfer = nil; endBackgroundTransfer() }
        do {
            let task = Task { try await uploads.upload(id: draft.id) { value in Task { @MainActor in self.uploadProgress = value } } }
            transfer = task
            let id = try await task.value
            currentMeeting = id; beginPolling(id); message = "原音已上傳，伺服器正在校正全稿。"; await refresh()
        } catch {
            message = error is CancellationError ? "補傳已暫停，原音仍在裝置，可從錄音清單接續。" : "補傳未完成：\(error.localizedDescription)"
            await loadDrafts()
        }
    }
    func cancelUpload() { transfer?.cancel() }
    private func endBackgroundTransfer() {
        if backgroundTransfer != .invalid { UIApplication.shared.endBackgroundTask(backgroundTransfer); backgroundTransfer = .invalid }
    }
    func flag() async {
        guard var draft = active, draft.duration > 0 else { return }
        let mark = RecordingMark(start: max(0, draft.duration - 15), end: draft.duration)
        draft.marks.append(mark); active = draft; try? await store?.save(draft)
        if let id = draft.meetingID, let api { do { try await api.mark(id, mark: mark) } catch { message = "重點已保存在裝置，稍後隨原音補傳。" } }
    }
    func rename(key: String, name: String) async throws {
        guard let api, let id = currentMeeting else { throw ClientError.liveUnavailable }
        try await api.rename(id, key: key, name: name); await refreshTranscript()
    }
    private func beginPolling(_ id: String) {
        polling?.cancel()
        polling = Task {
            while !Task.isCancelled, self.currentMeeting == id {
                await self.refreshTranscript()
                if self.speech?.final == true, self.speech?.minutes?["status"]?.string == "complete" { break }
                try? await Task.sleep(for: .seconds(3))
            }
        }
    }
    func refreshTranscript() async {
        guard let api, let id = currentMeeting else { return }
        do { let value = try await api.transcript(id); if currentMeeting == id { speech = value } }
        catch { if !capturing { message = error.localizedDescription } }
    }
    func returnedToForeground() async {
        if capturing { await live?.check(); inputRoute = recorder.route }
        await loadDrafts()
    }
    private func loadDrafts() async {
        guard let credentials, let store else { return }
        do { drafts = try await store.list(owner: credentials.owner, server: credentials.server) } catch { message = error.localizedDescription }
    }
    func localAudio(_ draft: RecordingDraft) async -> URL? {
        guard let url = try? await store?.audioURL(draft.id), FileManager.default.fileExists(atPath: url.path) else { return nil }
        return url
    }
}
