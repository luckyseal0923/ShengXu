import asyncio
import hashlib, hmac, json, os, re, shutil, subprocess, threading, time, uuid
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Response, HTTPException, Request as Incoming
from fastapi.responses import FileResponse, HTMLResponse
from server import drive, uploads, transcription, gemini, minutes, live, marks, simulation, speakers
from server import voice_model, voice_match, speaker_names
from starlette.concurrency import run_in_threadpool
from server.sessions import COOKIE, COOKIE_SECONDS, LEGACY_DEVICE_SECONDS, PERMANENT, Sessions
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

sessions = Sessions(DATA, TOKEN)


@app.middleware("http")
async def private_responses(request: Incoming, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def check_password(request):
    expected = ("Bearer " + TOKEN).encode()
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), expected):
        raise HTTPException(401, "存取密碼不正確")


def browser_key(request):
    # A custom header is required even for reads. Cross-origin forms cannot set
    # it, and this server does not grant cross-origin preflights.
    marker = request.headers.get("x-shengxu-session", "")
    if not marker or request.headers.get("sec-fetch-site", "same-origin") != "same-origin":
        raise HTTPException(403, "請從聲緒網站操作")
    device = marker == "device"
    return (request.cookies.get(COOKIE) if device else marker), device


def auth(request):
    if "authorization" in request.headers:
        return check_password(request)  # Existing clients can still use Bearer.
    if not request.headers.get("x-shengxu-session") or sessions.lookup(*browser_key(request)) is None:
        raise HTTPException(401, "連線已過期，請重新輸入存取密碼")


def forget_session(request):
    key, device = browser_key(request)
    sessions.lookup(key, device, revoke=True)
    return device


def clear_cookie(response):
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def set_device_cookie(response, value, lifetime):
    response.set_cookie(COOKIE, value, max_age=lifetime, path="/",
                        secure=True, httponly=True, samesite="strict")


def session_info(device, expires):
    connected = expires is not None
    persistent = device and expires == PERMANENT
    return {"connected": connected, "remembered": device and connected,
            "persistent": persistent, "expires": None if persistent else expires}


@app.post("/api/session")
def sign_in(request: Incoming, response: Response, remember: bool = False, persistent: bool = False):
    check_password(request)
    # Only the new explicit opt-in can request a permanent login. Old pages
    # advertising 30 days still send just remember=true.
    device = remember or persistent
    if not forget_session(request):
        sessions.lookup(request.cookies.get(COOKIE), True, revoke=True)
    value, expires = sessions.issue(device, persistent=persistent)
    if device:
        set_device_cookie(response, value, COOKIE_SECONDS if persistent else LEGACY_DEVICE_SECONDS)
    else:
        clear_cookie(response)
    return {**session_info(device, expires), "tab": None if device else value}


@app.get("/api/session")
def session_status(request: Incoming, response: Response):
    value, device = browser_key(request)
    expires = sessions.lookup(value, device)
    if device and expires == PERMANENT:
        # Browsers cap cookie lifetimes. Renew only an existing, valid device.
        set_device_cookie(response, value, COOKIE_SECONDS)
    return session_info(device, expires)


@app.delete("/api/session")
def sign_out(request: Incoming, response: Response):
    if forget_session(request):
        clear_cookie(response)
    return {"connected": False}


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
def create(request: Incoming, transcribe: bool = False, summarize: bool = False, stream: bool = False,
           plan: marks.Plan | None = None, match: bool = False):
    auth(request)
    if summarize and not transcribe:
        raise HTTPException(400, "請先選擇自動轉錄。")
    if summarize and not gemini.configured():
        raise HTTPException(503, "尚未設定 Gemini 金鑰，請取消自動摘要。")
    if transcribe and not transcription.configured():
        raise HTTPException(503, "Deepgram 尚未設定，請取消自動轉錄後再錄音。")
    d = DATA / uuid.uuid4().hex
    d.mkdir(); (d / "parts").mkdir()
    m = {"id": d.name, "state": "recording", "parts": {}, "expected": None, "mime": "", "error": "",
         "source": "live", "created_at": time.time(), "auto_transcribe": transcribe,
         "auto_minutes": summarize, "stream": transcribe and stream, "voice_match": match and transcribe and stream}
    if plan:
        marks.set_plan(d, plan)
    write(d, m); return m


