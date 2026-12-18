import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public protocol HTTPTransport: Sendable {
    func data(for request: URLRequest) async throws -> (Data, HTTPURLResponse)
}
final class NoRedirects: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
}
public final class URLSessionTransport: HTTPTransport, @unchecked Sendable {
    private let delegate = NoRedirects()
    private let session: URLSession
    public init() {
        let c = URLSessionConfiguration.ephemeral
        c.httpShouldSetCookies = false; c.httpCookieStorage = nil
        c.timeoutIntervalForRequest = 90; c.timeoutIntervalForResource = 300
        session = URLSession(configuration: c, delegate: delegate, delegateQueue: nil)
    }
    public func data(for request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let response = response as? HTTPURLResponse else { throw ClientError.server(0, "伺服器沒有回應。") }
        return (data, response)
    }
}
public actor ShengXuAPI {
    public let server: ServerAddress
    private var credentials: Credentials?
    private let transport: any HTTPTransport
    private var nativeReady = false
    public init(server: ServerAddress, credentials: Credentials? = nil, transport: any HTTPTransport = URLSessionTransport()) {
        self.server = server; self.credentials = credentials; self.transport = transport
    }
    public func currentCredentials() -> Credentials? { credentials }
    public func restore(_ value: Credentials) throws {
        guard value.server == server else { throw ClientError.differentAccount }; credentials = value
    }
    public func request(_ path: String, method: String = "GET", query: [URLQueryItem] = [], body: Data? = nil,
                        contentType: String = "application/json", extra: [String: String] = [:]) async throws -> Data {
        var r = URLRequest(url: server.endpoint(path, query: query)); r.httpMethod = method; r.httpBody = body
        r.setValue(credentials?.marker ?? "device", forHTTPHeaderField: "X-ShengXu-Session")
        if let owner = credentials?.owner { r.setValue(owner, forHTTPHeaderField: "X-ShengXu-Owner") }
        if let cookie = credentials?.cookie { r.setValue(cookie, forHTTPHeaderField: "Cookie") }
        r.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        if body != nil { r.setValue(contentType, forHTTPHeaderField: "Content-Type") }
        for (k, v) in extra { r.setValue(v, forHTTPHeaderField: k) }
        let (data, response) = try await transport.data(for: r)
        guard (200..<300).contains(response.statusCode) else {
            if response.statusCode == 401 { throw ClientError.signedOut }
            let json = try? JSONDecoder().decode(JSONValue.self, from: data)
            throw ClientError.server(response.statusCode, json?["detail"]?.string ?? "伺服器回覆 HTTP \(response.statusCode)，原音仍保留在裝置。")
        }
        // The secure device cookie is never put into URLSession's disk cookie jar.
        let headers = response.allHeaderFields.reduce(into: [String: String]()) { result, item in
            if let k = item.key as? String, let v = item.value as? String { result[k] = v }
        }
        if let cookie = HTTPCookie.cookies(withResponseHeaderFields: headers, for: server.url).first(where: { $0.name == "__Host-shengxu" }) {
            if cookie.value.isEmpty { credentials?.cookie = nil }
            else { credentials?.cookie = "\(cookie.name)=\(cookie.value)" }
        }
        return data
    }
    public func login(username: String, password: String, newPassword: String? = nil) async throws -> Credentials {
        let old = credentials; credentials = nil
        var values = ["username": username, "password": password]
        if let newPassword { values["newPassword"] = newPassword }
        // Capture Set-Cookie from this response before a Credentials instance exists.
        var r = URLRequest(url: server.endpoint("/api/login", query: [.init(name: "persistent", value: "true")]))
        r.httpMethod = "POST"; r.setValue("device", forHTTPHeaderField: "X-ShengXu-Session")
        r.setValue("application/json", forHTTPHeaderField: "Content-Type"); r.httpBody = try JSONEncoder().encode(values)
        do {
            let (data, response) = try await transport.data(for: r)
            guard response.statusCode == 200 else {
                let error = try? JSONDecoder().decode(JSONValue.self, from: data)
                throw ClientError.server(response.statusCode, error?["detail"]?.string ?? "登入未成功，請確認帳號與密碼。")
            }
            let reply = try JSONDecoder().decode(LoginReply.self, from: data)
            if reply.changeRequired == true { throw ClientError.server(409, "首次登入需設定新密碼，請在下方填寫。") }
            guard reply.connected == true, let owner = reply.owner else { throw ClientError.signedOut }
            let headers = response.allHeaderFields.reduce(into: [String: String]()) { d, pair in
                if let k = pair.key as? String, let v = pair.value as? String { d[k] = v }
            }
            let cookie = HTTPCookie.cookies(withResponseHeaderFields: headers, for: server.url).first { $0.name == "__Host-shengxu" }
            guard reply.tab != nil || cookie != nil else { throw ClientError.signedOut }
            let value = Credentials(server: server, owner: owner, username: reply.username ?? username,
                tab: reply.tab, cookie: cookie.map { "\($0.name)=\($0.value)" })
            credentials = value; return value
        } catch { credentials = old; throw error }
    }
    public func validateSession() async throws -> Credentials {
        let data = try await request("/api/session")
        let reply = try JSONDecoder().decode(LoginReply.self, from: data)
        guard reply.connected == true, reply.owner == credentials?.owner, let value = credentials else { throw ClientError.signedOut }
        return value
    }
    public func logout() async throws { _ = try await request("/api/session", method: "DELETE"); credentials = nil }
    public func settings() async throws -> ModelSettings {
        let value = try JSONDecoder().decode(ModelSettings.self, from: await request("/api/transcription"))
        nativeReady = value.native_recording == true
        return value
    }
    public func meetings() async throws -> [Meeting] { try JSONDecoder().decode([Meeting].self, from: await request("/api/meetings")) }
    public func transcript(_ id: String) async throws -> Transcript { try JSONDecoder().decode(Transcript.self, from: await request("/api/meetings/\(id)/transcription")) }
    public func warm(_ model: String?) async throws {
        _ = try await request("/api/local-models/warmup", method: "POST", query: model.map { [.init(name: "asr_model", value: $0)] } ?? [])
    }
    public func createMeeting(_ draft: RecordingDraft) async throws -> Meeting {
        guard credentials?.owner == draft.owner, draft.server == server else { throw ClientError.differentAccount }
        if !nativeReady { _ = try await settings() }
        guard nativeReady else { throw ClientError.server(503, "請先更新聲緒伺服器的原生錄音支援，原音仍保留在裝置。") }
        var query: [URLQueryItem] = [.init(name: "transcribe", value: "true"), .init(name: "summarize", value: String(draft.summarize)),
            .init(name: "stream", value: "true"), .init(name: "provider", value: draft.provider.rawValue)]
        if let model = draft.asrModel, draft.provider == .local { query.append(.init(name: "asr_model", value: model)) }
        let body = draft.topic.isEmpty ? Data("null".utf8) : try JSONEncoder().encode(["topic": draft.topic])
        let data = try await request("/api/meetings", method: "POST", query: query, body: body,
                                     extra: ["X-ShengXu-Recording": draft.id])
        let meeting = try JSONDecoder().decode(Meeting.self, from: data)
        guard meeting.id == draft.id else { throw ClientError.server(409, "伺服器錄音識別碼不一致，原音已保留。") }
        return meeting
    }
    public func rename(_ id: String, key: String, name: String) async throws {
        _ = try await request("/api/meetings/\(id)/speaker-name", method: "PUT", body: JSONEncoder().encode(["key": key, "name": name]))
    }
    public func mark(_ id: String, mark: RecordingMark) async throws {
        _ = try await request("/api/meetings/\(id)/marks", method: "POST", body: JSONEncoder().encode(mark))
    }
    public func websocketRequest(_ meeting: String) throws -> (URLRequest, String) {
        guard let credentials else { throw ClientError.signedOut }
        var c = URLComponents(url: server.endpoint("/api/meetings/\(meeting)/live"), resolvingAgainstBaseURL: false)!
        c.scheme = "wss"
        var r = URLRequest(url: c.url!); r.setValue(server.origin, forHTTPHeaderField: "Origin")
        if let cookie = credentials.cookie { r.setValue(cookie, forHTTPHeaderField: "Cookie") }
        return (r, credentials.marker)
    }
}

extension ShengXuAPI {
    public func downloadAudio(_ id: String, to destination: URL) async throws {
        guard let credentials else { throw ClientError.signedOut }
        var request = URLRequest(url: server.endpoint("/api/meetings/\(id)/audio"))
        request.setValue(credentials.marker, forHTTPHeaderField: "X-ShengXu-Session")
        request.setValue(credentials.owner, forHTTPHeaderField: "X-ShengXu-Owner")
        if let cookie = credentials.cookie { request.setValue(cookie, forHTTPHeaderField: "Cookie") }
        let c = URLSessionConfiguration.ephemeral; c.httpShouldSetCookies = false; c.httpCookieStorage = nil
        let session = URLSession(configuration: c, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (file, response) = try await session.download(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw ClientError.server((response as? HTTPURLResponse)?.statusCode ?? 0, "原音下載未完成。") }
        try FileManager.default.createDirectory(at: destination.deletingLastPathComponent(), withIntermediateDirectories: true)
        if FileManager.default.fileExists(atPath: destination.path) { try FileManager.default.removeItem(at: destination) }
        try FileManager.default.moveItem(at: file, to: destination)
    }
}
