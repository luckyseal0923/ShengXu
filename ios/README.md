# 聲緒 iPhone／iPad 原生 App

開發中的 SwiftUI App，最低 iOS／iPadOS 17。以 GitHub `main` 的 SX-261219-14 程式為基礎；原生 App 版本為 0.1.0。原生錄音引擎使用 AVAudioSession／AVAudioEngine，不依賴網頁錄音或 WebView。

**目前尚未產生可安裝的 IPA，也未完成 iPhone／iPad 實機驗證。** Mac 僅有 Command Line Tools；Xcode 安裝等待 Mac 管理員驗證。編譯 iOS App、模擬器與裝置簽署必須在補齊 Xcode 後繼續。

## 已實作流程

- 沿用聲緒帳號登入，登入憑證存於本機 Keychain，不保存密碼。Cookie 僅隨同伺服器請求傳送，不存進共用磁碟 Cookie jar；HTTP 與 WebSocket 拒絕重新導向。
- SwiftUI 錄音、逐字稿、講者命名、錄音清單、筆記與會議紀錄檢視。iPad 使用雙欄錄音配置。輸入姓名、切換 App 頁籤或視圖離開都不負責停止收音。
- 16 kHz、單聲道 PCM16 WAV 原音先保存於 App 私有資料夾，每秒更新可恢復的 WAV 標頭。鎖屏後仍可寫入；檔案不自動備份到 iCloud。網路與模型不控制原音寫入。
- 宣告背景音訊能力，錄音期間維持 playAndRecord 音訊工作階段。通話等系統中斷時顯示暫停，允許時恢復；無法恢復時由使用者核對後結束，沒有把中斷直接當整場完成。
- 重採樣、PCM 分包與檔案 IO 在獨立序列佇列；佇列有上限，失敗明確回報。即時封包缺漏或連線失效時保留原音，停止宣稱連續逐字稿，不另開會重設講者的連線。
- 沿用伺服器 LocalGate／雲端入口、每場模型、文字與暫定講者、已確認講者編號及會後全稿校正。App 只連聲緒伺服器，不持有 LocalGate、Deepgram 或 Gemini 金鑰。
- 近 15 秒重點標記、講者姓名、原音匯出、逐字稿匯出、筆記儲存、會議紀錄與版本檢視、原音下載與回聽。回聽不切換正在錄音的音訊工作階段。
- 結束錄音需確認。原音在裝置保存後才分段補傳，4 MiB 一件；已確認片段不重傳。背景執行時間結束時取消補傳並保留進度，下次回到同一帳號與伺服器可接續。
- App 被系統關閉後，下次開啟會修復已收到的 WAV 長度，顯示中斷原音，供使用者核對與補傳。系統中斷或關閉期間的聲音無法補錄。

原生版目前提供音量參考；背景噪音與疑似回音面板尚未移植。網頁的帳號管理、註冊審核、文件匯入、完整逐字校正與會議紀錄人工編修仍使用原網站；這份開發版尚未全面移植這些工具。

## 後端相容性

需部署本分支的 `server/app.py`：

- 已驗證登入的 `/api/transcription` 回傳 `native_recording: true`。
- 建立會議可帶 `X-ShengXu-Recording`（App 本機 32 碼識別碼）。同一帳號重試相同設定會回傳同一筆錄音；不同設定回傳 409，不覆寫。其他帳號仍使用各自獨立資料夾。
- 舊伺服器未宣告能力時，App 不建立會議或送件，原音保留在裝置。Web 端未帶此欄位的建立流程沿用原有行為。

## 開發與安裝

1. 從 [Mac App Store 安裝 Xcode](https://apps.apple.com/app/xcode/id497799835)，開啟一次，由裝置持有人完成 Apple ID、授權及 iOS 平台元件設定。不要在聊天或程式碼提供 Mac 密碼、Apple 密碼或簽署憑證。
2. 開啟 `ios/ShengXu.xcodeproj`，選擇 `ShengXu` Scheme。App 圖示會由已提交的圖檔資料還原，不依賴其他下載。
3. 模擬器編譯可執行 `./ios/scripts/build.sh`。此腳本不簽署、不上架、不自動接受 Xcode 授權條款。
4. 要安裝自己的 iPhone／iPad，在 Xcode 的 Signing & Capabilities 選擇自己的 Team，連接裝置並完成信任／開發者模式，再按 Run。TestFlight／App Store 發布另需 Apple Developer 設定與簽署，這份專案尚未發布至商店。

Xcode 專案可由 `python3 ios/scripts/generate-project.py` 重建。沒有第三方 App SDK 或遠端 Swift package 依賴。

## 驗證

```sh
./ios/scripts/test-core.sh
python -m pytest -q tests/test_native_recording.py
```

已在此 Mac 通過 8 項 Swift 測試，包含實際 AVAudioConverter 的 44.1 kHz 雙聲道轉 16 kHz 單聲道、尾端排空與檔案／PCM 封包一致性。後端新增 7 項測試通過。完整現有 Python 測試中有 4 項會議紀錄相關失敗，已在未修改的 `7cffea3` 基準重現，非本次原生錄音 API 變更新增；現有 JavaScript 77 項通過。Core 測試腳本會明確載入目前工具鏈的 Swift Testing plugin，以避開本機 Command Line Tools 的自動載入問題。SwiftUI 的完整 App 編譯仍需要 Xcode 提供的 iOS SDK 與巨集。

iOS SDK App 編譯、模擬器執行及實機鎖屏／切換 App／通話／藍牙切換／弱網路／裝置空間不足仍待驗證。不要以核心或桌面重採樣測試取代這些裝置測試，也不要宣稱原生 App 可避開系統所有中斷。

Apple 參考：[背景錄音與系統中斷](https://developer.apple.com/documentation/avfaudio/avaudiosession/category-swift.struct/record)、[AVAudioConverter 重採樣](https://developer.apple.com/documentation/technotes/tn3136-avaudioconverter-performing-sample-rate-conversions)、[Keychain 背景可用性](https://developer.apple.com/documentation/security/ksecattraccessibleafterfirstunlockthisdeviceonly)。
