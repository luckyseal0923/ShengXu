"""Meeting notes queue with per-meeting cloud/local routing."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

from server import gemini, marks, speakers, local_models

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="minutes")
_local_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-minutes")
_lock = threading.Lock()
_jobs = {}


def _feedback(d):
    data = marks.read(d)
    data["version"] = data.get("summary_version", data["version"])
    return data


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
        data["stale"] = bool(data.get("notes") and data.get("version", 0) != _feedback(d)["version"])
        return data


def enqueue(d, speech):
    # Snapshot only the anonymous transcript. The speech worker builds new
    # lists for subsequent chunks rather than mutating existing turns.
    if not speech["turns"]:
        return
    with _lock:
        feedback = _feedback(d)
        job = {"final": speech["final"], "turns": speech["turns"], "feedback": feedback,
               "provider": local_models.provider(d)}
        active = _jobs.get(d)
        if active:
            if ((job["final"] and not active["final"]) or
                (job["final"] == active["final"] and
                 (len(job["turns"]) > len(active["turns"]) or
                  feedback["version"] > active["feedback"]["version"]))):
                _jobs[d] = job
            return
        saved = _read(d)
        if (saved.get("final") == job["final"] and saved.get("status") == "complete"
                and saved["count"] == len(job["turns"]) and saved.get("version", 0) == feedback["version"]):
            return
        _jobs[d] = job
        (_local_pool if job["provider"] == "local" else _pool).submit(_worker, d)


def _worker(d):
    try:
        while True:
            with _lock:
                job = _jobs[d]
                version = job["feedback"]["version"]
                prior = _read(d)
                if prior.get("final") != job["final"]:
                    prior = {}
            local = job["provider"] == "local"
            result = {"final": job["final"], "provider": job["provider"],
                      "model": local_models.summary_model() if local else gemini.MODEL}
            try:
                # A revised mark may refer to an older turn. Re-read the full source then.
                context = dict(prior) if prior.get("version", 0) == version else {}
                ordinary = [m for m in job["feedback"]["items"] if "edits" not in m]
                context["marks"] = marks.align(ordinary, job["turns"])
                context["meeting_context"] = marks.meeting_context(job["feedback"].get("plan", {}))
                context["meeting_note"] = job["feedback"].get("meeting_note", "")
                turns = speakers.for_minutes(job, job["feedback"])
                notes = (local_models.summarize(turns, job["final"], context, directory=d) if local else
                         gemini.summarize(turns, job["final"], context))
                result["version"] = version
                result.update(status="complete", count=len(job["turns"]), notes=notes)
            except Exception as exc:
                message = str(exc) if isinstance(exc, gemini.Problem) else "摘要暫時無法完成，請稍後重試。"
                result.update(status="failed", message=message)
                if prior.get("notes"):
                    result.update(notes=prior["notes"], count=prior["count"], version=prior.get("version", 0))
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
