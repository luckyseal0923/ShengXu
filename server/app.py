import asyncio
import sys
import hashlib, hmac, json, os, re, shutil, subprocess, threading, time, uuid
from pathlib import Path
from collections import deque
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Response, HTTPException, Request as Incoming, Query
from fastapi.responses import FileResponse, HTMLResponse
from server import drive, recording_names, uploads, transcription, gemini, minutes, live, marks, simulation, speakers, local_models
from server import voice_model, voice_match, speaker_names, worker_queue, local_live
from starlette.concurrency import run_in_threadpool
from server.sessions import PasswordChangeRequired, ADMIN, COOKIE, COOKIE_SECONDS, LEGACY_DEVICE_SECONDS, PERMANENT, Sessions
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal
from server import storage
from concurrent.futures import ThreadPoolExecutor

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
backup_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="drive")

sessions = Sessions(DATA, TOKEN)


class WorkerIdentity(BaseModel):
    worker: str = Field(pattern=r"^[0-9a-f]{32}$")


class WorkerASRModel(BaseModel):
    id: str = Field(min_length=1, max_length=160)
    label: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=500)
    use_cases: list[str] = Field(default_factory=list, max_length=10)
    output_note: str = Field(default="", max_length=500)


class WorkerHeartbeat(WorkerIdentity):
    asr_ready: bool
    summary_ready: bool
    asr_model: str = Field(max_length=160)
    summary_model: str = Field(max_length=160)
    realtime: bool = False
    stream_speakers: bool = False
    sentence_stream: bool = False
    adaptive_stream: bool = False
    asr_models: list[WorkerASRModel] = Field(default_factory=list, max_length=20)
    diarization_ready: bool = False
    streaming_ready: bool = False
    job: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    lease: str = Field(default="", max_length=100)


@app.post("/api/local-worker/heartbeat")
def local_worker_heartbeat(body: WorkerHeartbeat, request: Incoming):
    worker_queue.authorize(request)
    return worker_queue.heartbeat(body.model_dump())


@app.post("/api/local-worker/claim")
def local_worker_claim(body: WorkerIdentity, request: Incoming, wait: float = Query(default=0., ge=0, le=5)):
    worker_queue.authorize(request)
    return {"job": worker_queue.claim(body.worker, wait)}


@app.get("/api/local-worker/jobs/{job}/audio")
def local_worker_audio(job: str, request: Incoming):
    worker_queue.authorize(request)
    return FileResponse(worker_queue.audio(job, request.headers.get("x-shengxu-worker", ""),
                        request.headers.get("x-shengxu-lease", "")), media_type="application/octet-stream")


@app.post("/api/local-worker/jobs/{job}/{action}")
async def local_worker_result(job: str, action: Literal["complete", "fail"], request: Incoming):
    worker_queue.authorize(request)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16 * 1024 * 1024:
            raise HTTPException(413, "工作結果超過上限。")
        raw.extend(chunk)
    try:
        body = json.loads(raw)
        identity = WorkerIdentity.model_validate(body)
        lease = body["lease"]
        if not isinstance(lease, str) or len(lease) > 100:
            raise ValueError()
        if action == "complete":
            await run_in_threadpool(worker_queue.complete, job, identity.worker, lease, body["result"])
        else:
            await run_in_threadpool(worker_queue.fail, job, identity.worker, lease)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "工作結果格式無效。") from None
    return {"saved": True}


