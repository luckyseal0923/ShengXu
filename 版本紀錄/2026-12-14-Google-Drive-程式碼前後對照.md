# Google Drive 串接程式修改前後對照

本文件列出本次修改的完整檔案內容；新增檔案沒有修改前內容。

## server/app.py

### 修改前

```python
import hashlib, json, os, re, shutil, subprocess, threading, uuid
from pathlib import Path
from urllib.request import Request, urlopen
from fastapi import FastAPI, Header, HTTPException, Request as Incoming
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("SHENGXU_DATA", str(ROOT / "data"))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
TOKEN = os.environ.get("SHENGXU_TOKEN", "")
if len(TOKEN) < 16:
    raise RuntimeError("請設定至少 16 字元的 SHENGXU_TOKEN")
app = FastAPI(title="聲緒")
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")
lock = threading.Lock()

def auth(value):
    import hmac
    if not hmac.compare_digest(value or "", "Bearer " + TOKEN):
        raise HTTPException(401, "驗證失敗")

def folder(meeting):
    if not re.fullmatch(r"[0-9a-f]{32}", meeting): raise HTTPException(400, "無效編號")
    d = DATA / meeting
    if not d.is_dir(): raise HTTPException(404, "找不到錄音")
    return d

def read(d): return json.loads((d / "meeting.json").read_text(encoding="utf-8"))
def write(d, v):
    tmp = d / "meeting.tmp"
    tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "meeting.json")

@app.get("/")
def home(): return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control":"no-store"})

@app.post("/api/meetings")
def create(authorization: str = Header(default="")):
    auth(authorization)
    d = DATA / uuid.uuid4().hex
    d.mkdir(); (d / "parts").mkdir()
    m = {"id": d.name, "state": "recording", "parts": {}, "expected": None, "mime": "", "error": ""}
    write(d, m); return m

@app.get("/api/meetings")
def listing(authorization: str = Header(default="")):
    auth(authorization)
    return [read(d) for d in sorted(DATA.iterdir(), reverse=True) if d.is_dir() and (d / "meeting.json").exists()]

@app.get("/api/meetings/{meeting}")
def status(meeting: str, authorization: str = Header(default="")):
    auth(authorization); return read(folder(meeting))

@app.put("/api/meetings/{meeting}/parts/{index}")
async def part(meeting: str, index: int, request: Incoming, authorization: str = Header(default="")):
    auth(authorization)
    if index < 0 or index > 10000: raise HTTPException(400, "無效片段")
    d = folder(meeting); raw = await request.body()
    if not raw or len(raw) > 100 * 1024 * 1024: raise HTTPException(400, "音檔過大或空白")
    digest = hashlib.sha256(raw).hexdigest()
    with lock:
        m = read(d); key = str(index)
        if key in m["parts"]:
            if m["parts"][key]["sha256"] != digest: raise HTTPException(409, "相同片段編號的內容不一致")
            return {"ok": True, "sha256": digest}
        if m["state"] != "recording": raise HTTPException(409, "錄音已結束")
        temp = d / "parts" / (key + ".tmp"); temp.write_bytes(raw)
        os.replace(temp, d / "parts" / (key + ".bin"))
        m["parts"][key] = {"sha256": digest, "size": len(raw)}; write(d, m)
    return {"ok": True, "sha256": digest}

class Finish(BaseModel):
    expected: int
    mime: str = ""

@app.post("/api/meetings/{meeting}/finish")
def finish(meeting: str, body: Finish, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting)
    if body.expected < 1 or body.expected > 10001: raise HTTPException(400, "片段數量無效")
    with lock:
        m = read(d)
        missing = [i for i in range(body.expected) if str(i) not in m["parts"]]
        if missing: raise HTTPException(409, {"missing": missing})
        if len(m["parts"]) != body.expected: raise HTTPException(409, "片段數量不一致")
        if m["state"] == "complete": return m
        # MediaRecorder timeslice fragments form one stream; join bytes before remuxing.
        combined = d / "recording.original"
        with combined.open("wb") as out:
            for i in range(body.expected):
                with (d / "parts" / f"{i}.bin").open("rb") as src: shutil.copyfileobj(src, out)
        m.update(expected=body.expected, mime=body.mime, state="complete", error="")
        write(d, m)
    return m

@app.get("/api/meetings/{meeting}/audio")
def audio(meeting: str, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting); m = read(d)
    if m["state"] != "complete": raise HTTPException(409, "尚未完成")
    return FileResponse(d / "recording.original", media_type=m["mime"] or "application/octet-stream", filename="recording")

class Summary(BaseModel):
    transcript: str
    model: str = ""

@app.post("/api/meetings/{meeting}/summary")
def summarize(meeting: str, body: Summary, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting)
    if not body.transcript.strip() or len(body.transcript) > 200000: raise HTTPException(400, "逐字稿空白或過長")
    # This endpoint is deliberately restricted to a local Ollama service.
    model = body.model.strip() or os.environ.get("SHENGXU_OLLAMA_MODEL", "qwen3.5:9b")
    prompt = "請根據以下逐字稿以臺灣繁體中文整理：重點、明確決議、待辦（負責人與期限）、待確認事項。不確定請標示待確認，不得編造。\n\n" + body.transcript
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    try:
        req = Request("http://127.0.0.1:11434/api/generate", data=payload, headers={"Content-Type":"application/json"})
        with urlopen(req, timeout=300) as res: result = json.load(res).get("response", "")
    except Exception as exc: raise HTTPException(502, "無法連接本機 Ollama，請確認服務與模型已啟動：" + str(exc))
    (d / "transcript.txt").write_text(body.transcript, encoding="utf-8")
    (d / "summary.txt").write_text(result, encoding="utf-8")
    return {"summary": result}
```

