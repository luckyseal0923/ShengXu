import Foundation

public struct RecordingDraft: Codable, Identifiable, Sendable {
    public enum State: String, Codable, Sendable { case recording, interrupted, pendingUpload, uploading, uploaded }
    public var id: String
    public var owner: String
    public var server: ServerAddress
    public var meetingID: String?
    public var topic: String
    public var provider: Provider
    public var asrModel: String?
    public var summarize: Bool
    public var createdAt: Date
    public var state: State = .recording
    public var pcmBytes: UInt64 = 0
    public var uploadedParts: Int = 0
    public var marks: [RecordingMark] = []
    public var interruptions: [String] = []
    public var error: String?
    public var duration: Double { Double(pcmBytes) / 32_000 }
    public init(owner: String, server: ServerAddress, topic: String, provider: Provider, asrModel: String?, summarize: Bool) {
        id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        self.owner = owner; self.server = server; self.topic = topic; self.provider = provider
        self.asrModel = asrModel; self.summarize = summarize; createdAt = Date()
    }
}
public actor DraftStore {
    public let root: URL
    public init(root: URL) throws { self.root = root; try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true) }
    public func folder(_ id: String) throws -> URL {
        guard id.count == 32, id.allSatisfy({ $0.isHexDigit && !$0.isUppercase }) else { throw ClientError.invalidAudio }
        return root.appendingPathComponent(id, isDirectory: true)
    }
    public func audioURL(_ id: String) throws -> URL { try folder(id).appendingPathComponent("audio.wav") }
    public func save(_ draft: RecordingDraft) throws {
        let dir = try folder(draft.id); try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        try JSONEncoder().encode(draft).write(to: dir.appendingPathComponent("recording.json"), options: .atomic)
    }
    public func load(_ id: String) throws -> RecordingDraft {
        try JSONDecoder().decode(RecordingDraft.self, from: Data(contentsOf: folder(id).appendingPathComponent("recording.json")))
    }
    public func list(owner: String, server: ServerAddress) throws -> [RecordingDraft] {
        try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil).compactMap { url in
            guard let draft = try? load(url.lastPathComponent), draft.owner == owner, draft.server == server else { return nil }
            return draft
        }.sorted { $0.createdAt > $1.createdAt }
    }
    public func recover(owner: String, server: ServerAddress) throws -> [RecordingDraft] {
        for var draft in try list(owner: owner, server: server) where draft.state != .uploaded {
            let file = try audioURL(draft.id)
            if FileManager.default.fileExists(atPath: file.path) {
                do { draft.pcmBytes = try WaveFile.repair(file) }
                catch { draft.error = error.localizedDescription }
            }
            if draft.state == .recording || draft.state == .uploading {
                draft.state = .interrupted; draft.error = "上次錄音或上傳曾中斷，原檔已保留，請核對後補傳。"
            }
            try save(draft)
        }
        return try list(owner: owner, server: server)
    }
}
