"""Single-process background transcription. No implicit resubmission of old meetings."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode

import requests

from server.audio_slice import RATE
from server import minutes, segments, marks, materials


class Problem(Exception):
    """A safe message for the owner, never a provider body or request header."""


class Incomplete(Problem):
    """A partial container may need the next data blob before decoding."""


def configured():
    return bool(os.getenv("DEEPGRAM_API_KEY", "").strip())


def meeting_keyterms(directory):
    plan = marks.read(directory).get("plan") or {}
    return materials.keyterms(plan.get("reference_terms", ""))


def deepgram(path, terms=()):
    key = os.getenv("DEEPGRAM_API_KEY", "").strip()
    if not key:
        raise Problem("尚未設定 Deepgram 金鑰。")
    params = dict(model="nova-3", language="zh-TW", smart_format="true",
                  utterances="true", diarize_model="v2", mip_opt_out="true", redact_usage="true")
    if terms:
        params["keyterm"] = terms
    url = "https://api.deepgram.com/v1/listen?" + urlencode(params, doseq=True)
    with path.open("rb") as audio, requests.post(
        url, data=audio, allow_redirects=False, timeout=(15, 620),
        headers={"Content-Type": "audio/flac", "Authorization": "Token " + key},
    ) as response:
        # Retry once without hints only for explicit rejections, never on
        # timeouts or an ambiguous response to a potentially billable request.
        if terms and (response.status_code == 414 or
                      (response.status_code == 400 and "keyterm" in response.text.lower())):
            return deepgram(path)
        if response.status_code != 200:
            reason = {401: "金鑰無效或已到期", 402: "可用額度不足", 403: "權限不足",
                      429: "請求太頻繁", 400: "音訊或參數不被接受", 504: "處理逾時"}
            raise Problem("Deepgram " + reason.get(response.status_code, "轉錄失敗") +
                          f"（HTTP {response.status_code}）。")
        result = response.json()["results"]
    turns = result.get("utterances") or []
    if not turns:
        text = result["channels"][0]["alternatives"][0]["transcript"]
        if text.strip():
            turns = [{"transcript": text, "start": 0}]
    return segments.batch_turns(turns)


def transcribe(directory, count, skip):
    from server import local_models, worker_queue
    local = local_models.provider(directory) == "local"
    with tempfile.TemporaryDirectory(dir=directory, prefix=".speech-") as temp:
        path = Path(temp) / ("audio.wav" if local else "audio.flac")
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG") if k in os.environ}
        result = subprocess.run(
            [sys.executable, "-m", "server.audio_slice", str(directory), str(count), str(skip), str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300, env=env,
        )
        if result.returncode:
            if count:
                raise Incomplete("片段暫時無法解碼，收到下一段或結束錄音後會再處理。")
            raise Problem("無法解碼完整音檔，請檢查錄音格式及長度（上限 8 小時）。")
        if local:
            turns = (worker_queue.dispatch(directory, "transcribe", {"asr_model": local_models.asr_model(directory)}, audio=path)
                     if worker_queue.enabled() else local_models._infer(directory, path))
            return int(result.stdout), local_models._traditional(turns)
        terms = meeting_keyterms(directory)
        return int(result.stdout), deepgram(path, terms) if terms else deepgram(path)


def load(d):
    file = d / "speech.json"
    if file.exists():
        return json.loads(file.read_text(encoding="utf-8"))
    return {"status": "idle", "turns": [], "samples": 0, "names": {}, "final": False}


def save(d, data):
    tmp = d / "speech.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(d / "speech.json")


# A single worker bounds memory/CPU for long recordings on Coolify. Coalesce
# uploads while busy, but always run a pending final pass after the preview.
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech")
_local_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-speech")
_guard = threading.Lock()
_pending = {}
_active = set()
_streams = set()


def claim_stream(d):
    with _guard:
        if d in _streams or d in _active or load(d)["turns"]:
            return False
        _streams.add(d)
        return True


def release_stream(d):
    with _guard:
        _streams.discard(d)


def commit_stream(d, turns):
    with _guard:
        if d not in _streams or d in _active:
            return None
        state = load(d)
        if state["final"]:
            return None
        state["turns"].extend(turns)
        state.update(status="preview", updated=time.time(),
                     samples=round(turns[-1]["end"] * RATE), message="")
        save(d, state)
        return len(state["turns"]), state["updated"]


def label_stream(d, spans):
    """Resolve only unknown live labels; keep text, times and manual marks."""
    from server.local_speakers import match_span
    with _guard:
        if d not in _streams or d in _active:
            return None
        state = load(d)
        if state["final"]:
            return None
        changed = False
        for row in state["turns"]:
            if row.get("speaker") is not None:
                continue
            key = match_span(row, spans)
            if key is not None:
                row["speaker"] = key
                changed = True
        if changed:
            state["updated"] = time.time()
            save(d, state)
            return state["updated"]


def replace_stream(d, start, end, turns, part):
    """Replace a provisional window by timestamp; marks retain their time anchors."""
    with _guard:
        if d not in _streams or d in _active:
            return None
        state = load(d)
        if state["final"]:
            return None
        replacement = [{**turn, "at": round(start + turn["at"], 3),
                        "end": round(min(end, start + turn["end"]), 3), "part": part} for turn in turns]
        replacement = [turn for turn in replacement if start <= turn["at"] < turn["end"] <= end]
        keep = [turn for turn in state["turns"] if turn.get("end", turn["at"]) <= start or turn["at"] >= end]
        state.update(turns=sorted(keep + replacement, key=lambda turn: turn["at"]),
                     status="preview", updated=time.time(), message="講者標籤為分段暫定，會後以整場校正為準。")
        save(d, state)
        return state["updated"]


def snapshot_replay(d, turns, names, final):
    with _guard:
        state = load(d)
        if final or len(turns) != len(state["turns"]):
            state.update(turns=turns, names=names, final=final, updated=time.time(),
                         status="complete" if final else "preview", message="")
            save(d, state)
        return state


def status(d):
    with _guard:
        data = load(d)
        if d in _active:
            data["status"] = "working"
        return data


@lru_cache(maxsize=1024)
def _brief_fields(d, stamp):
    # speech.json is replaced atomically. Keep only scalar list fields, never
    # transcript text, speaker names, marks, or the live job state.
    data = load(d)
    return (data["status"], data.get("updated"), data.get("message", ""),
            bool(data["turns"]), data.get("final", False))


def brief(d):
    with _guard:
        try:
            stat = (d / "speech.json").stat()
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            stamp = None
        status_name, updated, message, has_text, final = _brief_fields(d, stamp)
        if d in _active:
            status_name = "working"
    feedback = marks.read(d)
    summary = minutes.status(d, {"turns": has_text, "final": final}, brief=True)
    return {"status": status_name, "updated": updated, "message": message, "has_text": has_text,
            "marks_version": feedback["version"], "topic": feedback.get("plan", {}).get("topic", ""),
            "minutes": summary}


def rename(d, names):
    with _guard:
        data = load(d)
        if not data["final"]:
            raise Problem("請等整場轉錄完成後再命名。")
        ids = {str(t["speaker"]) for t in data["turns"] if t["speaker"] is not None}
        if not names.keys() <= ids or any(len(n) > 40 or not n.isprintable() for n in names.values()):
            raise Problem("請確認發言者編號，姓名最多 40 個字。")
        data["names"] = {k: n.strip() for k, n in names.items() if n.strip()}
        save(d, data)
        return data


def enqueue(d, meeting, *, retry=False):
    if not retry and not meeting.get("auto_transcribe"):
        return
    count = 0
    if meeting["state"] != "complete":
        while str(count) in meeting["parts"]:
            count += 1
        if not count:
            return
    # Local recording reserves the worker for recognition until the full
    # transcript is ready, even when streaming falls back to batch chunks.
    summarize = bool(meeting.get("auto_minutes")) and not (count and meeting.get("model_provider") == "local")
    with _guard:
        data = load(d)
        if count and d in _streams:
            # The same audio must not also go through the batch preview API.
            from server import local_models
            if summarize and data["turns"] and local_models.provider(d) != "local":
                minutes.enqueue(d, data)
            return
        if not count:
            _streams.discard(d)
        if data["final"] or (count and data.get("parts", 0) >= count):
            return
        if d in _active:
            pending, _ = _pending[d]
            if pending and (not count or count > pending):
                _pending[d] = (count, summarize)
            return
        if data["status"] == "failed" and not retry and (count or data.get("failed_final")):
            return
        _active.add(d)
        _pending[d] = (count, summarize)
        from server import local_models
        (_local_pool if local_models.provider(d) == "local" else _pool).submit(_worker, d)


def _worker(d):
    try:
        while True:
            with _guard:
                count, summarize = _pending[d]
                data = load(d)
            skip = data["samples"] if count else 0
            try:
                end, turns = transcribe(d, count, skip)
                from server import local_models
                if not count and local_models.provider(d) == "local":
                    from server.local_speakers import reconcile
                    turns = reconcile(data["turns"], turns)
                for turn in turns:
                    turn["at"] = round(turn["at"] + skip / RATE, 2)
                    if "end" in turn:
                        turn["end"] = round(turn["end"] + skip / RATE, 3)
                    if count:
                        # Labels in different requests do not identify the same person.
                        turn["part"] = count
                data.update(status="preview" if count else "complete", samples=end, parts=count,
                            turns=data["turns"] + turns if count else turns,
                            final=not count, message="", failed_final=False)
            except Exception as exc:
                message = str(exc) if isinstance(exc, Problem) else "轉錄中斷，請檢查網路或服務狀態後重試。"
                waiting = isinstance(exc, Incomplete)
                data.update(status="waiting" if waiting else "failed", message=message, failed_final=not count)
            with _guard:
                data["updated"] = time.time()
                save(d, data)
                pending, _ = _pending[d]
                if summarize and data["status"] in ("complete", "preview") and pending == count:
                    minutes.enqueue(d, data)
                if pending == count or (pending and data["status"] == "failed"):
                    _pending.pop(d)
                    _active.remove(d)
                    return
    except Exception:
        with _guard:
            _pending.pop(d, None)
            _active.discard(d)
        raise
