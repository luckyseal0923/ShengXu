"""LocalGate simulation preparation and grounded notes. Never falls back to cloud."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import wave

from server import gemini, worker_queue, localgate
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-simulation")
_guard = threading.Lock()
_active = set()
_cancelled = set()
_processes = {}
_warm_ready_at = {}
_prewarming = {}


class Problem(gemini.Problem):
    pass


def provider(d):
    path = d / "meeting.json"
    meta = json.loads(path.read_text("utf8")) if path.is_file() else {}
    return "local" if meta.get("model_provider") == "local" else "cloud"


def asr_model(directory=None):
    if directory is not None:
        path = directory / "meeting.json"
        if path.is_file():
            model = json.loads(path.read_text("utf8")).get("asr_model")
            if isinstance(model, str) and model:
                return model
    return os.getenv("SHENGXU_LOCAL_ASR_MODEL", "frozenlab/qwen3-asr:1.7b")


def summary_model():
    return os.getenv("SHENGXU_LOCAL_SUMMARY_MODEL", "qwen3:14b")


def settings(selected=None):
    selected = asr_model() if selected is None else selected
    if worker_queue.enabled():
        return worker_queue.readiness(selected, summary_model())
    names = localgate.catalog()
    choices = [{"id": name, **{field: info.get(field, [] if field == "use_cases" else "") for field in
        ("label", "description", "use_cases", "output_note")}} for name, info in sorted(names.items())
        if len(name) <= 160 and (info.get("kind") == "transcription" or ("kind" not in info and name == asr_model()))]
    diarization = localgate.PYANNOTE in names
    ready = diarization and selected in {row["id"] for row in choices}
    streaming_ready = bool(diarization and localgate.CAMPPLUS in names and
                     "resident_audio" in names[localgate.PYANNOTE].get("capabilities", []))
    streaming = ready and streaming_ready
    return {"configured": ready, "summary": summary_model() in names,
            "asr_models": choices, "diarization_ready": diarization, "streaming_ready": streaming_ready,
            "realtime": streaming, "stream_speakers": streaming,
            "sentence_stream": streaming,
            "adaptive_stream": streaming,
            "asr_model": selected, "summary_model": summary_model(),
            "message": "LocalGate 地端模型已就緒。" if streaming else
                       "地端文字模型已就緒，請更新 LocalGate 並確認即時講者模型權限。" if ready else
                       "LocalGate 地端模型尚未就緒，請確認模型授權、Mac 及 SSD 後重新讀取。"}


def _save(d, name, value):
    temp = d / (name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    temp.replace(d / name)


def preparation(d, *, include_seed=False):
    with _guard:
        path = d / "local-job.json"
        state = json.loads(path.read_text("utf8")) if path.is_file() else {"status": "idle"}
        if state["status"] == "working" and d not in _active:
            state = {"status": "failed", "message": "地端準備已中斷，請重新建立模擬。"}
        seed = d / "seed.json"
        if include_seed and state["status"] == "complete" and seed.is_file():
            state["seed"] = json.loads(seed.read_text("utf8"))
        return state


def start(d):
    with _guard:
        if d in _active:
            return
        _active.add(d)
        _save(d, "local-job.json", {"status": "working", "message": "正在以地端模型辨識完整音檔及區分講者…"})
        _pool.submit(_prepare, d)


def cancel(d):
    if worker_queue.enabled():
        worker_queue.cancel(d)
    with _guard:
        if d in _active:
            _cancelled.add(d)
            _save(d, "local-job.json", {"status":"cancelled", "message":"地端模擬已取消。"})
        for proc in _processes.get(d, set()).copy():
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
        (d / "seed.json").unlink(missing_ok=True)


def _run(d, args, env, timeout, *, cancelled=None):
    with _guard:
        if d in _cancelled:
            raise Problem("地端模擬已取消。")
        proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        _processes.setdefault(d, set()).add(proc)
    try:
        deadline = time.monotonic() + timeout
        while True:
            if cancelled and cancelled():
                raise Problem("即時轉錄已停止。")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(args, timeout)
            try:
                output, _ = proc.communicate(timeout=min(1, remaining) if cancelled else remaining)
                break
            except subprocess.TimeoutExpired:
                if not cancelled:
                    raise
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, args)
        return output
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
        with _guard:
            _processes.get(d, set()).discard(proc)
            if not _processes.get(d):
                _processes.pop(d, None)


def _traditional(turns):
    from opencc import OpenCC
    converter = OpenCC("s2tw")
    for turn in turns:
        turn["text"] = converter.convert(turn["text"])
    return turns


def _infer(d, audio, *, cancelled=None):
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "TEMP", "TMP") if k in os.environ}
    env.update({key: os.environ[key] for key in ("SHENGXU_LOCALGATE_URL", "SHENGXU_LOCALGATE_KEY") if key in os.environ})
    args = [sys.executable, "-m", "server.local_runner", str(audio), asr_model(d)]
    options = {"cancelled": cancelled} if cancelled else {}
    return _traditional(json.loads(_run(d, args, env, 28800, **options)))


def live_chunk(d, pcm, *, speakers=False, cancelled=None):
    """Text first; bounded speaker windows later. Audio never falls back to cloud."""
    if not pcm or len(pcm) % 2 or len(pcm) > 30 * 32000:
        raise Problem("即時音訊片段無效。")
    with tempfile.TemporaryDirectory(dir=d, prefix=".local-live-") as temp:
        audio = Path(temp) / "audio.wav"
        with wave.open(str(audio), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "NONE"))
            output.writeframes(pcm)
        if worker_queue.enabled():
            result = worker_queue.dispatch(d, "transcribe" if speakers else "recognize", {"asr_model": asr_model(d)},
                audio=audio, priority=10 if speakers else 0, cancelled=cancelled)
            return _traditional(result) if speakers else _traditional([{"text": result["text"]}])[0]["text"]
        if speakers:
            return _infer(d, audio, cancelled=cancelled)
        from server.local_runner import recognize
        if cancelled and cancelled():
            raise Problem("即時轉錄已停止。")
        return _traditional([{"text": recognize(pcm, asr_model(d))}])[0]["text"]


def live_speakers(d, pcm, *, prefix=0., cancelled=None, recognition=True, known=None, anchors=None, shown=None):
    """One bounded window: text and voice evidence, using LocalGate only."""
    if (not pcm or len(pcm) % 2 or len(pcm) > 8 * 32000
            or not 0 <= prefix < len(pcm) / 32000):
        raise Problem("即時音訊片段無效。")
    if cancelled and cancelled():
        raise Problem("即時轉錄已停止。")
    with tempfile.TemporaryDirectory(dir=d, prefix=".local-live-") as temp:
        audio = Path(temp) / "audio.wav"
        audio.write_bytes(localgate.wav(pcm))
        if worker_queue.enabled():
            result = worker_queue.dispatch(d, "scan" if recognition == 'head' else "live" if recognition else "voices",
                                           {"asr_model": asr_model(d), "prefix": prefix, "known": known or [],
                                            "anchors": anchors or [], "shown": shown},
                                           audio=audio, priority=0, cancelled=cancelled)
        else:
            from server.local_runner import stream
            result = stream(audio, asr_model(d), prefix, recognition, known, anchors, shown)
        result["turns"] = _traditional(result["turns"])
        return result


def warmup(d, *, cancelled=None, model=None):
    model = asr_model(d) if model is None else model
    if worker_queue.enabled():
        return worker_queue.dispatch(d, "warmup", {"asr_model": model}, priority=-10, cancelled=cancelled)
    from concurrent.futures import ThreadPoolExecutor
    def warm(model):
        return localgate.call("POST", "/v1/audio/warmup", params={"model": model}, timeout=35)
    with ThreadPoolExecutor(max_workers=3) as pool:
        return {"ready": all(row.get("ready") for row in pool.map(warm, [model, localgate.PYANNOTE, localgate.CAMPPLUS]))}


def prewarm(model=None):
    """Deduplicated model-only warmup; it contains no meeting or audio data."""
    model = asr_model() if model is None else model
    with _guard:
        if model in _warm_ready_at and time.monotonic() - _warm_ready_at[model] < 90:
            return {"ready": True}
        if model not in _prewarming:
            _prewarming[model] = _pool.submit(warmup, None, model=model)
        pending = _prewarming[model]
    try:
        result = pending.result(timeout=60)
        if result != {"ready": True}:
            raise Problem("模型暖機未完成，請稍後重試。")
        with _guard:
            _warm_ready_at[model] = time.monotonic()
        return result
    finally:
        with _guard:
            if pending.done() and _prewarming.get(model) is pending:
                del _prewarming[model]


def signature(d, pcm, *, cancelled=None):
    """Confirm one completed, single-speaker utterance, at most eight seconds."""
    pcm = pcm[:8 * 32000]
    if worker_queue.enabled():
        with tempfile.TemporaryDirectory(dir=d, prefix=".local-voice-") as temp:
            path = Path(temp) / 'audio.wav'
            path.write_bytes(localgate.wav(pcm))
            return worker_queue.dispatch(d, 'signature', {}, audio=path, priority=1,
                                         cancelled=cancelled)['embedding']
    return localgate.audio('speaker-embeddings', localgate.CAMPPLUS, localgate.wav(pcm), minimum=.7).get('embedding')


def transcribe(d):
    if worker_queue.enabled():
        return worker_queue.dispatch(d, "transcribe", {"asr_model": asr_model(d)})
    # Decode without credentials; the cancellable client sends audio to LocalGate.
    with tempfile.TemporaryDirectory(dir=d, prefix=".local-audio-") as temp:
        audio = Path(temp) / "audio.wav"
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "TEMP", "TMP") if k in os.environ}
        try:
            _run(d, [sys.executable, "-m", "server.audio_slice", str(d), "0", "0", str(audio)], env, 300)
            return _infer(d, audio)
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            raise Problem("地端辨識未完成，請確認 LocalGate 模型權限、Mac 及 SSD 後重新建立模擬；音檔已保留。") from None


def _prepare(d):
    try:
        turns = transcribe(d)
        with _guard:
            if d in _cancelled or json.loads((d / "meeting.json").read_text("utf8"))["state"] != "simulating":
                return
            _save(d, "seed.json", {"turns": turns, "names": {}})
            _save(d, "local-job.json", {"status": "complete", "message": "地端逐字稿已就緒。"})
    except Exception as exc:
        with _guard:
            cancelled = d in _cancelled
            _save(d, "local-job.json", {"status": "cancelled" if cancelled else "failed", "message":
                "地端模擬已取消。" if cancelled else str(exc) if isinstance(exc, gemini.Problem) else
                "地端準備失敗，請重新建立模擬。"})
    finally:
        with _guard:
            _active.discard(d)
            _cancelled.discard(d)


def summarize(turns, final, previous=None, *, directory=None):
    source = json.dumps(gemini.summary_source(turns, final, previous or {}), ensure_ascii=False)
    schema = gemini.Notes.model_json_schema()
    messages = [{"role": "system", "content": gemini.INSTRUCTIONS}, {"role": "user", "content": source}]
    # Conservative byte bound leaves room for schema, template and 8K output.
    # Reject rather than silently let Ollama truncate meeting evidence.
    if len(json.dumps([messages, schema], ensure_ascii=False).encode("utf8")) > 22000:
        raise Problem("這份逐字稿超過目前地端摘要的長度上限，請改用較短的測試音檔；完整逐字稿已保留。")
    if worker_queue.enabled():
        if directory is None:
            raise Problem("地端摘要缺少會議位置。")
        return worker_queue.dispatch(directory, "summarize", {"turns": turns, "final": final,
            "previous": previous or {}, "summary_model": summary_model()})
    try:
        result = localgate.call("POST", "/v1/chat/completions", timeout=610, json={
            "model": summary_model(), "messages": messages, "stream": False,
            "response_format": {"type": "json_schema", "json_schema": {"name": "meeting_notes", "schema": schema}},
            "max_tokens": 8192, "temperature": 0.2})
        choice = result["choices"][0]
        if choice.get("finish_reason") == "length":
            raise Problem("地端摘要輸出未完成，請縮短測試音檔後重試。")
        return gemini.checked(choice["message"]["content"], turns)
    except Problem:
        raise
    except (gemini.Problem, ValueError, KeyError, TypeError, IndexError):
        raise Problem("地端摘要未完成，請確認 LocalGate 及摘要模型權限後重試；逐字稿已保留。") from None