@app.middleware("http")
async def private_responses(request: Incoming, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def check_password(request):
    if sessions.admin_email():
        raise HTTPException(401, "管理者已啟用個人登入，請使用聲緒登入頁。")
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
        check_password(request)  # Legacy installations only.
        return ADMIN
    if not request.headers.get("x-shengxu-session"):
        raise HTTPException(401, "請先登入。")
    identity = sessions.identity(*browser_key(request))
    if not identity or request.headers.get("x-shengxu-owner",identity[0]) != identity[0]:
        raise HTTPException(401, "登入狀態已變更，請重新登入。")
    return identity[0]


def require_admin(request):
    if auth(request) != ADMIN:
        raise HTTPException(403, "僅限管理者操作。")


def recording_root(owner):
    # Existing flat recordings stay in place. New accounts use opaque, server-created IDs.
    if owner == ADMIN:
        return DATA
    if not re.fullmatch("[0-9a-f]{32}", owner):
        raise HTTPException(403, "無效的帳號。")
    base = DATA / ".members" / owner
    base.mkdir(parents=True, exist_ok=True)
    return base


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


# Bound the hash work and registration volume on this single-process service.
_attempts = deque()
_attempt_lock = threading.Lock()


def throttle(request, action):
    now = time.monotonic()
    peer = request.client.host if request.client else ""
    with _attempt_lock:
        while _attempts and _attempts[0][0] < now-60:
            _attempts.popleft()
        recent = [ip for _,kind,ip in _attempts if kind == action]
        if len(recent) >= 180 or recent.count(peer) >= (12 if action == "register" else 40):
            raise HTTPException(429, "嘗試次數過多，請稍後再試。")
        _attempts.append((now,action,peer))


async def account_input(request, action):
    browser_key(request)
    throttle(request,action)
    # Do not echo submitted credentials or contact data in validation errors.
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 8192:
                raise ValueError
            body.extend(chunk)
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data,dict) or not all(isinstance(v,str) for v in data.values()):
            raise ValueError
        if not data.get("password") or (action == "login" and not data.get("username")):
            raise ValueError
        for v in data.values():
            v.encode()
        return data
    except (ValueError, TypeError, RecursionError):
        raise HTTPException(400,"請確認帳號、密碼及欄位格式。") from None


@app.post("/api/register",status_code=201)
async def register(request: Incoming):
    data = await account_input(request,"register")
    profile = {}
    for field,label,limit in (("fullName","姓名",60), ("phone","電話",32), ("email","Email",254),
                              ("jobTitle","職稱",80), ("department","服務單位",120), ("organization","服務機構",120)):
        value = data.get(field,"").strip()
        if not value or not value.isprintable() or len(value)>limit:
            raise HTTPException(400,f"請填寫{label}，最多 {limit} 字。")
        profile[field] = value
    if "username" in data and data["username"].strip().lower() != profile["email"].lower():
        raise HTTPException(400,"現在使用 Email 當作帳號，請重新整理頁面後再申請。")
    phone = profile["phone"]
    if not re.fullmatch(r"[+0-9 #()分機xX.-]+",phone) or not 7 <= sum(c.isdigit() for c in phone) <= 20:
        raise HTTPException(400,"請填寫可聯絡的電話，可包含區碼與分機。")
    try:
        created = await run_in_threadpool(sessions.register,data["password"],profile)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from None
    if not created:
        raise HTTPException(409,"此 Email 無法使用，請更換信箱或聯絡管理者。")
    return {"status":"pending"}


@app.post("/api/login")
async def account_login(request: Incoming, response: Response, persistent: bool = False):
    data = await account_input(request,"login")
    try:
        account = await run_in_threadpool(sessions.authenticate, data["username"], data["password"],
                                          data.get("newPassword"))
    except PasswordChangeRequired:
        return {"changeRequired": True}
    except ValueError:
        account = None
    except PermissionError as exc:
        raise HTTPException(403,str(exc)) from None
    if not account:
        raise HTTPException(401,"帳號或密碼不正確。")
    owner,username = account
    try:
        value, expires = sessions.issue(persistent, persistent=persistent, owner=owner)
    except ValueError:
        raise HTTPException(403,"此帳號已停用。") from None
    if not forget_session(request):
        sessions.lookup(request.cookies.get(COOKIE), True, revoke=True)
    if persistent:
        set_device_cookie(response,value,COOKIE_SECONDS)
    else:
        clear_cookie(response)
    return {**session_info(persistent,expires),"tab":None if persistent else value,
            "owner":owner,"username":username}


@app.get("/api/accounts/pending")
def pending_accounts(request: Incoming):
    require_admin(request)
    return {"count":sessions.pending_count()}


@app.get("/api/accounts")
def accounts(request: Incoming):
    require_admin(request)
    return sessions.members()


def usage(owner):
    with storage.guard(owner):
        return storage.snapshot(recording_root(owner), sessions.quota(owner))


