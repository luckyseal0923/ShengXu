import SwiftUI
import ShengXuCore

struct RecordingView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.horizontalSizeClass) private var sizeClass
    @State private var confirmStart = false
    @State private var confirmStop = false
    @State private var showNames = false
    var body: some View {
        ScrollView {
            if sizeClass == .regular {
                HStack(alignment: .top, spacing: 24) { controls.frame(width: 330); transcript }.padding(24)
            } else { VStack(spacing: 20) { controls; transcript }.padding(18) }
        }.background(Brand.background).navigationTitle("聲緒錄音")
            .toolbar { ToolbarItem(placement: .topBarTrailing) { if model.speech?.turns.isEmpty == false { Button("講者", systemImage: "person.2") { showNames = true } } } }
            .onChange(of: model.selectedASR) { _, _ in if model.settings?.local.realtime == true { Task { await model.warmModels() } } }
            .onChange(of: model.provider) { _, value in if value == .local && model.settings?.local.realtime == true { Task { await model.warmModels() } } }
            .sheet(isPresented: $showNames) { SpeakerNamesView().environmentObject(model) }
            .confirmationDialog("開始會議錄音？", isPresented: $confirmStart, titleVisibility: .visible) {
                Button("同意並開始錄音") { Task { await model.start() } }
            } message: { Text(model.provider == .local ? "原音會保存在這部裝置與聲緒伺服器，文字和講者交由你的 Mac 處理。請確認已取得與會者同意。" : "原音會保存在裝置與聲緒伺服器，音訊交由 Deepgram 辨識；啟用摘要時交由 Gemini 整理。請確認已取得與會者同意。") }
            .confirmationDialog("確定結束本場錄音？", isPresented: $confirmStop, titleVisibility: .visible) {
                Button("確定結束", role: .destructive) { Task { await model.stop() } }
                Button("繼續錄音", role: .cancel) {}
            } message: { Text("確認期間仍持續收音，結束後儲存原音並校正全稿。") }
    }
    private var controls: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack { Label(model.capturing ? (model.phase == .interrupted ? "收音中斷" : "錄音中") : "準備錄音", systemImage: model.capturing ? "record.circle" : "mic").foregroundStyle(model.phase == .interrupted ? .orange : Brand.green); Spacer() }
            Text(Brand.time(model.duration)).font(.system(size: 52, weight: .semibold, design: .rounded)).monospacedDigit().accessibilityLabel("已錄製 \(Brand.time(model.duration))")
            if !model.capturing {
                TextField("會議主題（選填）", text: Binding(get: { model.topic }, set: { model.topic = String($0.prefix(120)) })).textFieldStyle(.roundedBorder).submitLabel(.done).disabled(model.busy)
                Picker("辨識方式", selection: $model.provider) { Text("地端 Mac").tag(Provider.local); Text("雲端").tag(Provider.cloud) }.pickerStyle(.segmented).disabled(model.busy)
                if model.provider == .local {
                    if let models = model.settings?.local.asr_models, !models.isEmpty {
                        Picker("語音模型", selection: $model.selectedASR) { ForEach(models) { Text($0.label ?? $0.id).tag($0.id) } }.disabled(model.busy)
                    }
                    Text(model.settings?.local.message ?? "無法確認地端狀態；仍可先保存本機原音。").font(.footnote).foregroundStyle(.secondary)
                    Button("準備地端模型", systemImage: "sparkles") { Task { await model.warmModels() } }.disabled(model.busy)
                }
            }
            if model.capturing {
                VStack(alignment: .leading, spacing: 6) {
                    ProgressView(value: min(1, model.level * 5)).tint(model.level > 0.8 ? .orange : Brand.green)
                    Text(model.level < 0.008 ? "目前安靜或聲音偏小" : model.level > 0.8 ? "音量過大，請拉遠麥克風" : "正在收音").font(.caption)
                    if !model.inputRoute.isEmpty { Text(model.inputRoute).font(.caption).foregroundStyle(.secondary) }
                }
                if model.phase == .interrupted && model.canResume { Button("恢復收音", systemImage: "mic.badge.plus") { model.resumeCapture() } }
                Button { Task { await model.flag() } } label: { Label("標記剛才 15 秒", systemImage: "star") }.buttonStyle(.bordered).disabled(model.duration <= 0)
                Button(role: .destructive) { confirmStop = true } label: { Label("結束錄音", systemImage: "stop.fill").frame(maxWidth: .infinity) }.buttonStyle(.borderedProminent).tint(.red)
            } else {
                Button { confirmStart = true } label: { Label(model.phase == .saving ? "保存中…" : "開始錄音", systemImage: "record.circle").frame(maxWidth: .infinity) }.buttonStyle(.borderedProminent).disabled(model.busy || !model.authenticated)
            }
            if model.phase == .preparing { ProgressView("啟動麥克風…") }
            if model.working && model.uploadProgress == nil { ProgressView("準備地端模型…") }
            if let value = model.uploadProgress { ProgressView("上傳原音", value: value); Button("稍後補傳") { model.cancelUpload() } }
            if !model.message.isEmpty { Text(model.message).font(.footnote).foregroundStyle(.secondary).textSelection(.enabled) }
        }.padding(20).background(.background, in: RoundedRectangle(cornerRadius: 22))
    }
    private var transcript: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack { Text("即時逐字稿").font(.title3.bold()); Spacer(); if model.speech?.final == true { Label("已校正", systemImage: "checkmark.seal").font(.caption).foregroundStyle(Brand.green) } }
            Text(model.liveStatus).font(.footnote).foregroundStyle(.secondary)
            LazyVStack(alignment: .leading, spacing: 18) {
                if let speech = model.speech {
                    ForEach(Array(speech.turns.enumerated()), id: \.offset) { _, turn in TranscriptRow(turn: turn, speech: speech) }
                }
                if !model.partial.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(model.partialSpeaker.map { "講者 \(Transcript.code($0))" + (model.partialTentative ? "（暫定）" : "") } ?? "講者待確認").font(.caption.bold()).foregroundStyle(Brand.green)
                        Text(model.partial).foregroundStyle(.secondary).textSelection(.enabled)
                    }.padding(14).frame(maxWidth: .infinity, alignment: .leading).background(Brand.green.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
                }
                if model.speech?.turns.isEmpty != false, model.partial.isEmpty { ContentUnavailableView("等待新發言", systemImage: "waveform", description: Text("收音、命名或切換 App 時，原音由同一個錄音工作持續保存。")) }
            }
        }.frame(maxWidth: .infinity, alignment: .leading).padding(20).background(.background, in: RoundedRectangle(cornerRadius: 22))
    }
}
struct TranscriptRow: View {
    let turn: Turn
    let speech: Transcript
    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                Circle().fill(Brand.speakers[abs(turn.speaker ?? 0) % Brand.speakers.count]).frame(width: 8, height: 8)
                Text(Brand.time(turn.at)).monospacedDigit(); Text(speech.name(for: turn)).bold()
            }.font(.caption).foregroundStyle(Brand.green)
            Text(turn.text).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
        }.padding(.vertical, 5)
    }
}
struct SpeakerNamesView: View {
    @EnvironmentObject var model: AppModel
    @Environment(\.dismiss) private var dismiss
    @State private var edits: [String: String] = [:]
    @State private var saving = false
    @State private var error = ""
    private var keys: [String] { Array(Set(model.speech?.turns.compactMap { $0.key(final: model.speech?.final == true) } ?? [])).sorted() }
    var body: some View {
        NavigationStack {
            Form {
                Section { Text("修改顯示姓名不會暫停錄音或改變講者編號。").font(.footnote) }
                ForEach(keys, id: \.self) { key in
                    Section("講者 \(Int(key.dropFirst().split(separator: "_")[0]).map(Transcript.code) ?? key)") {
                        TextField("姓名或職稱", text: Binding(get: { edits[key] ?? model.speech?.aliases?[key] ?? "" }, set: { edits[key] = String($0.prefix(40)) })).submitLabel(.done)
                    }
                }
                if !error.isEmpty { Text(error).foregroundStyle(.orange) }
            }.navigationTitle("講者姓名").toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("關閉") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button(saving ? "儲存中…" : "儲存") { Task {
                    saving = true; defer { saving = false }
                    do { for (key, name) in edits { try await model.rename(key: key, name: name) }; dismiss() } catch { self.error = error.localizedDescription }
                } }.disabled(saving) }
            }
        }
    }
}
