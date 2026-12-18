"""Owner-scoped immutable meeting records. Only the minutes.json index publishes a version."""
import gzip
import hashlib
import json
from collections import Counter

from server import speakers


def snapshot(speech, feedback, book):
    from server import speaker_names
    feedback = speakers.manual_feedback(feedback)
    plan = {k: v for k, v in feedback.get("plan", {}).items() if v}
    names = speaker_names.resolve(book, {"turns": speech["turns"], "final": True}, feedback)
    return {"turns": speech["turns"], "names": speech.get("names", {}),
            "aliases": names["aliases"], "items": feedback["items"],
            "meeting_note": feedback.get("meeting_note", ""), "plan": plan}


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def archive(d, data, source, author, reason):
    history = data.setdefault("history", [])
    number = len(history) + 1
    meta = {"number": number, "created": data.get("updated"), "author": author,
            "model": data.get("model", ""), "provider": data.get("provider", ""),
            "reason": reason, "legacy": source is None,
            "topic": source["plan"].get("topic", "") if source else ""}
    payload = {"notes": data["notes"], "source": source}
    temp = d / "minutes-version.tmp"
    with gzip.open(temp, "wt", encoding="utf8", compresslevel=3) as stream:
        json.dump(payload, stream, ensure_ascii=False)
    temp.replace(d / f"minutes-v{number}.json.gz")
    history.append(meta)
    if source is not None:
        data["sourceHash"] = digest(source)


def version(d, data, number):
    history = data.get("history", [])
    if not 1 <= number <= len(history):
        raise ValueError("找不到這個版本。")
    with gzip.open(d / f"minutes-v{number}.json.gz", "rt", encoding="utf8") as stream:
        return {**json.load(stream), "meta": history[number-1]}


def _item(item):
    if "edits" in item:
        return "、".join(" / ".join(edit["who"]) for edit in item["edits"])
    return item["tag"] + (" · " + item["note"] if item.get("note") else "")


def changes(before, after):
    if not before:
        return {"reason": "依最新逐字稿重新整理舊版紀錄", "items": [
            {"label": "舊版未保存當時的逐字稿，無法逐項比對。"}]}
    rows = []

    def add(label, old, new, at=None):
        if old != new:
            rows.append({"label": label, "before": old, "after": new, "at": at})

    for field, label in (("topic", "會議主題"), ("agenda", "議程"), ("attendees", "出席人數"),
                         ("previous_minutes", "上次會議紀錄"), ("reference_text", "參考文件"),
                         ("reference_terms", "術語"), ("roles", "講者名單"), ("expected", "預計講者人數")):
        add(label, before["plan"].get(field), after["plan"].get(field))
    add("會議筆記", before["meeting_note"], after["meeting_note"])
    for key in ("names", "aliases"):
        old, new = before[key], after[key]
        for who in sorted(old.keys() | new.keys()):
            if old.get(who) != new.get(who):
                add("講者姓名", old.get(who) or who, new.get(who) or who)
    old, new = ({m["id"]: m for m in s["items"]} for s in (before, after))
    for key in dict.fromkeys([*old, *new]):
        item = old.get(key) or new[key]
        if "edits" in item:
            category = "講者歸屬"
        elif item["tag"] == "校正":
            category = "逐字稿校正"
        else:
            category = ("新增" if key in new else "移除") + item["tag"] + "標記"
        add(category, _item(old[key]) if key in old else None, _item(new[key]) if key in new else None,
            item["spans"][0]["start"] if item.get("spans") else None)
    if before["turns"] != after["turns"]:
        add("逐字稿內容", "上版逐字稿", "新版逐字稿")
    counts = Counter(row["label"] for row in rows)
    verbs = {"逐字稿校正": "校正逐字稿", "講者歸屬": "調整講者歸屬", "講者姓名": "修正講者姓名"}
    parts = []
    for label, count in counts.items():
        action = verbs.get(label, label if label.endswith("標記") else "更新" + label)
        parts.append(f"{action} {count} 處")
    reason = "、".join(parts[:5]) + ("等" if len(parts) > 5 else "")
    return {"reason": reason or "更新會議資料", "items": rows}
