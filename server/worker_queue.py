"""Authenticated outbound Mac worker queue. Only explicitly local jobs enter it."""
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import threading
import time
import uuid

from fastapi import HTTPException

from server import gemini

_lock = threading.RLock()
_changed = threading.Condition(_lock)
BOOT = uuid.uuid4().hex
PRESENCE = 45
LEASE = 75
ID = r"[0-9a-f]{32}"
_last_archive_clean = {}


def archive_root():
    path = root() / '.finished'
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def clean_archive(now):
    path = archive_root()
    if now - _last_archive_clean.get(path, 0) < 3600:
        return
    _last_archive_clean[path] = now
    for old in path.iterdir():
        if re.fullmatch(ID, old.name) and old.is_dir() and now - old.stat().st_mtime > 86400:
            shutil.rmtree(old)


def enabled():
    return os.getenv("SHENGXU_LOCAL_TRANSPORT", "direct") == "worker"


def data_root():
    return Path(os.getenv("SHENGXU_DATA", str(Path(__file__).resolve().parent.parent / "data"))).resolve()


def root():
    path = data_root() / ".worker-jobs"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _read(path, default=None):
    return json.loads(path.read_text("utf8")) if path.is_file() else default


def _write(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    temp.chmod(0o600)
    temp.replace(path)


def authorize(request):
    token = os.getenv("SHENGXU_WORKER_TOKEN", "")
    if not enabled() or len(token) < 32:
        raise HTTPException(503, "地端工作站尚未設定。")
    expected = ("Bearer " + token).encode()
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), expected):
        raise HTTPException(401, "工作站驗證失敗。")


def readiness(asr, summary):
    with _lock:
        info = _read(root() / "worker.json", {})
    online = len(os.getenv("SHENGXU_WORKER_TOKEN", "")) >= 32 and time.time() - info.get("seen", 0) < PRESENCE
    choices = info.get("asr_models", [])
    diarization = bool(info.get("diarization_ready")) if choices else bool(info.get("asr_ready"))
    has_asr = asr in {row["id"] for row in choices} if choices else bool(info.get("asr_ready") and info.get("asr_model") == asr)
    configured = bool(online and diarization and has_asr)
    notes = bool(online and info.get("summary_ready") and info.get("summary_model") == summary)
    streaming_ready = bool(info.get("streaming_ready")) if choices else bool(info.get("realtime") and info.get("stream_speakers") and info.get("sentence_stream"))
    streaming_ready = streaming_ready and bool(info.get("adaptive_stream"))
    streaming = bool(configured and streaming_ready)
    return {"configured": configured, "summary": notes, "transport": "worker", "online": online,
            "realtime": streaming, "stream_speakers": streaming,
            "sentence_stream": streaming,
            "adaptive_stream": streaming,
            "asr_models": choices if online else [], "diarization_ready": bool(online and diarization),
            "streaming_ready": bool(online and streaming_ready),
            "asr_model": asr, "summary_model": summary,
            "message": "Mac mini 地端模型已連線。" if streaming else
                       "請更新 Mac 工作站與 LocalGate，並確認即時講者模型權限。" if configured else
                       "Mac mini 已連線，請檢查 SSD、Ollama 與地端模型。" if online else
                       "Mac mini 地端工作站未連線，請確認主機、網路與外接 SSD。"}


def _job(key):
    if not re.fullmatch(ID, key):
        raise HTTPException(404, "找不到工作。")
    path = root() / key
    if not path.is_dir():
        path = archive_root() / key
    meta = _read(path / "job.json")
    if not meta:
        raise HTTPException(404, "找不到工作。")
    return path, meta


def _working(key, worker, lease):
    path, meta = _job(key)
    if (meta["boot"] != BOOT or meta["status"] != "working" or meta.get("worker") != worker
            or not hmac.compare_digest(meta.get("lease", ""), lease) or meta.get("until", 0) < time.time()):
        raise HTTPException(409, "工作已停止或租約已失效。")
    return path, meta


def heartbeat(info):
    now = time.time()
    with _lock:
        old = _read(root() / "worker.json", {})
        if old.get("worker") != info["worker"] and now - old.get("seen", 0) < PRESENCE:
            raise HTTPException(409, "另一個地端工作站已連線。")
        saved = {k: info[k] for k in ("worker", "asr_ready", "summary_ready", "asr_model", "summary_model")}
        saved["realtime"] = bool(info.get("realtime"))
        saved["stream_speakers"] = bool(info.get("stream_speakers"))
        saved["sentence_stream"] = bool(info.get("sentence_stream"))
        saved["adaptive_stream"] = bool(info.get("adaptive_stream"))
        saved["asr_models"] = info.get("asr_models", [])
        saved["diarization_ready"] = bool(info.get("diarization_ready"))
        saved["streaming_ready"] = bool(info.get("streaming_ready"))
        _write(root() / "worker.json", {**saved, "seen": now})
        active = True
        if info.get("job"):
            try:
                path, meta = _working(info["job"], info["worker"], info.get("lease", ""))
                meta["until"] = now + LEASE
                _write(path / "job.json", meta)
            except HTTPException:
                active = False
        return {"active": active}