### 修改後

```python
import hashlib, json, os, re, shutil, subprocess, threading, uuid
from pathlib import Path
from urllib.request import Request, urlopen
from fastapi import FastAPI, Header, HTTPException, Request as Incoming
from fastapi.responses import FileResponse, HTMLResponse
from server import drive
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("SHENGXU_DATA", str(ROOT / "data"))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
TOKEN = os.environ.get("SHENGXU_TOKEN", "")
if len(TOKEN) < 16:
    raise RuntimeError("請設定至少 16 字元的 SHENGXU_TOKEN")
app = FastAPI(title="聲緒")
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")
lock = threading.Lock()
uploading = set()

def auth(value):
    import hmac
    if not hmac.compare_digest(value or "", "Bearer " + TOKEN):
        raise HTTPException(401, "驗證失敗")

def folder(meeting):
    if not re.fullmatch(r"[0-9a-f]{32}", meeting): raise HTTPException(400, "無效編號")
    d = DATA / meeting
    if not d.is_dir(): raise HTTPException(404, "找不到錄音")
    return d

def read(d): return json.loads((d / "meeting.json").read_text(encoding="utf-8"))
def write(d, v):
    tmp = d / "meeting.tmp"
    tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "meeting.json")

@app.get("/")
def home(): return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control":"no-store"})

@app.post("/api/meetings")
def create(authorization: str = Header(default="")):
    auth(authorization)
    d = DATA / uuid.uuid4().hex
    d.mkdir(); (d / "parts").mkdir()
    m = {"id": d.name, "state": "recording", "parts": {}, "expected": None, "mime": "", "error": ""}
    write(d, m); return m

@app.get("/api/meetings")
def listing(authorization: str = Header(default="")):
    auth(authorization)
    return [read(d) for d in sorted(DATA.iterdir(), reverse=True) if d.is_dir() and (d / "meeting.json").exists()]

@app.get("/api/meetings/{meeting}")
def status(meeting: str, authorization: str = Header(default="")):
    auth(authorization); return read(folder(meeting))

@app.put("/api/meetings/{meeting}/parts/{index}")
async def part(meeting: str, index: int, request: Incoming, authorization: str = Header(default="")):
    auth(authorization)
    if index < 0 or index > 10000: raise HTTPException(400, "無效片段")
    d = folder(meeting); raw = await request.body()
    if not raw or len(raw) > 100 * 1024 * 1024: raise HTTPException(400, "音檔過大或空白")
    digest = hashlib.sha256(raw).hexdigest()
    with lock:
        m = read(d); key = str(index)
        if key in m["parts"]:
            if m["parts"][key]["sha256"] != digest: raise HTTPException(409, "相同片段編號的內容不一致")
            return {"ok": True, "sha256": digest}
        if m["state"] != "recording": raise HTTPException(409, "錄音已結束")
        temp = d / "parts" / (key + ".tmp"); temp.write_bytes(raw)
        os.replace(temp, d / "parts" / (key + ".bin"))
        m["parts"][key] = {"sha256": digest, "size": len(raw)}; write(d, m)
    return {"ok": True, "sha256": digest}

class Finish(BaseModel):
    expected: int
    mime: str = ""

@app.post("/api/meetings/{meeting}/finish")
def finish(meeting: str, body: Finish, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting)
    if body.expected < 1 or body.expected > 10001: raise HTTPException(400, "片段數量無效")
    with lock:
        m = read(d)
        missing = [i for i in range(body.expected) if str(i) not in m["parts"]]
        if missing: raise HTTPException(409, {"missing": missing})
        if len(m["parts"]) != body.expected: raise HTTPException(409, "片段數量不一致")
        if m["state"] == "complete": return m
        # MediaRecorder timeslice fragments form one stream; join bytes before remuxing.
        combined = d / "recording.original"
        with combined.open("wb") as out:
            for i in range(body.expected):
                with (d / "parts" / f"{i}.bin").open("rb") as src: shutil.copyfileobj(src, out)
        m.update(expected=body.expected, mime=body.mime, state="complete", error="")
        write(d, m)
    queue_drive_upload(meeting)
    return m

@app.get("/api/meetings/{meeting}/audio")
def audio(meeting: str, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting); m = read(d)
    if m["state"] != "complete": raise HTTPException(409, "尚未完成")
    return FileResponse(d / "recording.original", media_type=m["mime"] or "application/octet-stream", filename="recording")

class Summary(BaseModel):
    transcript: str
    model: str = ""

@app.post("/api/meetings/{meeting}/summary")
def summarize(meeting: str, body: Summary, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting)
    if not body.transcript.strip() or len(body.transcript) > 200000: raise HTTPException(400, "逐字稿空白或過長")
    # This endpoint is deliberately restricted to a local Ollama service.
    model = body.model.strip() or os.environ.get("SHENGXU_OLLAMA_MODEL", "qwen3.5:9b")
    prompt = "請根據以下逐字稿以臺灣繁體中文整理：重點、明確決議、待辦（負責人與期限）、待確認事項。不確定請標示待確認，不得編造。\n\n" + body.transcript
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    try:
        req = Request("http://127.0.0.1:11434/api/generate", data=payload, headers={"Content-Type":"application/json"})
        with urlopen(req, timeout=300) as res: result = json.load(res).get("response", "")
    except Exception as exc: raise HTTPException(502, "無法連接本機 Ollama，請確認服務與模型已啟動：" + str(exc))
    (d / "transcript.txt").write_text(body.transcript, encoding="utf-8")
    (d / "summary.txt").write_text(result, encoding="utf-8")
    return {"summary": result}


def queue_drive_upload(meeting):
    d = folder(meeting)
    with lock:
        m = read(d)
        if m["state"] != "complete" or m.get("drive", {}).get("status") == "uploaded" or meeting in uploading:
            return
        if not drive.status()["connected"]:
            m["drive"] = {"status": "not_connected"}
            write(d, m)
            return
        uploading.add(meeting)
        m["drive"] = {"status": "uploading"}
        write(d, m)
    def run():
        try:
            info = drive.upload(meeting, d / "recording.original", read(d).get("mime", ""))
            result = {"status": "uploaded", "file_id": info["id"], "url": info.get("webViewLink")}
        except Exception:
            # Avoid logging credentials or remote request details.
            result = {"status": "failed", "message": "上傳失敗，請確認 Google 授權與網路後重試"}
        with lock:
            m = read(d)
            m["drive"] = result
            write(d, m)
            uploading.discard(meeting)
    threading.Thread(target=run, daemon=True).start()


@app.get("/api/drive/status")
def drive_status(authorization: str = Header(default="")):
    auth(authorization)
    return drive.status()


@app.post("/api/drive/connect")
def drive_connect(authorization: str = Header(default="")):
    auth(authorization)
    try:
        return {"url": drive.auth_url()}
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))


@app.get("/api/drive/callback", response_class=HTMLResponse)
def drive_callback(state: str = "", code: str = "", error: str = ""):
    if error or not state or not code:
        return HTMLResponse("Google 授權未完成。請關閉此頁，返回聲緒重試。", status_code=400)
    try:
        drive.finish_auth(state, code)
    except Exception:
        return HTMLResponse("Google 授權失敗或帳號不符。請返回聲緒，使用指定帳號重新授權。", status_code=400)
    return HTMLResponse("Google Drive 已連接。請關閉此頁，返回聲緒重新整理狀態。")


@app.post("/api/meetings/{meeting}/drive-upload")
def drive_retry(meeting: str, authorization: str = Header(default="")):
    auth(authorization)
    if not drive.status()["connected"]:
        raise HTTPException(409, "請先連接 Google Drive")
    d = folder(meeting)
    if read(d)["state"] != "complete":
        raise HTTPException(409, "請先完成音檔合併")
    queue_drive_upload(meeting)
    return read(d)
```

