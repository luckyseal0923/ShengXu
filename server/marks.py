"""Recorder feedback stays separate from immutable provider transcripts."""
import json
from threading import Lock
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator

_guard = Lock()
Tag = Literal["重點", "略過", "待決議", "已決議", "待辦", "下次追蹤", "校正", "備註"]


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
        if any(s.end <= s.start or s.end - s.start > 600 for s in self.spans):
            raise ValueError("請確認標記時間")
        if self.tag in ("校正", "備註") and not self.note:
            raise ValueError("請填寫內容")
        if self.tag == "校正" and len(self.spans) != 1:
            raise ValueError("請逐段校正")
        return self


def read(d):
    path = d / "marks.json"
    return json.loads(path.read_text("utf8")) if path.exists() else {"version": 0, "items": []}


def change(d, key, mark=None):
    with _guard:
        data = read(d)
        items = data["items"]
        if mark is not None:
            if any(item["id"] == key for item in items):
                return data
            if len(items) >= 1000:
                raise ValueError("標記已達上限")
            items.append(mark.model_dump())
        else:
            data["items"] = [m for m in items if m["id"] != key]
            if len(items) == len(data["items"]):
                return data
        data["version"] += 1
        tmp = d / "marks.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")
        tmp.replace(d / "marks.json")
        return data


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
