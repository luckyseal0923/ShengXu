# 聲緒 Google Drive 授權與備份修正

基準版本為 `65a961b`。以下各節均為完整檔案，可將修改後的內容複製到對應路徑。

## server/drive.py

### 修改前

```python
"""Google Drive storage adapter. OAuth credentials stay on the server, never in Git."""
import json
import logging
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

SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/drive.file",
]
EXPECTED_EMAIL = os.environ.get("SHENGXU_DRIVE_ACCOUNT", "").strip().lower()
DATA = Path(os.environ.get("SHENGXU_DATA", str(Path(__file__).resolve().parent.parent / "data"))).resolve()
TOKEN_PATH = DATA / "drive-token.json"
LOCK = threading.RLock()
STATES = {}
logger = logging.getLogger(__name__)


class DriveAuthError(Exception):
    """An OAuth failure with a safe diagnostic stage."""

    def __init__(self, stage):
        self.stage = stage
        super().__init__(stage)


def _auth_step(stage, operation):
    try:
        return operation()
    except Exception as exc:
        # Do not log exception messages: they can contain tokens or account data.
        logger.warning("Google Drive OAuth failed: stage=%s error_type=%s", stage, type(exc).__name__)
        raise DriveAuthError(stage) from exc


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
    url, _ = flow.authorization_url(state=state, access_type="offline", prompt="consent", login_hint=EXPECTED_EMAIL)
    with LOCK:
        now = time.time()
        for key, entry in list(STATES.items()):
            if now - entry["created"] > 600:
                del STATES[key]
        STATES[state] = {"created": now, "code_verifier": flow.code_verifier}
    return url


def finish_auth(state, code):
    with LOCK:
        entry = STATES.pop(state, None)
    if entry is None or time.time() - entry["created"] > 600:
        raise DriveAuthError("state")
    client, redirect = _auth_step("config", config)
    flow = _auth_step("flow", lambda: Flow.from_client_config(
        client, scopes=SCOPES, state=state, redirect_uri=redirect,
        code_verifier=entry["code_verifier"],
    ))
    _auth_step("token", lambda: flow.fetch_token(code=code))
    creds = flow.credentials
    info = _auth_step("userinfo", lambda: build("oauth2", "v2", credentials=creds, cache_discovery=False).userinfo().get().execute())
    email = (info.get("email") or "").lower()
    if email != EXPECTED_EMAIL or not info.get("verified_email"):
        raise DriveAuthError("account")
    if not creds.refresh_token:
        raise DriveAuthError("refresh_token")
    def save_token():
        DATA.mkdir(parents=True, exist_ok=True)
        value = json.loads(creds.to_json())
        value["account_email"] = email
        tmp = TOKEN_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(value), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, TOKEN_PATH)
    _auth_step("save", save_token)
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

### 修改後

```python
"""Google Drive storage adapter. OAuth credentials stay on the server, never in Git."""
import json
import logging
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

EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
SCOPES = ["openid", EMAIL_SCOPE, DRIVE_SCOPE]
EXPECTED_EMAIL = os.environ.get("SHENGXU_DRIVE_ACCOUNT", "").strip().lower()
DATA = Path(os.environ.get("SHENGXU_DATA", str(Path(__file__).resolve().parent.parent / "data"))).resolve()
TOKEN_PATH = DATA / "drive-token.json"
LOCK = threading.RLock()
STATES = {}
logger = logging.getLogger(__name__)


class DriveAuthError(Exception):
    """An OAuth failure with a safe diagnostic stage."""

    def __init__(self, stage):
        self.stage = stage
        super().__init__(stage)


