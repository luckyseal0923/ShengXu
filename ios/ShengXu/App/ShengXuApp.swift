import SwiftUI
import UIKit

@main struct ShengXuApp: App {
    @StateObject private var model = AppModel()
    @Environment(\.scenePhase) private var scenePhase
    @AppStorage("keepScreenAwake") private var keepScreenAwake = false
    var body: some Scene {
        WindowGroup {
            RootView().environmentObject(model).tint(Brand.green)
                .task { await model.bootstrap() }
                .onChange(of: scenePhase) { _, value in
                    UIApplication.shared.isIdleTimerDisabled = keepScreenAwake && model.capturing && value == .active
                    if value == .active { Task { await model.returnedToForeground() } }
                }
                .onChange(of: keepScreenAwake) { _, value in UIApplication.shared.isIdleTimerDisabled = value && model.capturing && scenePhase == .active }
                .onChange(of: model.capturing) { _, value in UIApplication.shared.isIdleTimerDisabled = keepScreenAwake && value && scenePhase == .active }
        }
    }
}
