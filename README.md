# 聲緒｜本機語音會議紀錄

第一版是 iPhone Safari 網頁錄音、Mac mini 本機接收；另有可選的本機 Ollama 逐字稿整理接口。**尚未接入自動語音轉錄、說話者分離、回聽定位或原生 App。**

## 啟動 Mac 伺服器

需要 Python 3.10 以上。將本專案複製到 Mac，於終端機進入專案目錄：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SHENGXU_TOKEN='請換成至少16個字元的隨機密碼'
python -m uvicorn server.app:app --host 127.0.0.1 --port 8765
```

Mac 本機開啟 http://127.0.0.1:8765 可測試。資料預設存在專案的 `data/`；可用環境變數 `SHENGXU_DATA` 指向其他目錄。密碼每次啟動必須一致，並妥善保管。不要公開到網際網路。

## iPhone 連線

Safari 使用麥克風需要**受 iPhone 信任的 HTTPS**。先讓 iPhone 和 Mac 位於可互通的同一網路，在 Mac 前方設置具受信任憑證的 HTTPS 反向代理，將請求轉到 `127.0.0.1:8765`，再用 iPhone Safari 開啟該 HTTPS 網址。自簽憑證沒有在 iPhone 完成信任前無法直接使用。也可使用下方 mkcert 範例建立區域網路 HTTPS。不要使用未加密的區域網路 HTTP 傳輸會議資料或密碼。

使用 mkcert 的一種做法（需要 Homebrew 與管理員權限）：

```bash
brew install mkcert
export SHENGXU_TOKEN='請換成至少16個字元的隨機密碼'
bash start-mac.sh 192.168.1.100
```

將 `192.168.1.100` 換成 Mac 的實際區域網路 IP。腳本會建立並使用本機憑證，且監聽網路上的 8765 埠。將 `$(mkcert -CAROOT)/rootCA.pem` 傳到自己的 iPhone 安裝，再至 iPhone「設定 → 一般 → 關於本機 → 憑證信任設定」啟用完整信任。只分享 `rootCA.pem`，**絕不分享 rootCA-key.pem 或伺服器私鑰**；只有信任自己的 CA 後才可使用。IP 改變時重新執行腳本並使用新網址。確認防火牆與 Wi-Fi 允許連線；測試完成按 Ctrl+C 關閉服務。

輸入密碼後點連線，允許麥克風權限，再開始錄音。Safari 的支援格式由系統選擇，並非固定 AAC。錄音期間保持頁面開啟，鎖屏或切換 App 的行為需要在實際 iPhone 上測試。錄音片段保存到瀏覽器 IndexedDB，上傳後伺服器確認收到才移除；清除網站資料可能清除尚未上傳的片段。錄音中的最後一段在每次瀏覽器交出資料前尚未持久化，中途關閉分頁或瀏覽器終止可能遺失；必須按「結束錄音」等待完成。背景錄音、五分鐘精確排程、斷電復原都不保證。

每約 5 分鐘輸出的資料是同一 MediaRecorder 串流的**連續片段**，不保證可單獨播放；伺服器按原順序串接成原格式完整錄音，不轉檔、不重新壓縮。Safari 結束時請等待顯示「錄音上傳與合併完成」。如有網路問題，恢復後點「重試待上傳片段」。長時間背景暫停、強制關閉、伺服器重啟、磁碟滿、iOS 清除網站儲存都須進一步測試。

## 網頁自動登入

在私人裝置開啟 HTTPS 網站，勾選「永久登入此裝置」並輸入密碼。已登入的使用者可以展開「改為永久登入」，再輸入一次密碼確認。未勾選時預設只使用目前分頁的暫時識別碼，最長 24 小時。舊版的 30 天登入維持原期限。Google Drive 沿用伺服器上的授權。

永久登入在伺服器端沒有固定到期日。瀏覽器收到限本站使用的 Secure、HttpOnly、SameSite=Strict Cookie，每次恢復登入時會刷新保存期限，單次最長 400 天。瀏覽器可能提前清除 Cookie，無痕模式、清除網站資料或更換瀏覽器也可能需要重新登入。聲緒不會將密碼寫入 localStorage 或 sessionStorage。

按「登出並忘記此裝置」會撤銷該次登入，其他裝置與 Google Drive 不受影響。裝置遺失時可更換 SHENGXU_TOKEN 並以新密碼重新部署，勿重用舊密碼。伺服器在持久化資料夾的 .sessions.sqlite3 保存登入識別碼的 HMAC 雜湊與到期時間，0 表示永久登入。請保留原資料卷並限制存取權。非瀏覽器用戶端仍可使用原本的 Bearer 授權。

## 預留本機模型

安裝並啟動 Ollama 與所需模型（例如 `qwen3.5:9b`）。在網頁選擇已完成的會議、貼入逐字稿後按整理。後端僅呼叫 `http://127.0.0.1:11434/api/generate`；逐字稿與產出的摘要存於該會議目錄。第一版不包含轉錄／發言者模型，需後續增加 adapter。摘要須人工核對。

## 現況與限制

這是單人試用雛型，使用單一密碼，沒有多帳號、資料刪除 UI、完整稽核、錄音中斷復原或可保證連續背景錄音。勿用於病人資料或敏感會議，直到完成裝置、連線、資料保存及院內規範的評估與實機測試。Mac/iPhone 實機與 Safari 行為尚未驗證。


## Google Drive 備份

新增 OAuth 授權與整段錄音上傳介面；需要 Google Cloud 專案啟用 Drive API，建立網頁應用程式 OAuth client。Coolify runtime 環境變數：

- `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET`：Google Cloud 建立的 OAuth 用戶端憑證，不可提交到 Git。
- `GOOGLE_DRIVE_REDIRECT_URI`：聲緒正式 HTTPS 網址加 `/api/drive/callback`，應與 Google Cloud 白名單完全一致。
- `SHENGXU_DRIVE_ACCOUNT`：使用者指定的 Google 帳號；授權完成後會核對 Google 回傳的已驗證電郵。

需使用 `openid`、`userinfo.email` 和 `drive.file` 授權；只以此權限操作程式建立／選用的 Drive 檔案。使用者先輸入聲緒存取密碼，再按「連接 Google Drive」並以指定帳號完成 Google 授權。OAuth refresh token 將存於伺服器持久化 `/data/drive-token.json`，容器使用者限制檔案權限；請妥善管理伺服器和備份。授權流程在單一容器進行；目前不適用多副本。

會議結束並合併音檔後，聲緒會把完整錄音備份到 Google Drive，並保留伺服器原檔。聲緒會依專屬標記找到原資料夾，即使你在 Drive 改名也會繼續使用它。找不到原資料夾時，才會建立 `聲緒ShengXu`。

在錄音清單按「重新整理」可查看備份狀態。若當時尚未連接、上傳失敗或因伺服器重啟而中斷，可在連接後按「上傳／重試 Drive」。正式站已用合成靜音檔驗證授權與備份。使用敏感內容前，仍須確認檔案權限、保存政策與院內規範。若 OAuth 同意畫面處於測試模式，Google 可能限制測試帳號且離線授權可能在 7 天後過期。
