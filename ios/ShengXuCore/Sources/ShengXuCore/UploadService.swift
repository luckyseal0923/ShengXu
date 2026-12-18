import Foundation

public actor UploadService {
    private var active = Set<String>()
    private let api: ShengXuAPI
    private let store: DraftStore
    public init(api: ShengXuAPI, store: DraftStore) { self.api = api; self.store = store }
    public func upload(id: String, progress: @escaping @Sendable (Double) -> Void = { _ in }) async throws -> String {
        guard active.insert(id).inserted else { throw ClientError.server(409, "這筆錄音正在補傳。") }
        defer { active.remove(id) }
        var draft = try await store.load(id)
        guard let credentials = await api.currentCredentials(), credentials.owner == draft.owner, credentials.server == draft.server else { throw ClientError.differentAccount }
        guard draft.state != .recording else { throw ClientError.server(409, "請先結束錄音。") }
        let url = try await store.audioURL(id)
        draft.pcmBytes = try WaveFile.repair(url)
        let size = draft.pcmBytes + 44
        guard draft.pcmBytes > 0 else { throw ClientError.invalidAudio }
        guard size <= 1_073_741_824 else { throw ClientError.tooLarge }
        do {
            if draft.meetingID == nil { draft.meetingID = try await api.createMeeting(draft).id; try await store.save(draft) }
            let meeting = draft.meetingID!
            draft.state = .uploading; draft.error = nil; try await store.save(draft)
            let file = try FileHandle(forReadingFrom: url); defer { try? file.close() }
            let block = 4 * 1024 * 1024, count = Int((size + UInt64(block) - 1) / UInt64(block))
            guard draft.uploadedParts <= count else { throw ClientError.invalidAudio }
            try file.seek(toOffset: UInt64(draft.uploadedParts * block))
            for index in draft.uploadedParts..<count {
                try Task.checkCancellation()
                let data = try file.read(upToCount: block) ?? Data()
                guard !data.isEmpty else { throw ClientError.invalidAudio }
                // Completed-file fragments are not independent WAV containers.
                _ = try await api.request("/api/meetings/\(meeting)/parts/\(index)", method: "PUT",
                    query: [.init(name: "last", value: "true")], body: data, contentType: "application/octet-stream")
                draft.uploadedParts = index + 1; try await store.save(draft)
                progress(Double(index + 1) / Double(count))
            }
            for mark in draft.marks { try await api.mark(meeting, mark: mark) }
            let finish: JSONValue = .object(["expected": .number(Double(count)), "mime": .string("audio/wav")])
            _ = try await api.request("/api/meetings/\(meeting)/finish", method: "POST", body: JSONEncoder().encode(finish))
            draft.state = .uploaded; draft.error = nil; try await store.save(draft)
            return meeting
        } catch {
            draft.state = .pendingUpload; draft.error = error.localizedDescription; try? await store.save(draft); throw error
        }
    }
}