def _terminal(path, meta, status, message=""):
    meta.update(status=status, message=message, updated=time.time())
    meta.pop("lease", None)
    _write(path / "job.json", meta)
    (path / "input.json").unlink(missing_ok=True)
    (path / "audio.original").unlink(missing_ok=True)
    if status != "complete":
        (path / "result.json").unlink(missing_ok=True)


def claim(worker, wait=0.):
    deadline = time.monotonic() + min(5., max(0., wait))
    with _changed:
        while True:
            job = _claim(worker)
            remaining = deadline - time.monotonic()
            if job or remaining <= 0:
                return job
            _changed.wait(remaining)


def _claim(worker):
    now = time.time()
    with _lock:
        presence = _read(root() / "worker.json", {})
        if presence.get("worker") != worker or now - presence.get("seen", 0) >= PRESENCE:
            raise HTTPException(409, "請先更新工作站狀態。")
        candidates = []
        for path in root().iterdir():
            if not re.fullmatch(ID, path.name) or not path.is_dir():
                continue
            meta = _read(path / "job.json", {})
            if meta.get("status") in ("queued", "working") and meta.get("boot") != BOOT:
                _terminal(path, meta, "failed", "正式站已重新啟動，請重試地端工作。")
            if meta.get("status") == "queued":
                candidates.append((meta.get("priority", 20), meta["created"], path, meta))
            elif meta.get("status") == "working" and meta.get("until", 0) >= now:
                return None
            elif meta.get("status") not in ("queued", "working") and now - meta.get("updated", now) > 86400:
                shutil.rmtree(path)
        if not candidates:
            clean_archive(now)
            return None
        _, _, path, meta = min(candidates, key=lambda row: row[:2])
        meta.update(status="working", worker=worker, lease=secrets.token_urlsafe(32), until=now + LEASE)
        _write(path / "job.json", meta)
        payload = _read(path / "input.json", {})
        if meta["kind"] in ("transcribe", "recognize", "live", "voices", "scan", "signature"):
            audio = path / "audio.original" if meta.get("audio") else _directory(meta) / "recording.original"
            payload["size"] = audio.stat().st_size
        return {"id": path.name, "kind": meta["kind"], "lease": meta["lease"], "payload": payload}


def _directory(meta):
    name = meta["directory"]
    if not re.fullmatch(rf"(?:\.members/{ID}/)?{ID}", name):
        raise HTTPException(409, "工作資料位置無效。")
    path = (data_root() / name).resolve()
    try:
        path.relative_to(data_root())
    except ValueError:
        raise HTTPException(409, "工作資料位置無效。") from None
    return path


def audio(key, worker, lease):
    with _lock:
        job, meta = _working(key, worker, lease)
        if meta["kind"] not in ("transcribe", "recognize", "live", "voices", "scan", "signature"):
            raise HTTPException(409, "這項工作沒有音檔。")
        path = job / "audio.original" if meta.get("audio") else _directory(meta) / "recording.original"
        if not path.is_file():
            raise HTTPException(410, "音檔已無法取得。")
        return path


def complete(key, worker, lease, result):
    with _lock:
        path, meta = _working(key, worker, lease)
        if meta["kind"] == "transcribe":
            result = validate_turns(result)
        elif meta["kind"] == "recognize":
            if (not isinstance(result, dict) or set(result) != {"text"}
                    or not isinstance(result["text"], str) or len(result["text"]) > 16000):
                raise HTTPException(422, "即時辨識文字格式無效。")
        elif meta["kind"] in ("live", "voices", "scan"):
            result = validate_live(result)
        elif meta["kind"] == "warmup":
            if not isinstance(result, dict) or result != {"ready": True}:
                raise HTTPException(422, "模型預備尚未完成。")
        elif meta["kind"] == "signature":
            import math
            v = result.get('embedding') if isinstance(result, dict) else None
            if (not isinstance(result, dict) or set(result) != {'embedding'} or v is not None and (
                    not isinstance(v, list) or not 2 <= len(v) <= 4096 or
                    any(type(x) is not float or not math.isfinite(x) for x in v))):
                raise HTTPException(422, "聲音特徵格式無效。")
        else:
            payload = _read(path / "input.json")
            try:
                result = gemini.checked(json.dumps(result, ensure_ascii=False), payload["turns"])
            except (ValueError, TypeError, gemini.Problem):
                raise HTTPException(422, "摘要格式或原文引用無效。") from None
        _write(path / "result.json", result)
        _terminal(path, meta, "complete")


