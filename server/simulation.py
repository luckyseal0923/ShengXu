"""Separate practice runs. The source and its annotations are always read-only."""
import asyncio
import json
import math
import os
import subprocess
import sys
import time
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from server import gemini, minutes, transcription, marks, local_models
from server.audio_slice import RATE, MAX_SAMPLES


class Options(BaseModel):
    mode: Literal["stream", "replay", "local", "local_stream"]
    provider: Literal["cloud", "local"] = "cloud"
    summarize: bool = False
    voice_match: bool = False
    plan: marks.Plan | None = None
    asr_model: str | None = Field(default=None, min_length=1, max_length=160)


class Progress(BaseModel):
    position: float = Field(ge=0, le=86400, allow_inf_nan=False)
    action: Literal["progress", "finish", "stop"] = "progress"


def prepare(source, original, d, options):
    if original["state"] != "complete" or not (source / "recording.original").is_file():
        raise HTTPException(409, "請選擇已完成的錄音。")
    local = options.provider == "local"
    if local != (options.mode in ("local", "local_stream")):
        raise HTTPException(422, "模型與模擬方式不符，請重新選擇。")
    if local:
        settings = local_models.settings(options.asr_model)
        if not settings["configured"]:
            raise HTTPException(503, settings["message"])
        if options.mode == "local_stream" and settings.get("realtime") is False:
            raise HTTPException(503, "請先更新 Mac 地端工作站以使用即時逐字稿。")
        if options.summarize and not settings["summary"]:
            raise HTTPException(503, "地端摘要模型尚未就緒，請先取消自動摘要。")
    elif options.summarize and not gemini.configured():
        raise HTTPException(503, "未設定 Gemini，請先取消自動摘要。")
    streaming = options.mode in ("stream", "local_stream")
    if streaming and not local and not transcription.configured():
        raise HTTPException(503, "尚未設定 Deepgram。")
    seed = None
    if options.mode == "replay":
        speech = transcription.status(source)
        if not speech["final"] or not speech["turns"]:
            raise HTTPException(409, "省額度重播需要已有完整逐字稿的錄音。")
        from server import speaker_names
        labels = speaker_names.resolve(speaker_names.read(source),speech,marks.read(source))["aliases"]
        names = dict(speech.get("names", {}))
        names.update({k[1:]:v for k,v in labels.items() if k.startswith("d")})
        seed = {"turns": speech["turns"], "names": names}
    title = original.get("original_title") or original.get("filename") or "會議錄音"
    meeting = {"id": d.name, "source": "simulation", "mode": options.mode, "model_provider": options.provider, "origin": source.name,
               "original_title": title, "filename": "模擬 · " + title, "state": "simulating",
               "created_at": time.time(), "mime": original["mime"], "size": (source/"recording.original").stat().st_size,
               "parts": {}, "stream": streaming, "auto_transcribe": streaming, "voice_match": options.voice_match and (not local or options.mode == "local_stream"),
               "auto_minutes": options.summarize, "position": 0, "checkpoint": 0}
    if local:
        meeting["asr_model"] = options.asr_model if options.asr_model is not None else local_models.asr_model()
    d.mkdir()
    try:
        # Immutable recording, same data volume. Never create another Drive upload.
        os.link(source / "recording.original", d / "recording.original")
        if seed:
            (d / "seed.json").write_text(json.dumps(seed,ensure_ascii=False), encoding="utf8")
    except OSError as exc:
        (d / "recording.original").unlink(missing_ok=True)
        (d / "seed.json").unlink(missing_ok=True)
        d.rmdir()
        raise HTTPException(503, "無法建立獨立的模擬紀錄，請檢查伺服器儲存空間和硬連結支援。") from exc
    return meeting, seed


def advance(d, meeting, progress, write):
    """Called under the meeting lock. Only played content enters preview summaries."""
    if meeting["source"] != "simulation":
        raise HTTPException(409, "這不是模擬會議。")
    if meeting["state"] != "simulating":
        return meeting
    pos = max(progress.position, meeting["position"])
    meeting["position"] = pos
    finish = progress.action == "finish"
    closing = progress.action != "progress"
    local = meeting.get("model_provider") == "local"
    replay = meeting["mode"] in ("replay", "local")
    if replay:
        if not (d / "seed.json").is_file():
            if progress.action != "stop":
                raise HTTPException(409, "地端逐字稿尚未就緒，請等待準備完成。")
            meeting.update(state="stopped", ended_at=time.time())
            write(d, meeting)
            local_models.cancel(d)
            return meeting
        seed = json.loads((d / "seed.json").read_text("utf8"))
        turns = seed["turns"] if finish else [t for t in seed["turns"] if t.get("end", t["at"]) <= pos]
        state = transcription.snapshot_replay(d, turns, seed["names"], finish)
    else:
        state = transcription.status(d)
    if closing:
        meeting["state"] = "complete" if finish else "stopped"
        meeting["ended_at"] = time.time()
        transcription.release_stream(d)
    checkpoint = int(pos // 300)
    due = checkpoint > meeting["checkpoint"] and bool(state["turns"])
    if due:
        meeting["checkpoint"] = checkpoint
    write(d, meeting)
    if replay and closing:
        if local:
            local_models.cancel(d)
        else:
            (d / "seed.json").unlink(missing_ok=True)
    if finish and not replay:
        transcription.enqueue(d, meeting)
    elif meeting["auto_minutes"] and (finish or (due and not closing and meeting["mode"] != "local_stream")):
        minutes.enqueue(d, state)
    return meeting


async def feed(ws, upstream, d, authorized):
    """Send original PCM at the player's file time, never wall time or microphone input."""
    env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","LANG") if k in os.environ}
    proc = subprocess.Popen([sys.executable,"-m","server.sim_pcm",str(d)], stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=env)
    start = last_audio = time.monotonic()
    check_at = start
    sent = 0
    eof = False
    try:
        while True:
            msg = await asyncio.wait_for(ws.receive(), timeout=12)
            if msg["type"] == "websocket.disconnect":
                return
            raw = msg.get("text") or ""
            if raw == "stop":
                await upstream.send('{"type":"CloseStream"}')
                return
            now = time.monotonic()
            if not raw or len(raw) > 32 or now - start > 18 * 3600:
                raise ValueError()
            if now >= check_at:
                if not await asyncio.to_thread(authorized):
                    raise ValueError()
                check_at = now + 8
            position = float(raw)
            if not math.isfinite(position) or position < 0 or position > 2.1 * (now - start) + 4:
                raise ValueError()
            target = min(MAX_SAMPLES, round(position * RATE)) * 2
            if target - sent > RATE * 24 and not eof:
                raise ValueError()
            while sent < target and not eof:
                frame = await asyncio.wait_for(asyncio.to_thread(proc.stdout.read, min(8000,target-sent)),timeout=8)
                if not frame:
                    if await asyncio.to_thread(proc.wait, 3) != 0:
                        raise ValueError()
                    eof = True
                    break
                await upstream.send(frame)
                sent += len(frame)
                last_audio = time.monotonic()
            if now - last_audio >= 3:
                await upstream.send('{"type":"KeepAlive"}')
                last_audio = now
    finally:
        if proc.poll() is None:
            proc.kill()
        await asyncio.to_thread(proc.stdout.close)
        await asyncio.to_thread(proc.wait, 3)
