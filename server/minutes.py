"""Meeting notes queue with per-meeting cloud/local routing."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time

from pydantic import BaseModel, ConfigDict, Field

from server import gemini, marks, speakers, local_models, minute_history as history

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


def _latest(d):
    data = _read(d)
    if data.get("final") and data.get("notes") and not data.get("history"):
        history.archive(d, data, None, "舊版未記錄", "沿用既有會議紀錄")
        _save(d, data)
    return data


def _state(data, source, feedback, book):
    fingerprint = history.digest(source)
    stale = bool(data.get("notes")) and (
        data["sourceHash"] != fingerprint if data.get("sourceHash") else
        data.get("version", 0) != feedback["version"] or bool(book["revision"]))
    token = history.digest([fingerprint, data.get("updated"), len(data.get("history", []))])
    return {"stale": stale, "token": token, "checkedVersion": feedback["version"],
            "checkedAlias": book["revision"], "checkedAttendees": source["plan"].get("attendees")}


def status(d, speech, *, brief=False):
    from server import speaker_names
    with _lock:
        data = _latest(d) if speech.get("final") and not brief else _read(d)
        if data.get("final") != speech.get("final") or not speech.get("turns"):
            data = {}
        data.setdefault("status", "idle")
        if d in _jobs and _jobs[d]["final"] == speech.get("final"):
            data.update(status="working", message="")
        if brief:
            summary = {"status": data["status"], "updated": data.get("updated")}
            if data.get("history"):
                last = data["history"][-1]
                summary.update(number=last["number"], approved=bool(last.get("approvedAt")))
            return summary
        feedback = _feedback(d)
        if not speech.get("final"):
            data["stale"] = bool(data.get("notes") and data.get("version", 0) != feedback["version"])
            return data
        book = speaker_names.read(d)
        source = history.snapshot(speech, feedback, book)
        data.update(_state(data, source, feedback, book))
        if data["stale"]:
            old = history.version(d, data, len(data["history"]))
            data["changes"] = history.changes(old["source"], source)
        return data


def get_version(d, number):
    with _lock:
        data = _latest(d)
        entry = history.version(d, data, number)
        source = entry["source"]
        if source:
            source["voices"] = speakers.project({"final": True, "turns": source["turns"]}, source)["voices"]
            if number > 1:
                previous = history.version(d, data, number-1)
                entry["changes"] = history.changes(previous["source"], source)
        return entry


class EditedPoint(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, extra="forbid")
    text: str = Field(min_length=1, max_length=8000)
    original: int | None = Field(default=None, ge=0)


class EditedTask(EditedPoint):
    owner: str = Field(max_length=300)
    due: str = Field(max_length=300)


class EditedNotes(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, extra="forbid")
    overview: str = Field(min_length=1, max_length=24000)
    discussion: list[EditedPoint] = Field(max_length=200)
    decisions: list[EditedPoint] = Field(max_length=200)
    actions: list[EditedTask] = Field(max_length=200)
    followups: list[EditedPoint] = Field(max_length=200)
    questions: list[EditedPoint] = Field(max_length=200)


def _edited_notes(base, source, edit):
    # Only inherit evidence from the same archived item and unchanged source.
    same_source = base["source"] == source
    notes = edit.model_dump()
    if len(json.dumps(notes, ensure_ascii=False)) > 250000:
        raise ValueError("會議紀錄過長，請縮短後再儲存。")
    changed = notes["overview"] != base["notes"]["overview"]
    for key in ("discussion", "decisions", "actions", "followups", "questions"):
        old = base["notes"].get(key, [])
        rows = notes[key]
        used = set()
        changed |= len(rows) != len(old)
        for position, row in enumerate(rows):
            index = row.pop("original")
            original = None
            if index is not None:
                if index >= len(old) or index in used:
                    raise ValueError("原始項目與所選版本不符。")
                used.add(index)
                original = old[index]
            if key == "actions":
                row["owner"] = row["owner"] or "待確認"
                row["due"] = row["due"] or "待確認"
            unchanged = original is not None and all(original.get(k) == v for k, v in row.items())
            changed |= not unchanged or index != position
            if unchanged and same_source:
                rows[position] = original
            else:
                row["refs"] = []
    if not changed:
        raise ValueError("內容尚未修改，無需另存版本。")
    return notes


def manual(d, author, token, reason="", *, approve=None, edit=None):
    from server import speaker_names, transcription
    # Follow the speaker editor's lock order. Hold the input stable until the
    # exact revision shown to the reviewer has been approved or queued.
    with speaker_names._lock, transcription._guard, marks._guard, _lock:
        speech = transcription.load(d)
        if not speech.get("final") or not speech["turns"]:
            raise ValueError("請先完成整場逐字稿。")
        if d in _jobs:
            raise ValueError("會議紀錄正在處理，請稍候。")
        data = _latest(d)
        if not data.get("final"):
            data = {}
        feedback = _feedback(d)
        book = speaker_names.read(d)
        source = history.snapshot(speech, feedback, book)
        state = _state(data, source, feedback, book)
        versions = data.get("history", [])
        if (token or versions or approve is not None) and token != state["token"]:
            raise ValueError("會議內容或版本已變更，請重新核對。")
        if edit is not None:
            base = history.version(d, data, edit.number)
            notes = _edited_notes(base, source, edit.notes)
            reason = f"手動修訂第 {edit.number} 版" + (" · " + reason.strip() if reason.strip() else "")
            data = {"status": "complete", "final": True, "provider": "manual", "model": "人工編輯",
                    "updated": time.time(), "version": feedback["version"], "count": len(speech["turns"]),
                    "notes": notes, "history": versions}
            history.archive(d, data, source, author, reason)
            _save(d, data)
        elif approve is not None:
            if (not versions or approve != len(versions) or state["stale"]
                    or data["status"] != "complete" or versions[-1].get("approvedAt")):
                raise ValueError("目前無法定稿，請確認版本及逐字稿是否已更新。")
            data["updated"] = time.time()
            versions[-1].update(approvedAt=data["updated"], approvedBy=author)
            _save(d, data)
        else:
            reason = reason.strip()
            if versions and not state["stale"] and data["status"] != "failed":
                raise ValueError("此版本已是最新紀錄。")
            if versions and (not reason or not reason.isprintable()):
                raise ValueError("請填寫一行簡短的修訂原因。")
            _submit(d, {"turns": speech["turns"], "final": True, "source": source,
                        "author": author, "reason": reason if versions else "首次產生會議紀錄",
                        "feedback": feedback, "provider": local_models.provider(d)})
    return status(d, speech)


def _submit(d, job):
    _jobs[d] = job
    (_local_pool if job["provider"] == "local" else _pool).submit(_worker, d)


def enqueue(d, speech):
    from server import speaker_names
    if not speech["turns"]:
        return
    with _lock:
        saved = _latest(d)
        # Automatic jobs never supersede a version reviewed by a person.
        if saved.get("final") and saved.get("notes"):
            return
        feedback = _feedback(d)
        job = {"final": speech["final"], "turns": speech["turns"], "feedback": feedback,
               "provider": local_models.provider(d), "author": "系統", "reason": "首次自動產生會議紀錄"}
        if job["final"]:
            job["source"] = history.snapshot(speech, feedback, speaker_names.read(d))
        active = _jobs.get(d)
        if active:
            if not active["final"] and (job["final"] or len(job["turns"]) > len(active["turns"])
                                        or feedback["version"] > active["feedback"]["version"]):
                _jobs[d] = job
            return
        if (saved.get("final") == job["final"] and saved.get("status") == "complete"
                and saved["count"] == len(job["turns"]) and saved.get("version", 0) == feedback["version"]):
            return
        _submit(d, job)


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
                context = {}
                if not job["final"] and prior.get("notes") and prior.get("version", 0) == version:
                    context.update(notes=prior["notes"], count=prior["count"])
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
                if prior.get("notes"):
                    result = prior
                result.update(status="failed", message=message)
            with _lock:
                result["updated"] = time.time()
                if result["final"] and result["status"] == "complete":
                    result["history"] = prior.get("history", [])
                    history.archive(d, result, job["source"], job["author"], job["reason"])
                _save(d, result)
                if _jobs[d] is job:
                    del _jobs[d]
                    return
    except Exception:
        with _lock:
            _jobs.pop(d, None)
        raise