## server/drive.py

### 修改前

```python
（新增檔案）
```

### 修改後

```python
"""Google Drive storage adapter. OAuth credentials stay on the server, never in Git."""
import json
import os
import secrets
import threading
import time
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email", "https://www.googleapis.com/auth/drive.file"]
EXPECTED_EMAIL = os.environ.get("SHENGXU_DRIVE_ACCOUNT", "").strip().lower()
DATA = Path(os.environ.get("SHENGXU_DATA", str(Path(__file__).resolve().parent.parent / "data"))).resolve()
TOKEN_PATH = DATA / "drive-token.json"
LOCK = threading.RLock()
STATES = {}


def config():
    client_id = os.environ.get("GOOGLE_CLIENT_ID", "")
    secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    redirect = os.environ.get("GOOGLE_DRIVE_REDIRECT_URI", "")
    if not client_id or not secret or not EXPECTED_EMAIL or not redirect.startswith("https://"):
        raise RuntimeError("尚未設定 Google OAuth 用戶端及 HTTPS 回呼網址")
    return {"web": {"client_id": client_id, "client_secret": secret,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": [redirect]}}, redirect


def auth_url():
    client, redirect = config()
    flow = Flow.from_client_config(client, scopes=SCOPES, redirect_uri=redirect)
    state = secrets.token_urlsafe(32)
    with LOCK:
        now = time.time()
        for key, created in list(STATES.items()):
            if now - created > 600:
                del STATES[key]
        STATES[state] = now
    url, _ = flow.authorization_url(state=state, access_type="offline", prompt="consent", login_hint=EXPECTED_EMAIL)
    return url


def finish_auth(state, code):
    with LOCK:
        created = STATES.pop(state, None)
    if created is None or time.time() - created > 600:
        raise ValueError("授權已逾時或驗證失敗，請重新連接")
    client, redirect = config()
    flow = Flow.from_client_config(client, scopes=SCOPES, state=state, redirect_uri=redirect)
    flow.fetch_token(code=code)
    creds = flow.credentials
    info = build("oauth2", "v2", credentials=creds, cache_discovery=False).userinfo().get().execute()
    email = (info.get("email") or "").lower()
    if email != EXPECTED_EMAIL or not info.get("verified_email"):
        raise ValueError("Google 授權帳號與指定帳號不一致；請改用指定帳號")
    if not creds.refresh_token:
        raise ValueError("Google 未提供離線授權，請重新連接並同意授權")
    DATA.mkdir(parents=True, exist_ok=True)
    value = json.loads(creds.to_json())
    value["account_email"] = email
    tmp = TOKEN_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, TOKEN_PATH)
    return email


def credentials():
    with LOCK:
        if not TOKEN_PATH.exists():
            raise RuntimeError("尚未連接 Google Drive")
        value = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
        if value.get("account_email", "").lower() != EXPECTED_EMAIL:
            raise RuntimeError("連接的 Google 帳號不符合設定")
        creds = Credentials.from_authorized_user_info(value, SCOPES)
        if not creds.valid:
            creds.refresh(Request())
            value.update(json.loads(creds.to_json()))
            temp = TOKEN_PATH.with_suffix(".tmp")
            temp.write_text(json.dumps(value), encoding="utf-8")
            os.chmod(temp, 0o600)
            os.replace(temp, TOKEN_PATH)
        return creds


def status():
    if not TOKEN_PATH.exists():
        return {"connected": False, "account": None, "configured": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET") and os.environ.get("GOOGLE_DRIVE_REDIRECT_URI") and EXPECTED_EMAIL)}
    value = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    return {"connected": True, "account": value.get("account_email"), "configured": True}


def _find(service, query):
    return service.files().list(q=query, spaces="drive", fields="files(id,name,webViewLink)", page_size=10).execute().get("files", [])


def upload(meeting_id, path, mime):
    """Retryable upload; appProperties make retries safe if a response is lost."""
    with LOCK:
        service = build("drive", "v3", credentials=credentials(), cache_discovery=False)
        folder = _find(service, "trashed = false and mimeType = 'application/vnd.google-apps.folder' and appProperties has { key='shengxu' and value='recordings' }")
        if not folder:
            folder = [service.files().create(body={"name": "聲緒錄音", "mimeType": "application/vnd.google-apps.folder", "appProperties": {"shengxu": "recordings"}}, fields="id,name,webViewLink").execute()]
        folder_id = folder[0]["id"]
        found = _find(service, "trashed = false and appProperties has { key='shengxuMeeting' and value='%s' }" % meeting_id)
        if found:
            return found[0]
        suffix = ".m4a" if "mp4" in mime else ".webm" if "webm" in mime else ".audio"
        media = MediaFileUpload(str(path), mimetype=mime or "application/octet-stream", resumable=True, chunksize=5 * 1024 * 1024)
        req = service.files().create(body={"name": "聲緒-" + meeting_id + suffix, "parents": [folder_id], "appProperties": {"shengxuMeeting": meeting_id}}, media_body=media, fields="id,name,webViewLink")
        response = None
        while response is None:
            _, response = req.next_chunk(num_retries=3)
        return response
```

