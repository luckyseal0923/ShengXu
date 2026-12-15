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


@app.get("/privacy", include_in_schema=False)
def privacy():
    return FileResponse(ROOT / "web" / "privacy.html", headers={"Cache-Control": "no-cache"})


@app.get("/terms", include_in_schema=False)
def terms():
    return FileResponse(ROOT / "web" / "terms.html", headers={"Cache-Control": "no-cache"})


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