def _auth_step(stage, operation):
    try:
        return operation()
    except Exception as exc:
        # Do not log exception messages: they can contain tokens or account data.
        logger.warning("Google Drive OAuth failed: stage=%s error_type=%s", stage, type(exc).__name__)
        raise DriveAuthError(stage) from exc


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
    flow = Flow.from_client_config(client, scopes=SCOPES, redirect_uri=redirect,
                                   autogenerate_code_verifier=True)
    state = secrets.token_urlsafe(32)
    url, _ = flow.authorization_url(state=state, access_type="offline", prompt="consent", login_hint=EXPECTED_EMAIL)
    with LOCK:
        now = time.time()
        for key, entry in list(STATES.items()):
            if now - entry["created"] > 600:
                del STATES[key]
        STATES[state] = {"created": now, "code_verifier": flow.code_verifier}
    return url


def _exchange_code(flow, code):
    # Compare the scopes returned by Google's token endpoint, not the browser.
    # Google can return email, userinfo.email, or both for the same grant.
    token = _auth_step("token", lambda: flow.fetch_token(code=code, timeout=20))
    granted = token.get("scope") or []
    if isinstance(granted, str):
        granted = granted.split()
    canonical = {EMAIL_SCOPE if s == "email" else s for s in granted}
    if canonical != set(SCOPES):
        logger.warning("Google Drive grant mismatch: openid=%s email=%s drive_file=%s extra=%s",
                       "openid" in canonical, EMAIL_SCOPE in canonical,
                       DRIVE_SCOPE in canonical, bool(canonical - set(SCOPES)))
        raise DriveAuthError("scope")
    flow.oauth2session.scope = SCOPES
    return _auth_step("credentials", lambda: flow.credentials)


def finish_auth(state, code):
    with LOCK:
        entry = STATES.pop(state, None)
    if not entry or not entry["code_verifier"] or time.time() - entry["created"] > 600:
        raise DriveAuthError("state")
    client, redirect = _auth_step("config", config)
    # Defer oauthlib's literal set comparison to _exchange_code's explicit check.
    flow = _auth_step("flow", lambda: Flow.from_client_config(
        client, scopes=None, state=state, redirect_uri=redirect,
        code_verifier=entry["code_verifier"],
    ))
    creds = _exchange_code(flow, code)
    info = _auth_step("userinfo", lambda: build("oauth2", "v2", credentials=creds, cache_discovery=False).userinfo().get().execute())
    email = (info.get("email") or "").lower()
    if email != EXPECTED_EMAIL or info.get("verified_email") is not True:
        raise DriveAuthError("account")
    if not creds.refresh_token:
        raise DriveAuthError("refresh_token")
    _auth_step("save", lambda: _save_credentials(creds, email))
    return email


def _save_credentials(creds, email):
    with LOCK:
        DATA.mkdir(parents=True, exist_ok=True)
        value = json.loads(creds.to_json())
        value["account_email"] = email
        tmp = TOKEN_PATH.with_suffix(".tmp")
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600),
                       "w", encoding="utf-8") as out:
            json.dump(value, out)
        os.replace(tmp, TOKEN_PATH)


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
            _save_credentials(creds, EXPECTED_EMAIL)
        return creds


def status():
    if not TOKEN_PATH.exists():
        return {"connected": False, "account": None, "configured": bool(os.environ.get("GOOGLE_CLIENT_ID") and os.environ.get("GOOGLE_CLIENT_SECRET") and os.environ.get("GOOGLE_DRIVE_REDIRECT_URI") and EXPECTED_EMAIL)}
    value = json.loads(TOKEN_PATH.read_text(encoding="utf-8"))
    return {"connected": True, "account": value.get("account_email"), "configured": True}


def _find(service, query):
    return service.files().list(q=query, spaces="drive", fields="files(id,name,webViewLink)", pageSize=10).execute().get("files", [])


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

## server/app.py