@app.get("/api/storage")
def my_storage(request: Incoming):
    return usage(auth(request))


@app.get("/api/storage/accounts")
def account_storage(request: Incoming):
    require_admin(request)
    ids = [ADMIN] + [m["id"] for m in sessions.members()]
    return {uid: {**usage(uid), "backup_enabled": sessions.backup_since(uid) is not None}
            for uid in ids}


class Limit(BaseModel):
    gb: int = Field(strict=True, ge=1, le=100000)


@app.put("/api/storage/accounts/{uid}")
def update_storage(uid: str, body: Limit, request: Incoming):
    require_admin(request)
    if not sessions.account_name(uid):
        raise HTTPException(404, "找不到帳號")
    with storage.guard(uid):
        sessions.set_quota(uid, body.gb)
        return usage(uid)


@app.post("/api/accounts/{uid}/{action}")
def review_account(uid:str, action:str, request: Incoming):
    require_admin(request)
    try:
        sessions.review(uid, action)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return {"ok":True}


@app.post("/api/session")
def sign_in(request: Incoming, response: Response, remember: bool = False, persistent: bool = False):
    throttle(request,"login")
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
    identity = sessions.identity(value, device)
    if not identity:
        return session_info(device, None)
    owner, username, expires = identity
    if device and expires == PERMANENT:
        # Browsers cap cookie lifetimes. Renew only an existing, valid device.
        set_device_cookie(response, value, COOKIE_SECONDS)
    return {**session_info(device, expires), "owner":owner, "username":username}


@app.delete("/api/session")
def sign_out(request: Incoming, response: Response):
    if forget_session(request):
        clear_cookie(response)
    return {"connected": False}


def folder(meeting, owner):
    if not re.fullmatch(r"[0-9a-f]{32}", meeting): raise HTTPException(400, "無效編號")
    d = recording_root(owner) / meeting
    if not d.is_dir(): raise HTTPException(404, "找不到錄音")
    return d

def read(d): return json.loads((d / "meeting.json").read_text(encoding="utf-8"))
def write(d, v):
    tmp = d / "meeting.tmp"
    tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "meeting.json")

