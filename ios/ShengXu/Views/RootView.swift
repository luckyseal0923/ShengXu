import SwiftUI
import ShengXuCore

enum Brand {
    static let green = Color(red: 0.12, green: 0.39, blue: 0.32)
    static let background = Color(red: 0.95, green: 0.97, blue: 0.95)
    static let speakers: [Color] = [.green, .blue, .orange, .purple, .pink, .teal]
    static func time(_ value: Double) -> String {
        let n = max(0, Int(value)); return n >= 3600 ? String(format: "%02d:%02d:%02d", n / 3600, n / 60 % 60, n % 60) : String(format: "%02d:%02d", n / 60, n % 60)
    }
}
struct RootView: View {
    @EnvironmentObject var model: AppModel
    var body: some View {
        Group {
            if model.loading { ProgressView("開啟聲緒…") }
            else if !model.authenticated { LoginView() }
            else {
                TabView {
                    NavigationStack { RecordingView() }.tabItem { Label("錄音", systemImage: "waveform") }
                    NavigationStack { LibraryView() }.tabItem { Label("錄音清單", systemImage: "tray.full") }
                    NavigationStack { SettingsView() }.tabItem { Label("設定", systemImage: "gearshape") }
                }
            }
        }.background(Brand.background)
    }
}
struct LoginView: View {
    @EnvironmentObject var model: AppModel
    @State private var server = "https://shengxu.wfhai.org"
    @State private var username = ""
    @State private var password = ""
    @State private var replacement = ""
    @State private var changePassword = false
    var body: some View {
        NavigationStack {
            Form {
                Section {
                    HStack(spacing: 16) {
                        Text("聲").font(.largeTitle.bold()).padding(16).foregroundStyle(.white).background(Brand.green, in: RoundedRectangle(cornerRadius: 18))
                        VStack(alignment: .leading, spacing: 6) { Text("聲緒 ShengXu").font(.title2.bold()); Text("錄下原音，接住每段討論。").foregroundStyle(.secondary) }
                    }.padding(.vertical, 14)
                }
                Section("登入聲緒") {
                    TextField("Email 帳號", text: $username).textContentType(.username).keyboardType(.emailAddress).textInputAutocapitalization(.never).autocorrectionDisabled()
                    SecureField("密碼", text: $password).textContentType(.password)
                    Toggle("首次登入需更改密碼", isOn: $changePassword)
                    if changePassword { SecureField("新密碼（至少含 6 個數字）", text: $replacement).textContentType(.newPassword) }
                    Button {
                        Task { await model.login(server: server, username: username, password: password, newPassword: changePassword ? replacement : nil); password = ""; replacement = "" }
                    } label: { HStack { Spacer(); if model.working { ProgressView() } else { Text("登入").bold() }; Spacer() } }
                    .disabled(model.working || username.isEmpty || password.isEmpty)
                }
                if !model.message.isEmpty { Section { Text(model.message).foregroundStyle(.orange).textSelection(.enabled) } }
                Section { DisclosureGroup("伺服器網址") { TextField("HTTPS 網址", text: $server).keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled() } }
                Section { Link("註冊帳號", destination: URL(string: "https://shengxu.wfhai.org/register")!); Link("隱私權說明", destination: URL(string: "https://shengxu.wfhai.org/privacy")!) }
            }.navigationTitle("歡迎使用聲緒")
        }
    }
}
struct SettingsView: View {
    @EnvironmentObject var model: AppModel
    @AppStorage("keepScreenAwake") private var keepScreenAwake = false
    var body: some View {
        Form {
            Section("帳號") { Text(model.credentials?.username ?? ""); Text(model.credentials?.server.origin ?? "").font(.caption).foregroundStyle(.secondary) }
            Section("錄音") {
                Toggle("錄音時保持螢幕常亮", isOn: $keepScreenAwake)
                Text("原生收音支援背景與鎖屏。通話、鬧鐘或系統音訊中斷仍可能暫停收音；App 會顯示中斷並保留原音。").font(.footnote).foregroundStyle(.secondary)
                Text("原音先保存在這部裝置。網路中斷時保留待補傳，不會改送其他模型。").font(.footnote).foregroundStyle(.secondary)
            }
            Section("關於") {
                LabeledContent("App 版本", value: "0.1.0")
                Link("聲緒網站", destination: model.credentials?.server.url ?? URL(string: "https://shengxu.wfhai.org")!)
                Link("隱私權說明", destination: URL(string: "https://shengxu.wfhai.org/privacy")!)
                Text("裝置中的原音不會因登出而刪除，回到同一帳號即可核對與補傳。").font(.footnote)
            }
            if !model.message.isEmpty { Section { Text(model.message).font(.footnote).foregroundStyle(.secondary) } }
            Section { Button("登出", role: .destructive) { Task { await model.logout() } }.disabled(model.busy) }
        }.navigationTitle("設定")
    }
}