### 修改前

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
    except drive.DriveAuthError as exc:
        return HTMLResponse(f"Google 授權未完成（階段：{exc.stage}）。請返回聲緒重新連接。", status_code=400)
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
def drive_callback(request: Incoming, state: str = "", code: str = "", error: str = ""):
    # FastAPI already parsed these one-time values. Omit them from Uvicorn's access log.
    request.scope["query_string"] = b""

    def result(message, status=400):
        return HTMLResponse(
            '<meta charset="utf-8"><title>聲緒 · Google Drive</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<script>history.replaceState(null, "", location.pathname)</script>'
            f'<p>{message}</p><a href="/">返回聲緒</a>',
            status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    if error or not state or not code:
        return result("Google 授權未完成。請返回聲緒重試。")
    try:
        drive.finish_auth(state, code)
    except drive.DriveAuthError as exc:
        messages = {
            "state": "這次連線已過期或已使用。請從聲緒重新開始連線。",
            "scope": "Google 回傳的權限與聲緒所需權限不符。請確認已允許聲緒存取其建立的 Drive 檔案。",
            "account": "請使用聲緒指定且已驗證的 Google 帳號重新授權。",
            "refresh_token": "Google 未提供離線授權。請返回聲緒重新連接。",
            "save": "無法儲存授權。請檢查伺服器資料夾的寫入權限。",
        }
        return result(messages.get(exc.stage, "Google 授權未完成。") + f"（階段：{exc.stage}）")
    except Exception:
        return result("聲緒處理授權時發生錯誤，請檢查伺服器紀錄。", 500)
    return result("Google Drive 已連接。請返回聲緒，按「更新連線狀態」確認帳號。", 200)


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

## tests/test_drive_auth.py

### 修改前

```python
import base64
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from server import drive


class DriveAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        drive.STATES.clear()
        self.addCleanup(drive.STATES.clear)
        client = {"web": {"client_id": "test", "client_secret": "test",
                          "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                          "token_uri": "https://oauth2.googleapis.com/token",
                          "redirect_uris": ["https://example.com/callback"]}}
        self.config = patch.object(drive, "config", return_value=(client, "https://example.com/callback"))
        self.config.start()
        self.addCleanup(self.config.stop)

    def test_pkce_verifier_is_preserved_for_token_exchange(self):
        url = drive.auth_url()
        query = parse_qs(urlparse(url).query)
        state = query["state"][0]
        verifier = drive.STATES[state]["code_verifier"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(query["code_challenge"], [challenge])
        creds = MagicMock(refresh_token="test-refresh")
        creds.to_json.return_value = json.dumps({"token": "test"})
        service = MagicMock()
        service.userinfo.return_value.get.return_value.execute.return_value = {"email": "test@example.com", "verified_email": True}
        seen = []

        def fetch_token(flow, **kwargs):
            seen.append(flow.code_verifier)

        with patch.object(drive, "DATA", Path(self.tmp.name)), patch.object(drive, "TOKEN_PATH", Path(self.tmp.name) / "token.json"), patch.object(drive, "EXPECTED_EMAIL", "test@example.com"), patch.object(drive, "build", return_value=service), patch.object(drive.Flow, "fetch_token", autospec=True, side_effect=fetch_token), patch.object(drive.Flow, "credentials", new_callable=lambda: property(lambda self: creds)):
            self.assertEqual(drive.finish_auth(state, "test-code"), "test@example.com")
        self.assertEqual(seen, [verifier])
        self.assertNotIn(state, drive.STATES)

    def test_state_cannot_be_reused_or_expired(self):
        drive.STATES["expired"] = {"created": time.time() - 601, "code_verifier": "test"}
        for state in ("expired", "missing"):
            with self.subTest(state=state), self.assertRaises(drive.DriveAuthError) as caught:
                drive.finish_auth(state, "test-code")
            self.assertEqual(caught.exception.stage, "state")


if __name__ == "__main__":
    unittest.main()
```

### 修改後

```python
import base64
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import HttpMockSequence
from requests import Response

from server import drive


class DriveAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        drive.STATES.clear()
        self.addCleanup(drive.STATES.clear)
        client = {"web": {"client_id": "test", "client_secret": "test",
                          "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                          "token_uri": "https://oauth2.googleapis.com/token",
                          "redirect_uris": ["https://example.com/callback"]}}
        self.config = patch.object(drive, "config", return_value=(client, "https://example.com/callback"))
        self.config.start()
        self.addCleanup(self.config.stop)

        self.path = Path(self.tmp.name) / "token.json"
        settings = patch.multiple(drive, DATA=self.path.parent, TOKEN_PATH=self.path,
                                  EXPECTED_EMAIL="test@example.com")
        settings.start()
        self.addCleanup(settings.stop)

    def exchange(self, scope, email="test@example.com", verified=True, refresh="test-refresh"):
        query = parse_qs(urlparse(drive.auth_url()).query)
        state = query["state"][0]
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["access_type"], ["offline"])

        def respond(session, request, **kwargs):
            # Exercise real request construction, PKCE and oauthlib's scope parser.
            data = parse_qs(request.body)
            self.assertEqual(data["code"], ["test-code"])
            verifier = data["code_verifier"][0]
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            self.assertEqual(query["code_challenge"], [challenge])
            response = Response()
            response.status_code = 200
            response.request = request
            response._content = json.dumps({
                "token_type": "Bearer", "access_token": "test", "expires_in": 3600,
                "refresh_token": refresh, "scope": scope,
            }).encode()
            return response

        with patch("requests.sessions.Session.send", respond), patch.object(drive, "build") as api:
            api.return_value.userinfo.return_value.get.return_value.execute.return_value = {
                "email": email, "verified_email": verified,
            }
            self.assertEqual(drive.finish_auth(state, "test-code"), "test@example.com")
        self.assertNotIn(state, drive.STATES)
        with self.assertRaises(drive.DriveAuthError) as replay:
            drive.finish_auth(state, "test-code")
        self.assertEqual(replay.exception.stage, "state")

    def test_email_aliases_pkce_and_credential_reload(self):
        for email_scope in ("email", drive.EMAIL_SCOPE, "email " + drive.EMAIL_SCOPE):
            with self.subTest(scope=email_scope):
                self.exchange(f"{drive.DRIVE_SCOPE} openid {email_scope}")
                self.assertTrue(drive.credentials().valid)
                self.assertEqual(drive.status()["account"], "test@example.com")

    def test_missing_or_unexpected_scopes_are_rejected(self):
        for scope in ("openid email", "openid " + drive.DRIVE_SCOPE, None,
                      " ".join(drive.SCOPES) + " https://www.googleapis.com/auth/drive"):
            with self.subTest(scope=scope), self.assertRaises(drive.DriveAuthError) as failure:
                self.exchange(scope)
            self.assertEqual(failure.exception.stage, "scope")
            self.assertFalse(self.path.exists())

    def test_invalid_account_or_no_offline_grant(self):
        for options, stage in (({"email": "other@example.com"}, "account"),
                               ({"verified": False}, "account"), ({"refresh": None}, "refresh_token")):
            with self.subTest(options=options), self.assertRaises(drive.DriveAuthError) as failure:
                self.exchange(" ".join(drive.SCOPES), **options)
            self.assertEqual(failure.exception.stage, stage)
            self.assertFalse(self.path.exists())

    def test_backup_finds_existing_file_using_drive_v3(self):
        http = HttpMockSequence([
            ({"status": "200"}, b'{"files":[{"id":"folder"}]}'),
            ({"status": "200"}, b'{"files":[{"id":"existing"}]}'),
        ])
        service = build("drive", "v3", http=http, cache_discovery=False)
        with patch.object(drive, "credentials", return_value=Credentials("dummy")), \
                patch.object(drive, "build", return_value=service):
            self.assertEqual(drive.upload("a" * 32, self.path, "audio/webm")["id"], "existing")

    def test_state_cannot_be_reused_or_expired(self):
        drive.STATES["expired"] = {"created": time.time() - 601, "code_verifier": "test"}
        for state in ("expired", "missing"):
            with self.subTest(state=state), self.assertRaises(drive.DriveAuthError) as caught:
                drive.finish_auth(state, "test-code")
            self.assertEqual(caught.exception.stage, "state")


if __name__ == "__main__":
    unittest.main()
```