@app.get("/login", include_in_schema=False)
@app.get("/register", include_in_schema=False)
@app.get("/admin", include_in_schema=False)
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
           plan: marks.Plan | None = None, match: bool = False, provider: Literal["cloud", "local"] = "cloud",
           asr_model: str | None = Query(default=None, min_length=1, max_length=160)):
    owner = auth(request)
    native_id = request.headers.get("x-shengxu-recording", "")
    if native_id and not re.fullmatch(r"[0-9a-f]{32}", native_id):
        raise HTTPException(400, "原生錄音識別碼無效。")
    fingerprint = hashlib.sha256(json.dumps({"transcribe": transcribe, "summarize": summarize,
        "stream": stream, "match": match, "provider": provider, "asr_model": asr_model,
        "plan": plan.model_dump() if plan else None}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def existing_native():
        d = recording_root(owner) / native_id
        if not d.exists():
            return None
        if (d / "meeting.json").is_file():
            previous = read(d)
            if previous.get("native_creation") == fingerprint:
                return previous
        raise HTTPException(409, "此錄音識別碼已有不同設定，請保留原音並核對。")

    if native_id:
        with lock:
            previous = existing_native()
            if previous is not None:
                return previous
    if summarize and not transcribe:
        raise HTTPException(400, "自動摘要需要同時啟用轉錄。")
    local = provider == "local"
    if local and transcribe:
        settings = local_models.settings(asr_model)
        if not settings["configured"]:
            raise HTTPException(503, settings["message"])
        if stream and settings.get("realtime") is False:
            raise HTTPException(503, "請先更新 Mac 地端工作站以使用即時逐字稿。")
        if summarize and not settings["summary"]:
            raise HTTPException(503, "地端摘要模型尚未就緒。")
    if not local and summarize and not gemini.configured():
        raise HTTPException(503, "智慧錄音尚未設定 Gemini，請聯絡管理者。")
    if not local and transcribe and not transcription.configured():
        raise HTTPException(503, "智慧錄音尚未設定 Deepgram，請聯絡管理者。")
    with storage.guard(owner):
        storage.require(recording_root(owner), sessions.quota(owner), 1)
    with lock:
        if native_id:
            previous = existing_native()
            if previous is not None:
                return previous
        d = recording_root(owner) / (native_id or uuid.uuid4().hex)
        d.mkdir(); (d / "parts").mkdir()
        m = {"id": d.name, "state": "recording", "parts": {}, "expected": None, "mime": "", "error": "",
             "source": "live", "created_at": time.time(), "auto_transcribe": transcribe,
             "auto_minutes": summarize, "stream": transcribe and stream, "model_provider": provider,
             "voice_match": match and transcribe and stream}
        if native_id:
            m["native_creation"] = fingerprint
        if local:
            m["asr_model"] = asr_model if asr_model is not None else local_models.asr_model()
        label = recording_names.request_label(request)
        if label:
            m["drive_label"] = label
        if plan:
            marks.set_plan(d, plan)
        write(d, m); return m


@app.put("/api/uploads/{key}")
async def import_recording(key: str, offset: int, size: int, request: Incoming, practice: bool = False):
    owner = auth(request)
    started_at = time.time()
    name = uploads.filename(request.headers.get("x-shengxu-filename", ""))
    data = await uploads.chunk(request, key, offset, size)
    def save_import():
        with storage.guard(owner):
            root = recording_root(owner)
            if not (root / key).exists():
                storage.require(root, sessions.quota(owner), size, upload=key)
            return uploads.save(root, key, name, offset, size, data, practice, started_at,
                                recording_names.request_label(request))

    try:
        received, created = await run_in_threadpool(save_import)
    except OSError:
        raise HTTPException(503, "伺服器無法儲存檔案，請確認剩餘空間再重試")
    if created and not practice:
        await run_in_threadpool(auto_backup, key, owner)
    return {"id": key, "received": received, "complete": received == size}


@app.post("/api/meetings/{meeting}/simulate", status_code=201)
def simulate(meeting: str, body: simulation.Options, request: Incoming):
    owner = auth(request)
    source = folder(meeting, owner)
    d = recording_root(owner) / uuid.uuid4().hex
    with lock:
        meta, seed = simulation.prepare(source, read(source), d, body)
        if body.plan:
            marks.set_plan(d, body.plan)
        write(d, meta)
    if body.mode == "local":
        local_models.start(d)
    return {"meeting": meta, "seed": seed}


@app.get("/api/meetings/{meeting}/simulate/preparation")
def simulation_preparation(meeting: str, request: Incoming):
    d = folder(meeting, auth(request))
    meta = read(d)
    if meta.get("model_provider") != "local" or meta.get("source") != "simulation":
        raise HTTPException(409, "這不是地端模擬。")
    return local_models.preparation(d, include_seed=meta["state"] == "simulating")


@app.post("/api/meetings/{meeting}/simulate/progress")
def simulation_progress(meeting: str, body: simulation.Progress, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    with lock:
        return simulation.advance(d, read(d), body, write)


@app.get("/api/meetings")
def listing(request: Incoming):
    owner = auth(request)
    items = []
    since = sessions.backup_since(owner)
    for d in recording_root(owner).iterdir():
        if re.fullmatch("[0-9a-f]{32}", d.name) and (d / "meeting.json").is_file():
            m = read(d)
            speech = transcription.brief(d)
            if speech["status"] != "idle" or speech["marks_version"]:
                m["speech"] = speech
            if m["state"] == "complete":
                m["backup_allowed"] = eligible(m, since)
                # Queue state does not survive process restarts. Do not replay
                # any upload without the normal consent checks on retry.
                if m.get("drive", {}).get("status") == "uploading":
                    with lock:
                        if (owner, d.name) not in uploading:
                            latest = read(d).get("drive", {})
                            m["drive"] = ({"status": "interrupted"}
                                          if latest.get("status") == "uploading" else latest)
            items.append(m)
    return sorted(items, key=lambda m: (m.get("created_at", 0), m["id"]), reverse=True)

@app.get("/api/meetings/{meeting}")
def status(meeting: str, request: Incoming):
    owner = auth(request); return read(folder(meeting, owner))

@app.put("/api/meetings/{meeting}/parts/{index}")
async def part(meeting: str, index: int, request: Incoming, last: bool = False):
    owner = auth(request)
    if index < 0 or index > 10000: raise HTTPException(400, "無效片段")
    d = folder(meeting, owner)
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 100 * 1024 * 1024:
            raise HTTPException(400, "音檔過大")
        raw.extend(chunk)
    if not raw:
        raise HTTPException(400, "音檔空白")
    return await run_in_threadpool(save_part, d, owner, raw, index, last)


def save_part(d, owner, raw, index, last):
    digest = hashlib.sha256(raw).hexdigest()
    with storage.guard(owner), lock:
        m = read(d); key = str(index)
        if key in m["parts"]:
            if m["parts"][key]["sha256"] != digest: raise HTTPException(409, "相同片段編號的內容不一致")
            return {"ok": True, "sha256": digest}
        if m["state"] != "recording": raise HTTPException(409, "錄音已結束")
        storage.require(d.parent, sessions.quota(owner), len(raw))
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
    owner = auth(request); d = folder(meeting, owner)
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
    auto_backup(meeting, owner)
    return m

@app.get("/api/meetings/{meeting}/audio")
def audio(meeting: str, request: Incoming):
    owner = auth(request); d = folder(meeting, owner); m = read(d)
    if m["state"] != "complete": raise HTTPException(409, "尚未完成")
    return FileResponse(d / "recording.original", media_type=m["mime"] or "application/octet-stream",
                        filename=m.get("filename", "recording"))

# Only serve the timestamp of an existing turn, never a client-defined audio range.
_clip_slots = threading.BoundedSemaphore(2)


@app.get("/api/meetings/{meeting}/turn-audio/{ref}")
def turn_audio(meeting: str, ref: int, start: int, end: int, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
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
    owner = auth(request)
    return {"configured": transcription.configured(), "gemini": gemini.configured(), "native_recording": True,
            "voice_match":voice_model.configured(), "local": local_models.settings()}


@app.post("/api/local-models/warmup")
def local_model_warmup(request: Incoming,
                       asr_model: str | None = Query(default=None, min_length=1, max_length=160)):
    auth(request)
    ready = local_models.settings(asr_model)
    if not ready.get("realtime"):
        raise HTTPException(503, ready["message"])
    try:
        return local_models.prewarm(ready.get('asr_model') or local_models.asr_model())
    except (gemini.Problem, TimeoutError):
        raise HTTPException(503, "地端模型暖機未完成，請確認工作站或稍後重試。") from None


@app.get("/api/meetings/{meeting}/transcription")
def transcript(meeting: str, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    data = transcription.status(d)
    data["model_provider"] = local_models.provider(d)
    if data["model_provider"] == "local":
        data["asr_model"] = local_models.asr_model(d)
    data["marks"] = marks.read(d)
    data.update(speakers.project(data, data["marks"]))
    data.update(speaker_names.resolve(speaker_names.read(d),data,data["marks"]))
    data["meeting_state"] = read(d)["state"]
    data["minutes"] = minutes.status(d, data)
    return data


_material_slots = asyncio.Semaphore(2)


def _extract_document(raw, kind):
    # No client-supplied paths, filenames, API keys or persistent uploads.
    env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","LANG") if k in os.environ}
    try:
        result = subprocess.run([sys.executable,"-I","-B",str(ROOT/"server"/"materials.py"),kind],
                                input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                env=env,timeout=18,check=True)
        return json.loads(result.stdout)
    except (OSError,subprocess.SubprocessError,ValueError):
        raise HTTPException(422,"無法擷取文字。請使用未加密的文字型 PDF、DOCX 或 PPTX，或直接貼上文字。") from None


@app.post("/api/meeting-materials")
async def import_material(request: Incoming, kind: str):
    auth(request)
    if kind not in ("pdf","docx","pptx"):
        raise HTTPException(400,"僅支援 PDF、DOCX 或 PPTX。")
    if _material_slots.locked():
        raise HTTPException(429,"正在處理其他文件，請稍後再試。")
    async with _material_slots:
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>15*1024*1024:
                raise HTTPException(413,"每份文件上限 15 MB。")
            raw.extend(chunk)
        return await run_in_threadpool(_extract_document,bytes(raw),kind)


@app.post("/api/meetings/{meeting}/proofread")
def proofread_meeting(meeting: str, request: Incoming, version: int, final: bool):
    d = folder(meeting,auth(request))
    if local_models.provider(d) == "local":
        raise HTTPException(409, "地端模擬請使用人工文字校正。")
    data = marks.read(d)
    speech = transcription.status(d)
    if data["version"] != version or bool(speech.get("final")) != final:
        raise HTTPException(409,"逐字稿或會議資料已變更，請重新讀取後再試。")
    plan = data.get("plan",{})
    reference = {k:plan[k] for k in ("reference_text","reference_terms") if plan.get(k)}
    if not reference or not speech.get("turns"):
        raise HTTPException(409,"請先儲存參考文字或術語，並等候逐字稿。")
    try:
        return gemini.proofread(speech["turns"],reference)
    except gemini.Problem as exc:
        raise HTTPException(502,str(exc)) from exc


@app.put("/api/meetings/{meeting}/meeting-note")
def save_meeting_note(meeting: str, note: marks.MeetingNote, request: Incoming):
    d = folder(meeting, auth(request))
    try:
        return marks.set_meeting_note(d, note)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.put("/api/meetings/{meeting}/speaker-plan")
async def speaker_plan(meeting: str, plan: marks.Plan, version: int, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    try:
        saved = await run_in_threadpool(marks.set_plan, d, plan, version)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    live.plan_changed(d)
    return saved


@app.post("/api/meetings/{meeting}/speaker-edits")
def speaker_edit(meeting: str, edit: speakers.Edit, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    try:
        speech = transcription.status(d)
        data = speakers.apply(d, speech, edit)
        return {"marks":data, **speakers.project(speech,data)}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/meetings/{meeting}/speaker-suggestions")
def speaker_suggestions(meeting: str, body: speakers.Request, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    if local_models.provider(d) == "local":
        raise HTTPException(409, "地端模擬請回聽後手動指定講者。")
    try:
        return speakers.suggest(transcription.status(d), marks.read(d), body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except gemini.Problem as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/meetings/{meeting}/transcription", status_code=202)
def start_transcription(meeting: str, request: Incoming, summarize: bool = False):
    owner = auth(request)
    d = folder(meeting, owner)
    local = local_models.provider(d) == "local"
    if local and read(d).get("mode") == "local":
        raise HTTPException(409, "地端模擬使用獨立準備的逐字稿，請重新建立模擬來重試。")
    if local:
        settings = local_models.settings(local_models.asr_model(d))
        if not settings["configured"] or (summarize and not settings["summary"]):
            raise HTTPException(503, "地端轉錄或摘要模型尚未就緒。")
    if not local and summarize and not gemini.configured():
        raise HTTPException(503, "尚未設定 Gemini 金鑰")
    if not local and not transcription.configured():
        raise HTTPException(503, "尚未設定 Deepgram 金鑰")
    with lock:
        m = read(d)
        if m["state"] != "complete":
            raise HTTPException(409, "請先完成錄音或檔案上傳")
        if m.get("mode") == "replay":
            raise HTTPException(409, "省額度重播不呼叫 Deepgram。")
        transcription.enqueue(d, {**m, "auto_minutes": summarize}, retry=True)
    return transcription.brief(d)


class MinutesRequest(BaseModel):
    token: str = Field(default="", max_length=64)
    reason: str = Field(default="", max_length=160)


class Approval(BaseModel):
    token: str = Field(min_length=64, max_length=64)
    number: int = Field(ge=1)


class MinutesEdit(Approval):
    reason: str = Field(default="", max_length=160, pattern=r"^[^\r\n]*$")
    notes: minutes.EditedNotes


@app.post("/api/meetings/{meeting}/minutes/edit", status_code=201)
def edit_minutes(meeting: str, body: MinutesEdit, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    try:
        return minutes.manual(d, sessions.account_name(owner) or owner, body.token, body.reason, edit=body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/meetings/{meeting}/minutes")
def minutes_status(meeting: str, request: Incoming):
    d = folder(meeting, auth(request))
    return minutes.status(d, transcription.status(d))


@app.get("/api/meetings/{meeting}/minutes/versions/{number}")
def minutes_version(meeting: str, number: int, request: Incoming):
    d = folder(meeting, auth(request))
    try:
        return minutes.get_version(d, number)
    except ValueError as exc:
        raise HTTPException(404, "找不到這個版本。") from exc


@app.post("/api/meetings/{meeting}/minutes/approve")
def approve_minutes(meeting: str, body: Approval, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    try:
        return minutes.manual(d, sessions.account_name(owner) or owner, body.token, approve=body.number)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/meetings/{meeting}/minutes", status_code=202)
def request_minutes(meeting: str, request: Incoming, body: MinutesRequest | None = None):
    owner = auth(request)
    d = folder(meeting, owner)
    if local_models.provider(d) == "local":
        if not local_models.settings()["summary"]:
            raise HTTPException(503, "地端摘要模型尚未就緒。")
    elif not gemini.configured():
        raise HTTPException(503, "尚未設定 Gemini 金鑰")
    body = body or MinutesRequest()
    try:
        return minutes.manual(d, sessions.account_name(owner) or owner, body.token, body.reason)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/meetings/{meeting}/marks")
def add_mark(meeting: str, mark: marks.Mark, request: Incoming):
    owner = auth(request)
    try:
        return marks.change(folder(meeting, owner), mark.id, mark)
    except ValueError as exc:
        raise HTTPException(400, "請確認標記內容或數量") from exc


@app.delete("/api/meetings/{meeting}/marks/{key}")
def remove_mark(meeting: str, key: str, request: Incoming):
    owner = auth(request)
    return marks.change(folder(meeting, owner), key)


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
        identity = sessions.identity(token, device)
        if not identity:
            await ws.close(code=1008)
            return
        d = folder(meeting, identity[0])

        def authorized():
            m = read(d)
            return (m.get("voice_match") and m["state"] in ("recording","simulating")
                    and sessions.lookup(token,device) is not None)

        if not authorized():
            await ws.close(code=1008)
            return
        local = local_models.provider(d) == "local"
        if local:
            ready = await asyncio.to_thread(local_models.settings, local_models.asr_model(d))
            available = ready.get("configured") and ready.get("realtime")
        else:
            available = await asyncio.to_thread(voice_model.configured)
        if not available or not authorized():
            await ws.close(code=1008)
            return
        await voice_match.serve(ws,d,read(d).get("source")=="simulation",authorized,local=local)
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
        identity = sessions.identity(token, device)
        if not identity:
            await ws.close(code=1008)
            return
        d = folder(meeting, identity[0])
        local = local_models.provider(d) == "local"
        ready = await asyncio.to_thread(local_models.settings, local_models.asr_model(d)) if local else {"configured": transcription.configured()}
        if not ready["configured"]:
            await ws.close(code=1008)
            return
        if local and ready.get("realtime") is False:
            await ws.close(code=1008)
            return

        def allowed():
            m = read(d)
            return (m.get("stream") and m.get("auto_transcribe") and m["state"] in ("recording", "simulating")
                    and sessions.lookup(token, device) is not None)

        with lock:
            claimed = allowed() and transcription.claim_stream(d)
        if not claimed:
            await ws.close(code=1008)
            return
        relay = local_live.relay if local else live.relay
        playback = simulation.feed if read(d).get("source") == "simulation" else None
        await relay(ws, d, allowed, playback=playback)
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
    owner = auth(request)
    try:
        return speaker_names.save(folder(meeting, owner),body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.put("/api/meetings/{meeting}/speakers")
def save_speaker_names(meeting: str, names: dict[str, str], request: Incoming):
    owner = auth(request)
    try:
        return transcription.rename(folder(meeting, owner), names)
    except transcription.Problem as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/meetings/{meeting}/summary", include_in_schema=False)
def retired_local_summary(meeting: str, request: Incoming):
    # Old tabs promised local processing. Never forward that text to Google.
    owner = auth(request)
    raise HTTPException(410, "本機整理已停用。請先複製保留編輯內容，再重新整理頁面，選用 Gemini 摘要。")


class BackupChoice(BaseModel):
    enabled: bool = Field(strict=True)
    acknowledge_admin_access: bool = Field(default=False, strict=True)


@app.get("/api/backup-choice")
def backup_choice(request: Incoming):
    owner = auth(request)
    return {"enabled": sessions.backup_since(owner) is not None}


@app.put("/api/backup-choice")
def change_backup(body: BackupChoice, request: Incoming):
    owner = auth(request)
    if owner == ADMIN:
        raise HTTPException(403, "管理帳號請使用 Google Drive 授權設定。")
    if body.enabled and not body.acknowledge_admin_access:
        raise HTTPException(400, "請先確認管理者可查看所有備份音檔。")
    sessions.set_backup(owner, body.enabled)
    return {"enabled": sessions.backup_since(owner) is not None}


def eligible(m, since):
    if since is None or m.get("practice") or m.get("source") == "simulation":
        return False
    return since == 0 or m.get("upload_started", m.get("created_at", 0)) >= since


def auto_backup(meeting, owner):
    if eligible(read(folder(meeting, owner)), sessions.backup_since(owner)):
        queue_drive_upload(meeting, owner)


def queue_drive_upload(meeting, owner):
    d = folder(meeting, owner)
    task = (owner, meeting)
    with lock:
        m = read(d)
        if not eligible(m, sessions.backup_since(owner)) or m["state"] != "complete" or m.get("drive", {}).get("status") == "uploaded" or task in uploading:
            return
        try:
            connected = drive.status()["connected"]
        except (ValueError, OSError):
            connected = False
        if not connected:
            m["drive"] = {"status": "not_connected"}
            write(d, m)
            return
        m["drive"] = {"status": "uploading"}
        write(d, m)
        uploading.add(task)

    def run():
        try:
            username = sessions.account_name(owner)
            current = read(d)
            # Re-check after waiting for previous uploads. A withdrawal cancels queued work.
            if not username or not eligible(current, sessions.backup_since(owner)):
                result = {"status": "skipped"}
            else:
                # Do not send a member's email address as a Drive folder name.
                if "@" in username:
                    username = f"member-{owner[:12]}"
                info = drive.upload(meeting, d / "recording.original", current.get("mime", ""),
                                    owner=owner, username=username, created_at=current.get("created_at"),
                                    source=current.get("source", "live"), label=current.get("drive_label", ""))
                result = {"status": "uploaded"}
                if info.get("name"):
                    result["name"] = info["name"]
                if owner == ADMIN:
                    result.update(file_id=info["id"], url=info.get("webViewLink"))
        except PermissionError:
            result = {"status": "failed", "message": "備份資料夾權限異常，請聯絡管理者。"}
        except Exception:
            # Avoid logging credentials or remote request details.
            result = {"status": "failed", "message": "上傳失敗，請確認 Google 授權與網路後重試"}
        with lock:
            uploading.discard(task)
            m = read(d)
            m["drive"] = result
            write(d, m)
    backup_worker.submit(run)


@app.get("/api/drive/status")
def drive_status(request: Incoming):
    require_admin(request)
    return drive.status()


@app.post("/api/drive/connect")
def drive_connect(request: Incoming):
    require_admin(request)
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
            f'<p>{message}</p><a href="/admin">返回聲緒管理後台</a>',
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
    return result("Google Drive 已連接。返回管理後台即可查看已連接的帳號。", 200)


@app.post("/api/meetings/{meeting}/drive-upload")
def drive_retry(meeting: str, request: Incoming):
    owner = auth(request)
    d = folder(meeting, owner)
    if not eligible(read(d), sessions.backup_since(owner)):
        raise HTTPException(403, "此錄音不在自動備份同意範圍，無法補傳。")
    if not drive.status()["connected"]:
        raise HTTPException(409, "請聯絡管理者確認 Google Drive 連線。")
    if read(d)["state"] != "complete":
        raise HTTPException(409, "請先完成音檔合併")
    queue_drive_upload(meeting, owner)
    return read(d)