@app.put("/api/uploads/{key}")
async def import_recording(key: str, offset: int, size: int, request: Incoming, practice: bool = False):
    auth(request)
    name = uploads.filename(request.headers.get("x-shengxu-filename", ""))
    data = await uploads.chunk(request, key, offset, size)
    try:
        received, created = await run_in_threadpool(uploads.save, DATA, key, name, offset, size, data, practice)
    except OSError:
        raise HTTPException(503, "伺服器無法儲存檔案，請確認剩餘空間再重試")
    if created and not practice:
        await run_in_threadpool(queue_drive_upload, key)
    return {"id": key, "received": received, "complete": received == size}


@app.post("/api/meetings/{meeting}/simulate", status_code=201)
def simulate(meeting: str, body: simulation.Options, request: Incoming):
    auth(request)
    source = folder(meeting)
    d = DATA / uuid.uuid4().hex
    with lock:
        meta, seed = simulation.prepare(source, read(source), d, body)
        if body.plan:
            marks.set_plan(d, body.plan)
        write(d, meta)
    return {"meeting": meta, "seed": seed}


@app.post("/api/meetings/{meeting}/simulate/progress")
def simulation_progress(meeting: str, body: simulation.Progress, request: Incoming):
    auth(request)
    d = folder(meeting)
    with lock:
        return simulation.advance(d, read(d), body, write)


@app.get("/api/meetings")
def listing(request: Incoming):
    auth(request)
    items = []
    for d in DATA.iterdir():
        if (d / "meeting.json").is_file():
            m = read(d)
            speech = transcription.brief(d)
            if speech["status"] != "idle" or speech["marks_version"]:
                m["speech"] = speech
            items.append(m)
    return sorted(items, key=lambda m: (m.get("created_at", 0), m["id"]), reverse=True)

@app.get("/api/meetings/{meeting}")
def status(meeting: str, request: Incoming):
    auth(request); return read(folder(meeting))

@app.put("/api/meetings/{meeting}/parts/{index}")
async def part(meeting: str, index: int, request: Incoming, last: bool = False):
    auth(request)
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
        if not last:
            transcription.enqueue(d, m)
    return {"ok": True, "sha256": digest}

class Finish(BaseModel):
    expected: int
    mime: str = ""

@app.post("/api/meetings/{meeting}/finish")
def finish(meeting: str, body: Finish, request: Incoming):
    auth(request); d = folder(meeting)
    if body.expected < 1 or body.expected > 10001: raise HTTPException(400, "片段數量無效")
    with lock:
        m = read(d)
        if m.get("source") == "simulation":
            raise HTTPException(409, "模擬會議請用結束模擬。")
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
        transcription.enqueue(d, m)
    queue_drive_upload(meeting)
    return m

@app.get("/api/meetings/{meeting}/audio")
def audio(meeting: str, request: Incoming):
    auth(request); d = folder(meeting); m = read(d)
    if m["state"] != "complete": raise HTTPException(409, "尚未完成")
    return FileResponse(d / "recording.original", media_type=m["mime"] or "application/octet-stream",
                        filename=m.get("filename", "recording"))

# Only serve the timestamp of an existing turn, never a client-defined audio range.
_clip_slots = threading.BoundedSemaphore(2)


@app.get("/api/meetings/{meeting}/turn-audio/{ref}")
def turn_audio(meeting: str, ref: int, start: int, end: int, request: Incoming):
    auth(request)
    d = folder(meeting)
    turns = transcription.status(d)["turns"]
    if not 1 <= ref <= len(turns):
        raise HTTPException(409, "這段發言尚未同步，請稍後再試。")
    turn = turns[ref-1]
    if (start != round(turn["at"]*16000) or end != round(turn.get("end",0)*16000)
            or not 0 < end-start <= 90*16000):
        raise HTTPException(409, "發言時間已變更或缺少完整時間，請重新核對逐字稿。")
    m = read(d)
    count = 0
    if m.get("state")=="recording":
        while str(count) in m["parts"]:
            count += 1
        if not count:
            raise HTTPException(409, "這段原音還沒上傳，請稍後再試。")
    if not _clip_slots.acquire(blocking=False):
        raise HTTPException(503,"回聽忙碌中，請稍後再試。")
    try:
        try:
            pcm = voice_match.read_file(d,start,end,count)
        except (OSError,subprocess.TimeoutExpired):
            pcm = b""
    finally:
        _clip_slots.release()
    if not pcm or len(pcm)//2 < end-start-1600 or len(pcm)//2 > end-start:
        raise HTTPException(409, "暫時無法取得這段原音，請在音檔儲存完成後再試。")
    return Response(pcm,media_type="application/octet-stream")


