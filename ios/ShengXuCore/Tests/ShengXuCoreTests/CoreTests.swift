import Foundation
import AVFoundation
import Testing
@testable import ShengXuCore

@Test func serverValidationAndIsolation() throws {
    #expect(throws: ClientError.self) { try ServerAddress("http://example.com") }
    #expect(throws: ClientError.self) { try ServerAddress("https://password@example.com") }
    #expect(throws: ClientError.self) { try ServerAddress("https://example.com/api") }
    #expect(try ServerAddress("https://EXAMPLE.COM/") == ServerAddress("https://example.com"))
}
@Test func waveformSurvivesUnfinishedHeader() throws {
    let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: file) }
    var writer: WaveFile? = try WaveFile(url: file)
    try writer?.append(Data(repeating: 7, count: 3200)); writer = nil
    #expect(try WaveFile.repair(file) == 3200)
    let data = try Data(contentsOf: file)
    #expect(data.prefix(44) == WaveFile.header(bytes: 3200)); #expect(data.dropFirst(44) == Data(repeating: 7, count: 3200))
    #expect(throws: (any Error).self) { try WaveFile.repair(file.deletingLastPathComponent()) }
}
@Test func unexpectedWavIsNeverRewritten() throws {
    let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: file) }
    let original = Data(repeating: 9, count: 64); try original.write(to: file)
    #expect(throws: ClientError.self) { try WaveFile.repair(file) }; #expect(try Data(contentsOf: file) == original)
}
@Test func interruptedDraftIsRecoveredWithoutFinishingOrCrossingAccounts() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let store = try DraftStore(root: root), server = try ServerAddress("https://example.com")
    let draft = RecordingDraft(owner: "one", server: server, topic: "測試", provider: .local, asrModel: nil, summarize: false)
    try await store.save(draft)
    let writer = try WaveFile(url: await store.audioURL(draft.id)); try writer.append(Data(repeating: 0, count: 16000)); try writer.finish()
    let own = try await store.recover(owner: "one", server: server)
    #expect(own.count == 1); #expect(own[0].state == .interrupted); #expect(own[0].duration == 0.5)
    #expect(try await store.list(owner: "two", server: server).isEmpty)
    await #expect(throws: ClientError.self) { try await store.audioURL("../../outside") }
}
@Test func provisionalAndFinalSpeakerNamesUseServerIdentities() throws {
    let data = Data(#"{"status":"preview","final":false,"turns":[{"at":0,"end":1,"text":"你好","speaker":1},{"at":1,"end":2,"text":"繼續","speaker":null,"hint":1}],"aliases":{"v1":"主持人"}}"#.utf8)
    let speech = try JSONDecoder().decode(Transcript.self, from: data)
    #expect(speech.name(for: speech.turns[0]) == "主持人")
    #expect(speech.name(for: speech.turns[1]) == "講者 B（暫定）")
}
actor MockHTTP: HTTPTransport {
    var requests: [URLRequest] = []
    var failPartOnce = true
    func data(for r: URLRequest) async throws -> (Data, HTTPURLResponse) {
        requests.append(r)
        var status = 200, text = "{}", fields: [String: String] = [:]
        switch r.url!.path {
        case "/api/login":
            text = #"{"connected":true,"owner":"one","username":"user"}"#
            fields["Set-Cookie"] = "__Host-shengxu=secret; Path=/; Secure; HttpOnly; SameSite=Strict"
        case "/api/transcription": text = #"{"configured":true,"native_recording":true,"local":{"configured":true}}"#
        case "/api/meetings": text = "{\"id\":\"\(r.value(forHTTPHeaderField: "X-ShengXu-Recording") ?? "abc")\",\"state\":\"recording\"}"
        case let path where path.hasSuffix("/parts/1") && failPartOnce: status = 503; text = #"{"detail":"network"}"#; failPartOnce = false
        default: break
        }
        return (Data(text.utf8), HTTPURLResponse(url: r.url!, statusCode: status, httpVersion: nil, headerFields: fields)!)
    }
    func all() -> [URLRequest] { requests }
}
@Test func nativeAuthenticationKeepsDeviceCookieAndOriginScoped() async throws {
    let transport = MockHTTP(), server = try ServerAddress("https://example.com"), api = ShengXuAPI(server: server, transport: transport)
    let c = try await api.login(username: "user", password: "password")
    #expect(c.cookie == "__Host-shengxu=secret"); #expect(c.marker == "device")
    _ = try await api.request("/api/meetings")
    let request = await transport.all().last!
    #expect(request.value(forHTTPHeaderField: "Cookie") == c.cookie)
    #expect(request.value(forHTTPHeaderField: "X-ShengXu-Owner") == "one")
    let (ws, marker) = try await api.websocketRequest("abc")
    #expect(ws.url?.scheme == "wss"); #expect(ws.value(forHTTPHeaderField: "Origin") == server.origin); #expect(marker == "device")
}
@Test func uploadResumesAcknowledgedPartsAndFinishesOnlyAfterAllAudio() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let transport = MockHTTP(), server = try ServerAddress("https://example.com")
    let api = ShengXuAPI(server: server, credentials: .init(server: server, owner: "one", username: "user", tab: "ticket"), transport: transport)
    let store = try DraftStore(root: root)
    var draft = RecordingDraft(owner: "one", server: server, topic: "測試", provider: .local, asrModel: nil, summarize: false)
    draft.state = .pendingUpload; try await store.save(draft)
    let writer = try WaveFile(url: await store.audioURL(draft.id)); try writer.append(Data(repeating: 0, count: 4 * 1024 * 1024 + 3200)); try writer.finish()
    let upload = UploadService(api: api, store: store)
    await #expect(throws: ClientError.self) { try await upload.upload(id: draft.id) }
    let pending = try await store.load(draft.id)
    #expect(pending.uploadedParts == 1); #expect(pending.state == .pendingUpload)
    #expect(await transport.all().filter { $0.url!.path.hasSuffix("/finish") }.isEmpty)
    _ = try await upload.upload(id: draft.id)
    let requests = await transport.all()
    #expect(requests.filter { $0.url!.path == "/api/meetings" }.count == 1)
    #expect(requests.filter { $0.url!.path.hasSuffix("/parts/0") }.count == 1)
    #expect(requests.filter { $0.url!.path.hasSuffix("/parts/1") }.count == 2)
    #expect(requests.last!.url!.path.hasSuffix("/finish"))
    #expect(try await store.load(draft.id).state == .uploaded)
    #expect(requests.first(where: { $0.url!.path == "/api/meetings" })!.value(forHTTPHeaderField: "X-ShengXu-Recording") == draft.id)
}


