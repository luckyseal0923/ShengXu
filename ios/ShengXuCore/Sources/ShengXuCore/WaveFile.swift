import Foundation

/// Called only on the recorder's serial IO queue. The file remains recoverable
/// after process termination; no in-memory audio buffer is the sole copy.
public final class WaveFile: @unchecked Sendable {
    public static let rate = 16_000
    public private(set) var bytes: UInt64 = 0
    private var handle: FileHandle?
    private var checkpoint: UInt64 = 0
    public init(url: URL) throws {
        guard FileManager.default.createFile(atPath: url.path, contents: Self.header(bytes: 0)) else { throw ClientError.invalidAudio }
        handle = try FileHandle(forUpdating: url); try handle?.seekToEnd()
    }
    public func append(_ data: Data) throws {
        guard let handle, data.count.isMultiple(of: 2) else { throw ClientError.invalidAudio }
        guard bytes + UInt64(data.count) < UInt64(UInt32.max) - 36 else { throw ClientError.tooLarge }
        try handle.write(contentsOf: data); bytes += UInt64(data.count)
        if bytes - checkpoint >= 32_000 { try synchronize(); checkpoint = bytes }
    }
    public func synchronize() throws {
        guard let handle else { return }
        try handle.seek(toOffset: 0); try handle.write(contentsOf: Self.header(bytes: bytes))
        try handle.seekToEnd(); try handle.synchronize()
    }
    public func finish() throws { try synchronize(); try handle?.close(); handle = nil }
    deinit { try? handle?.close() }
    public static func header(bytes: UInt64) -> Data {
        var data = Data()
        func word<T: FixedWidthInteger>(_ n: T) { var value = n.littleEndian; withUnsafeBytes(of: &value) { data.append(contentsOf: $0) } }
        data.append(contentsOf: "RIFF".utf8); word(UInt32(bytes + 36)); data.append(contentsOf: "WAVEfmt ".utf8)
        word(UInt32(16)); word(UInt16(1)); word(UInt16(1)); word(UInt32(rate)); word(UInt32(rate * 2))
        word(UInt16(2)); word(UInt16(16)); data.append(contentsOf: "data".utf8); word(UInt32(bytes)); return data
    }
    @discardableResult public static func repair(_ url: URL) throws -> UInt64 {
        let h = try FileHandle(forUpdating: url); defer { try? h.close() }
        let size = try h.seekToEnd(); guard size >= 44, size - 44 < UInt64(UInt32.max) - 36 else { throw ClientError.invalidAudio }
        try h.seek(toOffset: 0); let old = try h.read(upToCount: 44) ?? Data()
        let expected = header(bytes: 0)
        guard old.prefix(4) == expected.prefix(4), old[8..<40] == expected[8..<40] else { throw ClientError.invalidAudio }
        let count = (size - 44) / 2 * 2
        try h.truncate(atOffset: count + 44); try h.seek(toOffset: 0); try h.write(contentsOf: header(bytes: count)); try h.synchronize()
        return count
    }
}
