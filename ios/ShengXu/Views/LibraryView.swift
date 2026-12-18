import SwiftUI
import AVFoundation
import ShengXuCore

struct LibraryView: View {
    @EnvironmentObject var model: AppModel
    var body: some View {
        List {
            let pending = model.drafts.filter { $0.state != .uploaded && $0.id != model.active?.id }
            if !pending.isEmpty {
                Section("裝置中的原音 · 待核對或補傳") {
                    ForEach(pending) { draft in
                        VStack(alignment: .leading, spacing: 9) {
                            Text(draft.topic.isEmpty ? "未命名錄音" : draft.topic).font(.headline)
                            Text("\(draft.createdAt.formatted(date: .abbreviated, time: .shortened)) · \(Brand.time(draft.duration))").font(.caption).foregroundStyle(.secondary)
                            if let error = draft.error { Text(error).font(.caption).foregroundStyle(.orange) }
                            HStack {
                                Button("補傳並校正全稿", systemImage: "icloud.and.arrow.up") { Task { await model.upload(draft) } }.disabled(model.busy)
                                Spacer()
                                LocalAudioShare(draft: draft)
                            }.buttonStyle(.borderless)
                        }.padding(.vertical, 6)
                    }
                }
            }
            Section("伺服器錄音") {
                if model.meetings.isEmpty { ContentUnavailableView("尚無錄音", systemImage: "tray", description: Text("本機原音即使尚未上傳，也會列在上方。")) }
                ForEach(model.meetings) { meeting in
                    NavigationLink { MeetingDetailView(meeting: meeting) } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            Text(meeting.title).font(.headline)
                            HStack { if let at = meeting.created_at { Text(Date(timeIntervalSince1970: at), style: .date); Text(Date(timeIntervalSince1970: at), style: .time) }; Spacer(); Text(meeting.state == "complete" ? "原音已保存" : "錄音中或待補傳") }.font(.caption).foregroundStyle(.secondary)
                            if let status = meeting.speech?["status"]?.string { Text(statusText(status)).font(.caption).foregroundStyle(Brand.green) }
                        }.padding(.vertical, 6)
                    }
                }
            }
            if !model.message.isEmpty { Section { Text(model.message).font(.footnote).foregroundStyle(.secondary) } }
        }.navigationTitle("錄音清單").refreshable { await model.refresh() }
            .toolbar { Button("重新整理", systemImage: "arrow.clockwise") { Task { await model.refresh() } } }
    }
    private func statusText(_ status: String) -> String {
        switch status { case "working": "辨識／校正中"; case "complete": "逐字稿已完成"; case "preview": "已有即時暫稿"; case "failed": "辨識未完成，原音仍保留"; default: "等待辨識" }
    }
}
struct LocalAudioShare: View {
    @EnvironmentObject var model: AppModel
    let draft: RecordingDraft
    @State private var url: URL?
    var body: some View {
        Group { if let url { ShareLink(item: url) { Label("匯出原音", systemImage: "square.and.arrow.up") } } }
            .task { url = await model.localAudio(draft) }
    }
}
struct MeetingDetailView: View {
    @EnvironmentObject var model: AppModel
    let meeting: Meeting
    @State private var speech: Transcript?
    @State private var error = ""
    @State private var player: AVAudioPlayer?
    @State private var audioURL: URL?
    @State private var downloading = false
    @State private var note = ""
    @State private var noteRevision = 0
    @State private var noteDirty = false
    @State private var savingNote = false
    var body: some View {
        List {
            Section("錄音狀態") {
                Text(meeting.state == "complete" ? "伺服器已收到完整原音" : "錄音中或等待裝置補傳")
                if let speech { Text(speech.final ? "會後全稿已校正" : "文字與講者仍是暫稿，會後再校正") }
                if meeting.state == "complete" {
                    Button(downloading ? "下載原音中…" : player?.isPlaying == true ? "停止回聽" : "下載並回聽原音", systemImage: player?.isPlaying == true ? "stop.circle" : "play.circle") { Task { await play() } }.disabled(downloading)
                    if let audioURL { ShareLink(item: audioURL) { Label("分享原音", systemImage: "square.and.arrow.up") } }
                }
            }
            if let speech {
                Section("逐字稿") {
                    ShareLink(item: transcriptText(speech)) { Label("匯出文字", systemImage: "square.and.arrow.up") }
                    ForEach(Array(speech.turns.enumerated()), id: \.offset) { _, turn in TranscriptRow(turn: turn, speech: speech) }
                }
                Section("會議筆記") {
                    TextEditor(text: Binding(get: { note }, set: { note = $0; noteDirty = true })).frame(minHeight: 120)
                    Button(savingNote ? "儲存中…" : "儲存筆記") { Task { await saveNote() } }.disabled(savingNote || !noteDirty)
                }
                if let minutes = speech.minutes { MinutesView(value: minutes, meetingID: meeting.id) }
            } else { ProgressView("讀取會議…") }
            if !error.isEmpty { Section { Text(error).foregroundStyle(.orange).textSelection(.enabled) } }
        }.navigationTitle(meeting.title).navigationBarTitleDisplayMode(.inline)
            .task {
                while !Task.isCancelled {
                    await load()
                    if speech?.final == true { break }
                    try? await Task.sleep(for: .seconds(4))
                }
            }.refreshable { await load() }
            .onDisappear { player?.stop() }
    }
    private func load() async {
        guard let api = model.api else { return }
        do {
            let next = try await api.transcript(meeting.id); speech = next
            if !noteDirty { note = next.marks?["meeting_note"]?.string ?? ""; noteRevision = Int(next.marks?["note_revision"]?.number ?? 0); noteDirty = false }
        } catch { self.error = error.localizedDescription }
    }
    private func saveNote() async {
        guard let api = model.api else { return }; savingNote = true; defer { savingNote = false }
        do {
            let body: JSONValue = .object(["text": .string(note), "revision": .number(Double(noteRevision))])
            _ = try await api.request("/api/meetings/\(meeting.id)/meeting-note", method: "PUT", body: JSONEncoder().encode(body))
            noteDirty = false; await load()
        } catch { self.error = error.localizedDescription }
    }
    private func play() async {
        if player?.isPlaying == true { player?.stop(); return }
        guard let api = model.api else { return }; downloading = true; defer { downloading = false }
        do {
            let path = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("Playback/\(meeting.id).audio")
            if !FileManager.default.fileExists(atPath: path.path) { try await api.downloadAudio(meeting.id, to: path) }
            audioURL = path; player = try AVAudioPlayer(contentsOf: path)
            // Keep the active play-and-record session; playback never reconfigures the microphone.
            player?.prepareToPlay(); player?.play()
        } catch { self.error = error.localizedDescription }
    }
    private func transcriptText(_ speech: Transcript) -> String {
        speech.turns.map { "\(Brand.time($0.at)) \(speech.name(for: $0))\n\($0.text)" }.joined(separator: "\n\n")
    }
}
struct MinutesView: View {
    @EnvironmentObject var model: AppModel
    let value: JSONValue
    let meetingID: String
    @State private var selected: JSONValue?
    @State private var error = ""
    private var notes: JSONValue? { selected?["notes"] ?? value["notes"] }
    private let groups = [("discussion", "討論重點"), ("decisions", "決議"), ("actions", "待辦"), ("followups", "後續追蹤"), ("questions", "待釐清")]
    var body: some View {
        Section("會議紀錄") {
            if let notes {
                if let overview = notes["overview"]?.string { Text(overview).textSelection(.enabled) }
                ForEach(groups, id: \.0) { key, title in
                    let rows = notes[key]?.array ?? []
                    if !rows.isEmpty {
                        Text(title).font(.headline).padding(.top, 8)
                        ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                            VStack(alignment: .leading, spacing: 4) {
                                Text(row["text"]?.string ?? "").textSelection(.enabled)
                                if let owner = row["owner"]?.string, !owner.isEmpty { Text("負責：\(owner)").font(.caption).foregroundStyle(.secondary) }
                                if let due = row["due"]?.string, !due.isEmpty { Text("期限：\(due)").font(.caption).foregroundStyle(.secondary) }
                            }
                        }
                    }
                }
                ShareLink(item: notesText(notes)) { Label("匯出會議紀錄", systemImage: "square.and.arrow.up") }
            } else { Text(value["message"]?.string ?? (value["status"]?.string == "working" ? "會議紀錄整理中…" : "尚無會議紀錄。")) }
            ForEach(Array((value["history"]?.array ?? []).enumerated()), id: \.offset) { _, version in
                if let number = version["number"]?.number {
                    Button("檢視第 \(Int(number)) 版") { Task {
                        do { if let api = model.api { selected = try JSONDecoder().decode(JSONValue.self, from: await api.request("/api/meetings/\(meetingID)/minutes/versions/\(Int(number))")) } }
                        catch { self.error = error.localizedDescription }
                    } }
                }
            }
            if selected != nil { Button("返回最新版本") { selected = nil } }
            if !error.isEmpty { Text(error).foregroundStyle(.orange) }
        }
    }
    private func notesText(_ notes: JSONValue) -> String {
        ([notes["overview"]?.string ?? ""] + groups.map { key, title in
            let rows = notes[key]?.array ?? []
            return rows.isEmpty ? "" : title + "\n" + rows.compactMap { $0["text"]?.string }.joined(separator: "\n")
        }).filter { !$0.isEmpty }.joined(separator: "\n\n")
    }
}