## web/index.html

### 修改前

```html
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#163d3a"><title>聲緒｜語音會議紀錄</title><link rel="stylesheet" href="/static/style.css"></head><body><main><header><span class="mark">聲</span><div><h1>聲緒</h1><p>把討論留下，讓想法有脈絡。</p></div></header><section class="card"><h2>連線設定</h2><label>存取密碼<input id="token" type="password" autocomplete="off" placeholder="輸入 Mac 設定的密碼"></label><button id="connect" class="secondary">連線並讀取紀錄</button><p class="hint">密碼只保存在目前分頁；請使用 HTTPS 或本機連線。</p></section><section class="card"><div class="top"><h2>會議錄音</h2><span id="badge" class="badge">尚未開始</span></div><div id="timer">00:00</div><p id="state">準備好後，開始記錄你的討論。</p><div class="row"><button id="start">● 開始錄音</button><button id="stop" class="stop" disabled>■ 結束錄音</button></div><button id="retry" class="secondary">重試待上傳片段</button><p class="hint">每約 5 分鐘保存一次。Safari 鎖屏或切換 App 可能中斷錄音，正式使用前請先測試。</p></section><section class="card"><div class="top"><h2>錄音清單</h2><button id="refresh" class="small">重新整理</button></div><div id="meetings" class="hint">連線後顯示紀錄</div></section><section class="card"><h2>本機 AI 整理</h2><p class="hint">預留 Ollama 本機介面。第一版請先貼上逐字稿；自動轉錄和發言者辨識尚未接入。</p><label>會議編號<input id="meetingId" placeholder="選取下方錄音或貼上編號"></label><label>Ollama 模型<input id="model" value="qwen3.5:9b"></label><label>逐字稿<textarea id="transcript" rows="7" placeholder="在此貼上逐字稿"></textarea></label><button id="summarize">整理會議內容</button><label>整理結果<textarea id="summary" rows="8" placeholder="整理結果會顯示在這裡"></textarea></label></section><footer>聲緒 · 本機優先的會議紀錄</footer></main><script src="/static/app.js"></script></body></html>
```

