"""Recorder feedback stays separate from immutable provider transcripts."""
import json
from threading import Lock
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator

_guard = Lock()
Tag = Literal["重點", "忽略", "略過", "待決議", "已決議", "待辦", "下次追蹤", "校正", "備註"]


class Plan(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    attendees: int | None = Field(default=None, ge=1, le=100000)
    topic: str = Field(default="", max_length=120)
    agenda: str = Field(default="", max_length=8000)
    previous_minutes: str = Field(default="", max_length=8000)
    reference_text: str = Field(default="", max_length=24000)
    reference_terms: str = Field(default="", max_length=1500)
    # Keep legacy inputs and the internal roles used for speaker corrections.
    expected: int | None = Field(default=None, ge=1, le=100000)
    roles: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def validate_plan(self):
        if not self.topic.isprintable() or any("\x00" in v for v in (
                self.agenda,self.previous_minutes,self.reference_text,self.reference_terms)):
            raise ValueError("請檢查會議主題與參考資料。")
        if (any(not r or len(r) > 40 or not r.isprintable() for r in self.roles)
                or len(set(self.roles)) != len(self.roles)
                or (self.expected and self.attendees and self.expected > self.attendees)):
            raise ValueError("請確認出席人數、預計發言人數和角色")
        return self


class MeetingNote(BaseModel):
    text: str = Field(max_length=8000, pattern=r"^[^\x00]*$")
    revision: int = Field(ge=0)


class Span(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    start: float = Field(ge=0, le=86400)
    end: float = Field(gt=0, le=86401)


class Mark(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    tag: Tag
    spans: list[Span] = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=600)

    @model_validator(mode="after")
    def valid(self):
        if self.tag == "略過":
            self.tag = "忽略"
        if any(s.end <= s.start or s.end - s.start > 600 for s in self.spans):
            raise ValueError("請確認標記時間")
        if self.tag in ("校正", "備註") and not self.note:
            raise ValueError("請填寫內容")
        if self.tag == "校正" and len(self.spans) != 1:
            raise ValueError("請逐段校正")
        return self


def read(d):
    path = d / "marks.json"
    data = json.loads(path.read_text("utf8")) if path.exists() else {"version": 0, "items": []}
    for item in data["items"]:
        if item.get("tag") == "略過":
            item["tag"] = "忽略"
    return data


def _write(d, data):
    tmp = d / "marks.tmp"
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
    tmp.replace(d / "marks.json")
    return data


def remember_check(d, check, version):
    # An unconfirmed hint must not invalidate an edit or trigger a summary.
    with _guard:
        data = read(d)
        if data["version"] != version:
            return False
        checks = data.setdefault("voice_checks", {})
        if len(checks) >= 2000 and check["id"] not in checks:
            return False
        checks[check["id"]] = check
        _write(d, data)
        return True


def _save(d, data, *, keep_summary=False):
    previous = data.get("summary_version", data["version"])
    data["version"] += 1
    if keep_summary:
        data["summary_version"] = previous
    else:
        data.pop("summary_version", None)
    return _write(d, data)


def set_meeting_note(d, note):
    # Tagging and speaker changes must not cause a false note-edit conflict.
    with _guard:
        data = read(d)
        if data.get("meeting_note", "") == note.text:
            return data
        if note.revision != data.get("note_revision", 0):
            raise ValueError("另一個分頁已更新會議筆記，請先核對儲存版本。")
        data["meeting_note"] = note.text
        data["note_revision"] = note.revision + 1
        return _save(d, data)


def meeting_context(plan):
    # Only these fields may be passed to Gemini, never attendance or speaker names.
    return {label: plan[key] for key, label in (
        ("topic", "會議主題"), ("agenda", "本次議程"), ("previous_minutes", "上次會議紀錄"),
        ("reference_text", "本次參考文件"), ("reference_terms", "本場術語")
    ) if plan.get(key)}


def set_plan(d, plan, version=0):
    with _guard:
        data = read(d)
        if data["version"] != version:
            raise ValueError("紀錄已更新，請重新讀取。")
        before = data.get("plan", {})
        # Editing meeting details must not remove manually created speakers.
        changes = plan.model_dump(exclude_unset=True)
        if "expected" not in changes:
            changes["expected"] = None
        plan = Plan(**{**before, **changes})
        old = before.get("roles", [])
        for check in data.get("voice_checks", {}).values():
            key = check["who"]
            if key.startswith("r"):
                i = int(key[1:])
                if i >= len(plan.roles) or plan.roles[i] != old[i]:
                    raise ValueError("此角色有待核對發言，請先完成核對。")
        for item in data["items"]:
            for edit in item.get("edits", []):
                for key in edit["who"]:
                    if key.startswith("r"):
                        i = int(key[1:])
                        if i >= len(plan.roles) or plan.roles[i] != old[i]:
                            raise ValueError("已指定的角色不可直接調換或刪除，請保留原順序或先移除對應校正。")
        data["plan"] = plan.model_dump()
        return _save(d, data, keep_summary=meeting_context(before) == meeting_context(data["plan"]))


def change(d, key, mark=None, *, revision=None, new_role=None):
    with _guard:
        data = read(d)
        items = data["items"]
        automatic = (bool(mark.get("automatic")) if isinstance(mark,dict) else
                     mark is None and any(m["id"]==key and m.get("automatic") for m in items))
        if mark is not None:
            if any(item["id"] == key for item in items):
                return data
            if len(items) >= 1000:
                raise ValueError("標記已達上限")
            if revision is not None and revision != data["version"]:
                raise ValueError("資料已更新，請重新讀取再校正。")
            if new_role is not None:
                plan = data.get("plan", {})
                roles = plan.get("roles", [])
                if len(roles) >= 200 or new_role in roles:
                    raise ValueError("無法新增講者，請確認角色清單。")
                data["plan"] = Plan(**{**plan, "roles":[*roles, new_role]}).model_dump()
            items.append(mark.model_dump() if revision is None else mark)
            if revision is not None and "edits" in mark:
                checks = data.get("voice_checks", {})
                for cid, check in list(checks.items()):
                    if check["span"] in mark["spans"]:
                        del checks[cid]
        else:
            if data.get("voice_checks", {}).pop(key, None) is not None:
                return _save(d, data, keep_summary=True)
            data["items"] = [m for m in items if m["id"] != key]
            if len(items) == len(data["items"]):
                return data
        return _save(d, data, keep_summary=automatic)


def align(items, turns):
    # Never guess by speaker ID or row position after full re-transcription.
    out = []
    for item in items:
        refs = set()
        unmatched = False
        for s in item["spans"]:
            found = False
            for i, t in enumerate(turns):
                start = t["at"]
                if start >= s["end"]:
                    break
                end = t.get("end", start + 1)
                overlap = min(end, s["end"]) - max(start, s["start"])
                if overlap >= min(.25, .45 * max(.01, min(end-start, s["end"]-s["start"]))):
                    found = True
                    refs.add(i+1)
            unmatched |= not found
        out.append({**item, "refs": sorted(refs), "review": unmatched or
                    (item["tag"] == "校正" and len(refs) != 1)})
    return out