@Test func resamplingAndFilePacketsStayAligned() async throws {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: url) }
    let events = AsyncStream<CaptureEvent>.makeStream(bufferingPolicy: .bufferingNewest(100))
    let pipe = try AudioPipe(url: url, continuation: events.continuation)
    let receiver = Task { () -> (Data, Bool) in
        var bytes = Data(), aligned = true
        for await event in events.stream {
            if case .packet(let packet) = event {
                bytes.append(packet.data); aligned = aligned && UInt64(bytes.count) == packet.totalBytes
            }
        }
        return (bytes, aligned)
    }
    let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 44_100, channels: 2, interleaved: false)!
    for block in 0..<20 {
        let input = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: 4410)!
        input.frameLength = 4410
        for i in 0..<4410 {
            let value = Float(sin(Double(i+block*4410)*2*Double.pi*430/44100)*0.05)
            input.floatChannelData![0][i] = value; input.floatChannelData![1][i] = value
        }
        pipe.accept(input)
    }
    let size = try await pipe.finish(); events.continuation.finish()
    let (packets, aligned) = await receiver.value
    #expect(aligned); #expect(UInt64(packets.count) == size)
    #expect(abs(Int(size)-64_000) < 128)
    let disk = try Data(contentsOf: url)
    #expect(disk.dropFirst(44) == packets); #expect(disk.prefix(44) == WaveFile.header(bytes: size))
}
