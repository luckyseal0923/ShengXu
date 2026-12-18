import Foundation

public enum Provider: String, Codable, CaseIterable, Sendable { case local, cloud }
public enum ClientError: LocalizedError, Sendable {
    case invalidServer, signedOut, differentAccount, invalidAudio, tooLarge, server(Int, String), liveUnavailable
    public var errorDescription: String? {
        switch self {
        case .invalidServer: "請使用 HTTPS 聲緒伺服器網址。"
        case .signedOut: "登入已失效，原音仍在此裝置，請重新登入同一帳號。"
        case .differentAccount: "此錄音屬於另一個帳號或伺服器，請切回原帳號再補傳。"
        case .invalidAudio: "錄音檔格式不完整，已保留原檔供核對。"
        case .tooLarge: "檔案超過此服務可接受的大小，原檔仍保留在裝置。"
        case .server(_, let message): message
        case .liveUnavailable: "即時連線已中斷；原音持續在裝置保存，結束後可補傳校正。"
        }
    }
}

public struct ServerAddress: Codable, Hashable, Sendable {
    public let url: URL
    public init(_ raw: String) throws {
        guard let parsed = URL(string: raw.trimmingCharacters(in: .whitespacesAndNewlines)),
              parsed.scheme?.lowercased() == "https", parsed.host != nil,
              parsed.user == nil, parsed.password == nil, parsed.query == nil, parsed.fragment == nil,
              parsed.path.isEmpty || parsed.path == "/" else { throw ClientError.invalidServer }
        var components = URLComponents(url: parsed, resolvingAgainstBaseURL: false)!
        components.path = ""; components.host = components.host?.lowercased()
        url = components.url!
    }
    public var origin: String { url.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")) }
    public func endpoint(_ path: String, query: [URLQueryItem] = []) -> URL {
        var c = URLComponents(url: url, resolvingAgainstBaseURL: false)!
        c.path = path; c.queryItems = query.isEmpty ? nil : query
        return c.url!
    }
}

public struct Credentials: Codable, Equatable, Sendable {
    public var server: ServerAddress
    public var owner: String
    public var username: String
    public var tab: String?
    public var cookie: String?
    public var marker: String { tab ?? "device" }
    public init(server: ServerAddress, owner: String, username: String, tab: String? = nil, cookie: String? = nil) {
        self.server = server; self.owner = owner; self.username = username; self.tab = tab; self.cookie = cookie
    }
}
public struct LoginReply: Decodable, Sendable {
    public var connected: Bool?
    public var owner: String?
    public var username: String?
    public var tab: String?
    public var changeRequired: Bool?
}
public struct ASRModel: Decodable, Identifiable, Sendable {
    public var id: String
    public var label: String?
    public var description: String?
}
public struct LocalSettings: Decodable, Sendable {
    public var configured: Bool
    public var summary: Bool?
    public var realtime: Bool?
    public var message: String?
    public var asr_model: String?
    public var asr_models: [ASRModel]?
}
public struct ModelSettings: Decodable, Sendable {
    public var native_recording: Bool?
    public var configured: Bool
    public var gemini: Bool?
    public var local: LocalSettings
}
public struct Meeting: Decodable, Identifiable, Sendable {
    public var id: String
    public var state: String
    public var created_at: Double?
    public var model_provider: Provider?
    public var filename: String?
    public var drive_label: String?
    public var error: String?
    public var speech: JSONValue?
    public var title: String { speech?["topic"]?.string ?? drive_label ?? filename ?? "會議錄音" }
}
public struct Turn: Codable, Identifiable, Sendable {
    public var at: Double
    public var end: Double?
    public var text: String
    public var speaker: Int?
    public var hint: Int?
    public var part: Int?
    public var id: String { "\(at)-\(end ?? at)-\(speaker ?? -1)-\(part ?? 0)" }
    public func key(final: Bool) -> String? {
        guard let speaker else { return nil }
        return "\(final ? "d" : "v")\(speaker)" + (part.map { "_\($0)" } ?? "")
    }
}
public struct Transcript: Decodable, Sendable {
    public var status: String
    public var final: Bool
    public var turns: [Turn]
    public var aliases: [String: String]?
    public var names: [String: String]?
    public var message: String?
    public var marks: JSONValue?
    public var minutes: JSONValue?
    public func name(for turn: Turn) -> String {
        if let key = turn.key(final: final), let name = aliases?[key], !name.isEmpty { return name }
        if let n = turn.speaker, let name = names?[String(n)], !name.isEmpty { return name }
        guard let n = turn.speaker ?? turn.hint else { return "講者待確認" }
        return "講者 \(Self.code(n))" + (turn.speaker == nil ? "（暫定）" : "")
    }
    public static func code(_ n: Int) -> String {
        (0..<26).contains(n) ? String(UnicodeScalar(65 + n)!) : String(n + 1)
    }
}
public struct LiveEvent: Decodable, Sendable {
    public var kind: String
    public var text: String?
    public var speaker: Int?
    public var hint: Int?
    public var at: Double?
    public var end: Double?
    public var turns: [Turn]?
    public var health_check: Bool?
}
public struct RecordingMark: Codable, Sendable {
    public var id = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
    public var tag: String
    public var spans: [Span]
    public var note: String = ""
    public struct Span: Codable, Sendable { public var start: Double; public var end: Double }
    public init(tag: String = "重點", start: Double, end: Double) {
        self.tag = tag; spans = [.init(start: start, end: end)]
    }
}
public enum JSONValue: Codable, Equatable, Sendable {
    case object([String: JSONValue]), array([JSONValue]), string(String), number(Double), bool(Bool), null
    public init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let value = try? c.decode(Bool.self) { self = .bool(value) }
        else if let value = try? c.decode(Double.self) { self = .number(value) }
        else if let value = try? c.decode(String.self) { self = .string(value) }
        else if let value = try? c.decode([JSONValue].self) { self = .array(value) }
        else { self = .object(try c.decode([String: JSONValue].self)) }
    }
    public func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .object(let v): try c.encode(v)
        case .array(let v): try c.encode(v)
        case .string(let v): try c.encode(v)
        case .number(let v): try c.encode(v)
        case .bool(let v): try c.encode(v)
        case .null: try c.encodeNil()
        }
    }
    public subscript(_ key: String) -> JSONValue? { if case .object(let v) = self { v[key] } else { nil } }
    public var string: String? { if case .string(let v) = self { v } else { nil } }
    public var number: Double? { if case .number(let v) = self { v } else { nil } }
    public var array: [JSONValue] { if case .array(let v) = self { v } else { [] } }
    public var prettyText: String {
        switch self {
        case .string(let s): return s
        case .object(let d): return d.keys.sorted().map { "\($0)：\(d[$0]!.prettyText)" }.joined(separator: "\n")
        case .array(let a): return a.map(\.prettyText).joined(separator: "\n\n")
        case .number(let n): return String(n)
        case .bool(let b): return b ? "是" : "否"
        case .null: return ""
        }
    }
}