### 修改後

```html
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#163d3a"><title>聲緒｜語音會議紀錄</title><link rel="stylesheet" href="/static/style.css"></head><body><main><header><span class="mark">聲</span><div><h1>聲緒</h1><p>把討論留下，讓想法有脈絡。</p></div></header><section class="card"><h2>連線設定</h2><label>存取密碼<input id="token" type="password" autocomplete="off" placeholder="輸入 Mac 設定的密碼"></label><button id="connect" class="secondary">連線並讀取紀錄</button><p class="hint">密碼只保存在目前分頁；請使用 HTTPS 或本機連線。</p></section><section class="card"><h2>Google Drive 備份</h2><p id="driveStatus" class="hint">連線後可將完整錄音上傳至 Google Drive。</p><button id="driveConnect" class="secondary">連接 Google Drive</button><button id="driveRefresh" class="small">更新連線狀態</button><p class="hint">會議結束且音檔合併完成後上傳；原始檔仍保留在伺服器。</p></section><section class="card"><div class="top"><h2>會議錄音</h2><span id="badge" class="badge">尚未開始</span></div><div id="timer">00:00</div><p id="state">準備好後，開始記錄你的討論。</p><div class="row"><button id="start">● 開始錄音</button><button id="stop" class="stop" disabled>■ 結束錄音</button></div><button id="retry" class="secondary">重試待上傳片段</button><p class="hint">每約 5 分鐘保存一次。Safari 鎖屏或切換 App 可能中斷錄音，正式使用前請先測試。</p></section><section class="card"><div class="top"><h2>錄音清單</h2><button id="refresh" class="small">重新整理</button></div><div id="meetings" class="hint">連線後顯示紀錄</div></section><section class="card"><h2>本機 AI 整理</h2><p class="hint">預留 Ollama 本機介面。第一版請先貼上逐字稿；自動轉錄和發言者辨識尚未接入。</p><label>會議編號<input id="meetingId" placeholder="選取下方錄音或貼上編號"></label><label>Ollama 模型<input id="model" value="qwen3.5:9b"></label><label>逐字稿<textarea id="transcript" rows="7" placeholder="在此貼上逐字稿"></textarea></label><button id="summarize">整理會議內容</button><label>整理結果<textarea id="summary" rows="8" placeholder="整理結果會顯示在這裡"></textarea></label></section><footer>聲緒 · 本機優先的會議紀錄</footer></main><script src="/static/app.js"></script></body></html>
```

## web/app.js

### 修改前