@app.get("/api/transcription")
def transcription_settings(request: Incoming):
    auth(request)
    return {"configured": transcription.configured(), "gemini": gemini.configured(),
            "voice_match":voice_model.PATH.is_file()}


@app.get("/api/meetings/{meeting}/transcription")
def transcript(meeting: str, request: Incoming):
    auth(request)
    d = folder(meeting)
    data = transcription.status(d)
    data["marks"] = marks.read(d)
    data.update(speakers.project(data, data["marks"]))
    data.update(speaker_names.resolve(speaker_names.read(d),data,data["marks"]))
    data["minutes"] = minutes.status(d, data)
    return data


@app.put("/api/meetings/{meeting}/speaker-plan")
def speaker_plan(meeting: str, plan: marks.Plan, version: int, request: Incoming):
    auth(request)
    try:
        return marks.set_plan(folder(meeting), plan, version)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/meetings/{meeting}/speaker-edits")
def speaker_edit(meeting: str, edit: speakers.Edit, request: Incoming):
    auth(request)
    d = folder(meeting)
    try:
        speech = transcription.status(d)
        data = speakers.apply(d, speech, edit)
        return {"marks":data, **speakers.project(speech,data)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/meetings/{meeting}/speaker-suggestions")
def speaker_suggestions(meeting: str, body: speakers.Request, request: Incoming):
    auth(request)
    d = folder(meeting)
    try:
        return speakers.suggest(transcription.status(d), marks.read(d), body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except gemini.Problem as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/meetings/{meeting}/transcription", status_code=202)
def start_transcription(meeting: str, request: Incoming, summarize: bool = False):
    auth(request)
    if summarize and not gemini.configured():
        raise HTTPException(503, "尚未設定 Gemini 金鑰")
    d = folder(meeting)
    if not transcription.configured():
        raise HTTPException(503, "尚未設定 Deepgram 金鑰")
    with lock:
        m = read(d)
        if m["state"] != "complete":
            raise HTTPException(409, "請先完成錄音或檔案上傳")
        if m.get("mode") == "replay":
            raise HTTPException(409, "省額度重播不呼叫 Deepgram。")
        transcription.enqueue(d, {**m, "auto_minutes": summarize}, retry=True)
    return transcription.brief(d)


@app.post("/api/meetings/{meeting}/minutes", status_code=202)
def request_minutes(meeting: str, request: Incoming):
    auth(request)
    d = folder(meeting)
    if not gemini.configured():
        raise HTTPException(503, "尚未設定 Gemini 金鑰")
    data = transcription.status(d)
    if not data["final"] or not data["turns"]:
        raise HTTPException(409, "請先完成整場轉錄，並確認有可辨識的語音。")
    minutes.enqueue(d, data)
    return minutes.status(d, data)


@app.post("/api/meetings/{meeting}/marks")
def add_mark(meeting: str, mark: marks.Mark, request: Incoming):
    auth(request)
    try:
        return marks.change(folder(meeting), mark.id, mark)
    except ValueError as exc:
        raise HTTPException(400, "請確認標記內容或數量") from exc


@app.delete("/api/meetings/{meeting}/marks/{key}")
def remove_mark(meeting: str, key: str, request: Incoming):
    auth(request)
    return marks.change(folder(meeting), key)


def valid_origin(ws):
    origin = ws.headers.get("origin", "")
    host = ws.headers.get("host", "")
    local = host.split(":")[0] in ("localhost", "127.0.0.1")
    return host and (origin == "https://" + host or (local and origin == "http://" + host))


@app.websocket("/api/meetings/{meeting}/voice-match")
async def match_voices(meeting: str, ws: WebSocket):
    if not valid_origin(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        marker = await asyncio.wait_for(ws.receive_text(), timeout=5)
        device = marker == "device"
        token = ws.cookies.get(COOKIE) if device else marker
        if sessions.lookup(token,device) is None or not voice_model.PATH.is_file():
            await ws.close(code=1008)
            return
        d = folder(meeting)

        def authorized():
            m = read(d)
            return (m.get("voice_match") and m["state"] in ("recording","simulating")
                    and sessions.lookup(token,device) is not None)

        if not authorized():
            await ws.close(code=1008)
            return
        await voice_match.serve(ws,d,read(d).get("source")=="simulation",authorized)
    except Exception:
        # This opt-in socket must not affect the main recorder or expose provider data.
        pass
    finally:
        try:
            await ws.close()
        except (RuntimeError,OSError,WebSocketDisconnect):
            pass


@app.websocket("/api/meetings/{meeting}/live")
async def stream_audio(meeting: str, ws: WebSocket):
    if not valid_origin(ws):
        await ws.close(code=1008)
        return
    await ws.accept()
    claimed = False
    try:
        marker = await asyncio.wait_for(ws.receive_text(), timeout=5)
        device = marker == "device"
        token = ws.cookies.get(COOKIE) if device else marker
        if sessions.lookup(token, device) is None or not transcription.configured():
            await ws.close(code=1008)
            return
        d = folder(meeting)

        def allowed():
            m = read(d)
            return (m.get("stream") and m.get("auto_transcribe") and m["state"] in ("recording", "simulating")
                    and sessions.lookup(token, device) is not None)

        with lock:
            claimed = allowed() and transcription.claim_stream(d)
        if not claimed:
            await ws.close(code=1008)
            return
        if read(d).get("source") == "simulation":
            await live.relay(ws, d, allowed, playback=simulation.feed)
        else:
            await live.relay(ws, d, allowed)
    except Exception:
        # Upstream errors can contain provider headers. Only signal fallback.
        pass
    finally:
        if claimed:
            transcription.release_stream(d)
        try:
            await ws.close()
        except (RuntimeError, OSError, WebSocketDisconnect):
            pass


@app.put("/api/meetings/{meeting}/speaker-name")
def name_speaker(meeting: str, body: speaker_names.Rename, request: Incoming):
    auth(request)
    try:
        return speaker_names.save(folder(meeting),body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.put("/api/meetings/{meeting}/speakers")
def save_speaker_names(meeting: str, names: dict[str, str], request: Incoming):
    auth(request)
    try:
        return transcription.rename(folder(meeting), names)
    except transcription.Problem as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/meetings/{meeting}/summary", include_in_schema=False)
def retired_local_summary(meeting: str, request: Incoming):
    # Old tabs promised local processing. Never forward that text to Google.
    auth(request)
    raise HTTPException(410, "本機整理已停用。請先複製保留編輯內容，再重新整理頁面，選用 Gemini 摘要。")


def queue_drive_upload(meeting):
    d = folder(meeting)
    with lock:
        m = read(d)
        if m.get("source") == "simulation" or m["state"] != "complete" or m.get("drive", {}).get("status") == "uploaded" or meeting in uploading:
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
def drive_status(request: Incoming):
    auth(request)
    return drive.status()


@app.post("/api/drive/connect")
def drive_connect(request: Incoming):
    auth(request)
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
    return result("Google Drive 已連接。返回聲緒後，系統會自動顯示已連接的帳號。", 200)


@app.post("/api/meetings/{meeting}/drive-upload")
def drive_retry(meeting: str, request: Incoming):
    auth(request)
    if not drive.status()["connected"]:
        raise HTTPException(409, "請先連接 Google Drive")
    d = folder(meeting)
    if read(d).get("source") == "simulation":
        raise HTTPException(409, "模擬會議不會重複備份。")
    if read(d)["state"] != "complete":
        raise HTTPException(409, "請先完成音檔合併")
    queue_drive_upload(meeting)
    return read(d)
