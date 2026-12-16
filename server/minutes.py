"""Isolated Gemini queue for one server process; do not block audio transcription."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

from server import gemini

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="minutes")
_lock = threading.Lock()
_jobs = {}


def _read(d):
    path = d / "minutes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _save(d, result):
    temp = d / "minutes.tmp"
    temp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    temp.replace(d / "minutes.json")


def status(d, speech, *, brief=False):
    with _lock:
        data = _read(d)
        # Preview references may no longer point to the same speech after a full pass.
        if data.get("final") != speech.get("final") or not speech.get("turns"):
            data = {}
        data.setdefault("status", "idle")
        if d in _jobs and _jobs[d]["final"] == speech.get("final"):
            data.update(status="working", message="")
        if brief:
            return {"status": data["status"], "updated": data.get("updated")}
        return data


def enqueue(d, speech):
    # Snapshot only the anonymous transcript. The speech worker builds new
    # lists for subsequent chunks rather than mutating existing turns.
    if not speech["turns"]:
        return
    job = {"final": speech["final"], "turns": speech["turns"]}
    with _lock:
        active = _jobs.get(d)
        if active:
            if not active["final"] and (job["final"] or len(job["turns"]) > len(active["turns"])):
                _jobs[d] = job
            return
        saved = _read(d)
        if saved.get("final") == job["final"] and saved.get("status") == "complete" and saved["count"] == len(job["turns"]):
            return
        _jobs[d] = job
        _pool.submit(_worker, d)


def _worker(d):
    try:
        while True:
            with _lock:
                job = _jobs[d]
                prior = _read(d) if not job["final"] else {}
            result = {"final": job["final"], "model": gemini.MODEL}
            try:
                notes = gemini.summarize(job["turns"], job["final"], prior)
                result.update(status="complete", count=len(job["turns"]), notes=notes)
            except Exception as exc:
                message = str(exc) if isinstance(exc, gemini.Problem) else "摘要暫時無法完成，請稍後重試。"
                result.update(status="failed", message=message)
                if prior.get("notes"):
                    result.update(notes=prior["notes"], count=prior["count"])
            with _lock:
                result["updated"] = time.time()
                _save(d, result)
                if _jobs[d] is job:
                    del _jobs[d]
                    return
    except Exception:
        with _lock:
            _jobs.pop(d, None)
        raise