```javascript
"use strict";
const $ = id => document.getElementById(id);
let token = sessionStorage.getItem("sx-token") || "", recorder = null, active = null, sequence = 0, writes = Promise.resolve(), draining = false, drainTask = null, started = 0, timer = null;
$("token").value = token;
const dbPromise = new Promise((resolve,reject) => { const r=indexedDB.open("shengxu",1); r.onupgradeneeded=()=>{r.result.createObjectStore("parts",{keyPath:"key"});r.result.createObjectStore("sessions",{keyPath:"id"})};r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error) });
async function dbop(store, mode, operation) { const db=await dbPromise; return new Promise((resolve,reject)=>{const tx=db.transaction(store,mode);let result;try{const r=operation(tx.objectStore(store));r.onsuccess=()=>result=r.result;r.onerror=()=>reject(r.error)}catch(e){reject(e)}tx.oncomplete=()=>resolve(result);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error)}) }
const put=(s,v)=>dbop(s,"readwrite",o=>o.put(v)); const all=s=>dbop(s,"readonly",o=>o.getAll()); const del=(s,k)=>dbop(s,"readwrite",o=>o.delete(k));
async function api(path,options={}) {const h=new Headers(options.headers||{});h.set("Authorization","Bearer "+token);const r=await fetch(path,{...options,headers:h}); if(!r.ok){let x;try{x=JSON.stringify(await r.json())}catch{x=await r.text()}throw Error(r.status+" "+x)}return r}
function message(t){$("state").textContent=t}
function clock(){const n=Math.floor((Date.now()-started)/1000);$("timer").textContent=String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0")}
async function drain(){if(!token)return;if(draining){await drainTask;return drain()}draining=true;let done;drainTask=new Promise(r=>done=r);try{for(const p of (await all("parts")).sort((a,b)=>a.index-b.index)){try{await api(`/api/meetings/${p.id}/parts/${p.index}`,{method:"PUT",body:p.blob});await del("parts",p.key)}catch(e){message("片段已保存在手機，等待重試："+e.message);return}}for(const s of await all("sessions")){if(s.finished){const remain=(await all("parts")).filter(p=>p.id===s.id);if(remain.length)continue;try{await api(`/api/meetings/${s.id}/finish`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({expected:s.expected,mime:s.mime})});await del("sessions",s.id);message("錄音上傳與合併完成。") }catch(e){message("等待完成合併："+e.message)}}}}finally{draining=false;done()}}
$("connect").onclick=async()=>{token=$("token").value;sessionStorage.setItem("sx-token",token);try{await drain();await refresh();message("連線成功。") }catch(e){message("連線失敗："+e.message)}};
$("start").onclick=async()=>{let stream;try{if(!window.isSecureContext)throw Error("麥克風需要 HTTPS 安全連線");if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)throw Error("瀏覽器不支援錄音");stream=await navigator.mediaDevices.getUserMedia({audio:true}); const m=await (await api("/api/meetings",{method:"POST"})).json();active=m.id;sequence=0;recorder=new MediaRecorder(stream);await put("sessions",{id:active,finished:false,mime:recorder.mimeType});recorder.ondataavailable=e=>{if(!e.data.size)return;const index=sequence++, id=active;writes=writes.then(()=>put("parts",{key:id+":"+index,id,index,blob:e.data})).then(()=>{void drain()}).catch(err=>{message("儲存失敗，請勿關閉頁面："+err.message);throw err})};recorder.onerror=e=>message("錄音發生錯誤，請檢查麥克風："+(e.error?.message||"未知原因"));recorder.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());clearInterval(timer);try{await writes;if(sequence===0)throw Error("沒有收到音訊片段");await put("sessions",{id:active,finished:true,expected:sequence,mime:recorder.mimeType});await drain();await refresh()}catch(e){message("錄音尚未完成，請保留本頁並檢查："+e.message)}$("start").disabled=false;$("stop").disabled=true;$("badge").textContent="已停止"};recorder.start(300000);started=Date.now();clock();timer=setInterval(clock,1000);$("badge").textContent="錄音中";$("start").disabled=true;$("stop").disabled=false;message("錄音中，請保持頁面開啟。每約 5 分鐘保存片段。") }catch(e){stream?.getTracks().forEach(t=>t.stop());message("無法開始："+e.message)}};
$("stop").onclick=()=>{if(recorder&&recorder.state!=="inactive"){ $("stop").disabled=true;recorder.stop();message("正在儲存最後片段…") }};
$("retry").onclick=async()=>{await drain();await refresh()};window.addEventListener("online",()=>drain());
async function refresh(){const list=await (await api("/api/meetings")).json();const box=$("meetings");box.replaceChildren();if(!list.length){box.textContent="目前沒有錄音";return}for(const m of list){const row=document.createElement("div");row.className="item";const t=document.createElement("div");t.textContent=`${m.id} · ${m.state==="complete"?"已完成":"錄音中或待補傳"} · ${Object.keys(m.parts).length} 段`;row.append(t);const choose=document.createElement("button");choose.className="small";choose.textContent="選擇此會議";choose.onclick=()=>{$("meetingId").value=m.id};row.append(choose);if(m.state==="complete"){const download=document.createElement("button");download.className="small";download.textContent="下載完整錄音";download.onclick=async()=>{try{const b=await (await api(`/api/meetings/${m.id}/audio`)).blob();const url=URL.createObjectURL(b);const a=document.createElement("a");a.href=url;a.download="shengxu-"+m.id+(m.mime.includes("mp4")?".m4a":m.mime.includes("webm")?".webm":".audio");a.click();setTimeout(()=>URL.revokeObjectURL(url),60000)}catch(e){message(e.message)}};row.append(download)}box.append(row)}}
$("refresh").onclick=()=>refresh().catch(e=>message(e.message));
$("summarize").onclick=async()=>{try{$("summarize").disabled=true;message("本機 AI 正在整理，請稍候…");const r=await api(`/api/meetings/${encodeURIComponent($("meetingId").value)}/summary`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:$("model").value,transcript:$("transcript").value})});$("summary").value=(await r.json()).summary;message("整理完成，請人工核對。") }catch(e){message("整理失敗："+e.message)}finally{$("summarize").disabled=false}};
```

