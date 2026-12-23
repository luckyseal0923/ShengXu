# 聲緒 2.0 Beta

僅以 beta 目錄作為 Docker 建置根目錄，對外由 HTTPS 代理到容器 8765。只執行一個程序，支援 WebSocket。勿掛載 1.0 的資料、環境變數或憑證。獨立試用站只處理模擬資料。

- BETA_ORIGIN 預設 https://beta.shengxu.wfhai.org，若更換網域同步更改 mac/worker.py 中的連線位置。
- BETA_DIGESTS 為逗號分隔的 SHA-256 十六進位摘要。第一項為工作站金鑰，後續每項是獨立試用碼。各值請用 secrets.token_urlsafe(32) 獨立產生，原值不可放進程式庫。未指定時拒絕所有串流。試用碼只供個別受邀者使用。
- BETA_STREAMS 預設 1，試用分支最高 5。每個試用碼同時限一場即時字幕，五人試用需五組獨立碼。WebSocket 每場由伺服器分配隨機 ID，只將回應傳給原連線，無跨分頁查詢。額滿時先提示，使用者可自行選擇只錄原音。收到定稿完成訊號後釋出即時名額，摘要不佔用字幕名額。每個程序最多保留 12 條連線，包含已結束等待摘要的分頁。
- 試用站不保存錄音、逐字稿、摘要或登入狀態。資料經站台記憶體轉送。原音暫存於分頁，離開前下載。長時間、背景、斷網與裝置睡眠仍需另外驗證。工作站失聯時不切換雲端。
- Mac 使用專屬 Python 3.12 環境、mac/requirements.txt、worker.py 同目錄的 worker.key，以及 model 目錄內的 sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20 模型。用官方 sherpa-onnx asr-models 發行檔，保留其授權說明。
- 摘要使用獨立的 Ollama 目錄 summary/models，需事先備妥 qwen3:4b。只使用本機 21436 連接埠，任務結束就關閉服務。僅接受定稿後的使用者請求，最多 8,000 字、每場最多三次（包含失敗）。超過 4,000 字時優先沿換行或句末符號分段。每一段分別進入單一佇列，前一段完成才送下一段，呈現依序排列的分段摘要。若一段失敗會清除本次部分結果，可以重試。中斷連線不保留任務結果。前端與轉送服務應一起更新。
- Python 測試需 fastapi、httpx，從 beta 執行 python -m unittest -v test_relay。前端 PCM 收音模組沿用聲緒 1.0 的取樣方式，加入結束時送出尾段。
- 回退時只停止 Beta 應用及其獨立 Mac 服務。1.0 無需切換。