def validate_turns(rows):
    from pydantic import BaseModel, ConfigDict, Field, ValidationError
    class Turn(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
        at: float = Field(ge=0, le=28800)
        end: float = Field(ge=0, le=28800)
        speaker: int | None = Field(ge=0, le=1000)
        text: str = Field(min_length=1, max_length=16000)
    try:
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ValueError()
        checked = [Turn.model_validate(row).model_dump() for row in rows]
        if any(row["end"] <= row["at"] for row in checked) or any(
                a["at"] > b["at"] for a, b in zip(checked, checked[1:])):
            raise ValueError()
        return checked
    except (ValueError, TypeError, ValidationError):
        raise HTTPException(422, "逐字稿格式或時間無效。") from None


def validate_live(value):
    from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
    class Voice(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
        speaker: int = Field(ge=0, lt=32)
        embedding: list[float] | None = Field(min_length=2, max_length=4096)
        seconds: float = Field(ge=0, le=8)
        spans: list[list[float]] = Field(min_length=1, max_length=128)

        @model_validator(mode="after")
        def bounds(self):
            if any(len(s) != 2 or not 0 <= s[0] < s[1] <= 8 for s in self.spans):
                raise ValueError("Invalid voice spans")
            return self
    class Result(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")
        turns: list = Field(max_length=128)
        voices: list[Voice] = Field(max_length=32)
        speaker_error: bool
    try:
        checked = Result.model_validate(value).model_dump()
        checked["turns"] = validate_turns(checked["turns"])
        ids = [v["speaker"] for v in checked["voices"]]
        if (len(ids) != len(set(ids)) or any(t["end"] > 8 or
                (t["speaker"] is not None and t["speaker"] not in ids) for t in checked["turns"])):
            raise ValueError()
        return checked
    except (ValueError, TypeError, ValidationError):
        raise HTTPException(422, "即時講者資料格式無效。") from None


def fail(key, worker, lease):
    with _lock:
        path, meta = _working(key, worker, lease)
        _terminal(path, meta, "failed", "Mac mini 地端模型處理失敗，請確認 SSD 與 Ollama 後重試；原始資料已保留。")


def cancel(directory):
    name = str(directory.resolve().relative_to(data_root()))
    with _lock:
        for path in root().iterdir():
            if not re.fullmatch(ID, path.name):
                continue
            meta = _read(path / "job.json", {})
            if meta.get("directory") == name and meta.get("status") in ("queued", "working"):
                _terminal(path, meta, "cancelled", "地端工作已取消。")


def dispatch(directory, kind, payload, *, audio=None, priority=20, cancelled=None):
    """Wait in the existing background pool; web requests continue normally."""
    name = str(directory.resolve().relative_to(data_root())) if directory is not None else ""
    with _lock:
        if directory is None and (kind != "warmup" or audio is not None):
            raise gemini.Problem("地端工作缺少會議位置。")
        meta = _read(directory / "meeting.json", {}) if directory is not None else {"model_provider": "local", "state": "complete"}
        if meta.get("model_provider") != "local":
            raise gemini.Problem("只有選擇地端模型的會議可交給 Mac mini。")
        if kind in ("transcribe", "recognize", "live", "voices", "scan", "warmup", "signature") and meta.get("state") not in ("simulating", "recording", "complete"):
            raise gemini.Problem("地端工作已停止。")
        if cancelled and cancelled():
            raise gemini.Problem("地端工作已停止。")
        key = uuid.uuid4().hex
        path = root() / key
        path.mkdir(mode=0o700)
        if audio is not None:
            shutil.copyfile(audio, path / "audio.original")
            (path / "audio.original").chmod(0o600)
        _write(path / "input.json", payload)
        meta = {"boot": BOOT, "kind": kind, "directory": name, "status": "queued", "created": time.time(),
                "audio": audio is not None, "priority": priority}
        _write(path / "job.json", meta)
        _changed.notify_all()
    try:
        while True:
            with _lock:
                meta = _read(path / "job.json")
                state = meta["status"]
                if state in ("queued", "working") and cancelled and cancelled():
                    _terminal(path, meta, "cancelled", "即時轉錄已停止。")
                    raise gemini.Problem("即時轉錄已停止。")
                if state == "complete":
                    result = _read(path / "result.json")
                    (path / "result.json").unlink(missing_ok=True)
                    return result
                if state in ("cancelled", "failed"):
                    raise gemini.Problem(meta["message"])
                now = time.time()
                presence = _read(root() / "worker.json", {})
                if ((state == "queued" and now - meta["created"] > 90 and now - presence.get("seen", 0) >= PRESENCE) or
                        (state == "working" and now > meta["until"]) or now - meta["created"] > 7500):
                    _terminal(path, meta, "failed", "Mac mini 連線中斷或工作逾時，請恢復連線後重試；原始資料已保留。")
                    raise gemini.Problem(meta["message"])
            time.sleep(.03 if kind in ("live", "voices", "scan", "recognize", "warmup", "signature") else .5)
    finally:
        with _lock:
            meta = _read(path / "job.json")
            if meta["status"] in ("queued", "working"):
                _terminal(path, meta, "failed", "地端工作已中斷，請重試。")
            # Keep terminal leases for late retries without scanning every
            # completed packet when the next live packet needs a worker.
            path.rename(archive_root() / key)
