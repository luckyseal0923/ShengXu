import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

public enum LiveUpdate: Sendable {
    case event(LiveEvent), disconnected(String)
}
public actor LiveConnection {
    public nonisolated let updates: AsyncStream<LiveUpdate>
    private let continuation: AsyncStream<LiveUpdate>.Continuation
    private var socket: URLSessionWebSocketTask?
    private var session: URLSession?
    private var receiver: Task<Void, Never>?
    private var sender: Task<Void, Never>?
    private var waiting: [Data] = []
    private var ready = false
    private var stopped = false
    private var supportsHealth = false
    public init() {
        let stream = AsyncStream<LiveUpdate>.makeStream(bufferingPolicy: .bufferingNewest(100))
        updates = stream.stream; continuation = stream.continuation
    }
    public func connect(api: ShengXuAPI, meeting: String) async throws {
        let (request, marker) = try await api.websocketRequest(meeting)
        guard !stopped else { throw ClientError.liveUnavailable }
        guard socket == nil else { return }
        let config = URLSessionConfiguration.ephemeral; config.httpShouldSetCookies = false; config.httpCookieStorage = nil
        config.timeoutIntervalForRequest = 30
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        self.session = session
        let ws = session.webSocketTask(with: request); socket = ws; ws.resume()
        try await ws.send(.string(marker))
        receiver = Task { await self.receive(ws) }
    }
    public func enqueue(_ pcm: Data) {
        guard !stopped, !pcm.isEmpty else { return }
        // Preserve time order. A broken connection never grows an unbounded queue
        // or discards packets while claiming that captions remain continuous.
        guard waiting.count < 80 else { fail(); return }
        waiting.append(pcm); pump()
    }
    private func pump() {
        guard ready, sender == nil, !stopped, socket != nil else { return }
        sender = Task { await self.sendQueued() }
    }
    private func sendQueued() async {
        defer { sender = nil }
        while !waiting.isEmpty, !stopped, let ws = socket {
            let data = waiting.removeFirst()
            do { try await ws.send(.data(data)) } catch { fail(); return }
        }
    }
    private func receive(_ ws: URLSessionWebSocketTask) async {
        do {
            while !Task.isCancelled, !stopped {
                let message = try await ws.receive()
                let data: Data
                switch message { case .string(let text): data = Data(text.utf8); case .data(let value): data = value; @unknown default: continue }
                let event = try JSONDecoder().decode(LiveEvent.self, from: data)
                if event.kind == "ready" { ready = true; supportsHealth = event.health_check == true; pump() }
                continuation.yield(.event(event))
            }
        } catch { if !stopped { fail() } }
    }
    public func check() async {
        guard ready, supportsHealth, !stopped, let socket else { return }
        do { try await socket.send(.string("check")) } catch { fail() }
    }
    public func stop() async {
        guard !stopped else { return }
        if let sender { await sender.value }
        if let socket, ready { try? await socket.send(.string("stop")) }
        stopped = true; receiver?.cancel(); sender?.cancel()
        socket?.cancel(with: .normalClosure, reason: nil); socket = nil
        session?.invalidateAndCancel(); session = nil; waiting.removeAll(); continuation.finish()
    }
    private func fail() {
        guard !stopped else { return }
        stopped = true; ready = false; waiting.removeAll()
        socket?.cancel(with: .goingAway, reason: nil); socket = nil
        session?.invalidateAndCancel(); session = nil
        continuation.yield(.disconnected(ClientError.liveUnavailable.localizedDescription)); continuation.finish()
    }
}