### 修改後

```javascript
"use strict";
const $ = id => document.getElementById(id);
let token = sessionStorage.getItem("sx-token") || "", recorder = null, active = null, sequence = 0, writes = Promise.resolve(), draining = false, drainTask = null, started = 0, timer = null;
$("token").value = token;
const dbPromise = new Promise((resolve,reject) => { const r=indexedDB.open("shengxu",1); r.onupgradeneeded=()=>{r.result.createObjectStore("parts",{keyPath:"key"});r.result.createObjectStore("sessions",{keyPath:"id"})};r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(r.error) });
async function dbop(store, mode, operation) { const db=await dbPromise; return new Promise((resolve,reject)=>{const tx=db.transaction(store,mode);let result;try{const r=operation(tx.objectStore(store));r.onsuccess=()=>result=r.result;r.onerror=()=>reject(r.error)}catch(e){reject(e)}tx.oncomplete=()=>resolve(result);tx.onerror=()=>reject(tx.error);tx.onabort=()=>reject(tx.error)}) }
const put=(s,v)=>dbop(s,"readwrite",o=>o.put(v)); const all=s=>dbop(s,"readonly",o=>o.getAll()); const del=(s,k)=>dbop(s,"readwrite",o=>o.delete(k));
async function api(path,options={}) {const h=new Headers(options.headers||{});h.set("Authorization","Bearer "+token);const r=await fetch(path,{...options,headers:h}); if(!r.ok){let x;try{x=JSON.stringify(await r.json())}catch{x=await r.text()}throw Error(r.status+" "+x)}return r}
function message(t){$("state").textContent=t}
function clock(){const n=Math.floor((Date.now()-started)/1000);$("timer").textContent=String(Math.floor(n/60)).padStart(2,"0")+":"+String(n%60).padStart(2,"0")}
async function drain(){if(!token)return;if(draining){await drainTask;return drain()}draining=true;let done;drainTask=new Promise(r=>done=r);try{for(const p of (await all("parts")).sort((a,b)=>a.index-b.index)){try{await api(`/api/meetings/${p.id}/parts/${p.index}`,{method:"PUT",body:p.blob});await del("parts",p.key)}catch(e){message("片段已保存在手機，等待重試："+e.message);return}}for(const s of await all("sessions")){if(s.finished){const remain=(await all("parts")).filter(p=>p.id===s.id);if(remain.length)continue;try{await api(`/api/meetings/${s.id}/finish`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({expected:s.expected,mime:s.mime})});await del("sessions",s.id);message("錄音上傳與合併完成。") }catch(e){message("等待完成合併："+e.message)}}}}finally{draining=false;done()}}
$("connect").onclick=async()=>{token=$("token").value;sessionStorage.setItem("sx-token",token);try{await drain();await refresh();await driveStatus();message("連線成功。") }catch(e){message("連線失敗："+e.message)}};
$("start").onclick=async()=>{let stream;try{if(!window.isSecureContext)throw Error("麥克風需要 HTTPS 安全連線");if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder)throw Error("瀏覽器不支援錄音");stream=await navigator.mediaDevices.getUserMedia({audio:true}); const m=await (await api("/api/meetings",{method:"POST"})).json();active=m.id;sequence=0;recorder=new MediaRecorder(stream);await put("sessions",{id:active,finished:false,mime:recorder.mimeType});recorder.ondataavailable=e=>{if(!e.data.size)return;const index=sequence++, id=active;writes=writes.then(()=>put("parts",{key:id+":"+index,id,index,blob:e.data})).then(()=>{void drain()}).catch(err=>{message("儲存失敗，請勿關閉頁面："+err.message);throw err})};recorder.onerror=e=>message("錄音發生錯誤，請檢查麥克風："+(e.error?.message||"未知原因"));recorder.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());clearInterval(timer);try{await writes;if(sequence===0)throw Error("沒有收到音訊片段");await put("sessions",{id:active,finished:true,expected:sequence,mime:recorder.mimeType});await drain();await refresh()}catch(e){message("錄音尚未完成，請保留本頁並檢查："+e.message)}$("start").disabled=false;$("stop").disabled=true;$("badge").textContent="已停止"};recorder.start(300000);started=Date.now();clock();timer=setInterval(clock,1000);$("badge").textContent="錄音中";$("start").disabled=true;$("stop").disabled=false;message("錄音中，請保持頁面開啟。每約 5 分鐘保存片段。") }catch(e){stream?.getTracks().forEach(t=>t.stop());message("無法開始："+e.message)}};
$("stop").onclick=()=>{if(recorder&&recorder.state!=="inactive"){ $("stop").disabled=true;recorder.stop();message("正在儲存最後片段…") }};
$("retry").onclick=async()=>{await drain();await refresh()};window.addEventListener("online",()=>drain());
async function refresh(){const list=await (await api("/api/meetings")).json();const box=$("meetings");box.replaceChildren();if(!list.length){box.textContent="目前沒有錄音";return}for(const m of list){const row=document.createElement("div");row.className="item";const t=document.createElement("div");t.textContent=`${m.id} · ${m.state==="complete"?"已完成":"錄音中或待補傳"} · ${Object.keys(m.parts).length} 段`;row.append(t);const choose=document.createElement("button");choose.className="small";choose.textContent="選擇此會議";choose.onclick=()=>{$("meetingId").value=m.id};row.append(choose);if(m.state==="complete"){const download=document.createElement("button");download.className="small";download.textContent="下載完整錄音";download.onclick=async()=>{try{const b=await (await api(`/api/meetings/${m.id}/audio`)).blob();const url=URL.createObjectURL(b);const a=document.createElement("a");a.href=url;a.download="shengxu-"+m.id+(m.mime.includes("mp4")?".m4a":m.mime.includes("webm")?".webm":".audio");a.click();setTimeout(()=>URL.revokeObjectURL(url),60000)}catch(e){message(e.message)}};row.append(download);const dr=document.createElement("span");dr.className="hint";dr.textContent=" 雲端備份："+({uploaded:"已上傳",uploading:"上傳中",failed:"上傳失敗",not_connected:"尚未連接"}[m.drive?.status]||"待處理");row.append(dr);if(m.drive?.url){const link=document.createElement("a");link.href=m.drive.url;link.textContent=" 開啟 Drive";link.target="_blank";link.rel="noopener noreferrer";row.append(link)}else{const retry=document.createElement("button");retry.className="small";retry.textContent="上傳／重試 Drive";retry.onclick=async()=>{try{await api(`/api/meetings/${m.id}/drive-upload`,{method:"POST"});await refresh()}catch(e){message(e.message)}};row.append(retry)}}box.append(row)}}
$("refresh").onclick=()=>refresh().catch(e=>message(e.message));
$("summarize").onclick=async()=>{try{$("summarize").disabled=true;message("本機 AI 正在整理，請稍候…");const r=await api(`/api/meetings/${encodeURIComponent($("meetingId").value)}/summary`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({model:$("model").value,transcript:$("transcript").value})});$("summary").value=(await r.json()).summary;message("整理完成，請人工核對。") }catch(e){message("整理失敗："+e.message)}finally{$("summarize").disabled=false}};

async function driveStatus(){try{const r=await (await api("/api/drive/status")).json();$("driveStatus").textContent=r.connected?"已連接："+r.account:(r.configured?"尚未連接 Google Drive。":"Google Drive 尚未完成系統設定。")}catch(e){$("driveStatus").textContent="請先輸入聲緒密碼並連線。"}}
$("driveRefresh").onclick=()=>driveStatus();
$("driveConnect").onclick=async()=>{try{const r=await (await api("/api/drive/connect",{method:"POST"})).json();window.location.assign(r.url)}catch(e){$("driveStatus").textContent="無法連接："+e.message}};
```

## requirements.txt

### 修改前

```text
fastapi>=0.115,<1
uvicorn[standard]>=0.30,<1
```

### 修改後

```text
fastapi>=0.115,<1
uvicorn[standard]>=0.30,<1
google-api-python-client>=2.0,<3
google-auth-oauthlib>=1.2,<2
```
