"""Per-meeting display names, deliberately separate from audio and model input."""
import json
import threading

from pydantic import BaseModel, Field

from server import marks, speakers, transcription

_lock = threading.Lock()


class Rename(BaseModel):
    key: str = Field(pattern=r"^(?:[vd][0-9]+(?:_[0-9]+)?|r[0-9]+)$", max_length=32)
    name: str = Field(max_length=40)
    role: str | None = Field(default=None, max_length=40)


def read(d):
    path = d / "speaker-names.json"
    return json.loads(path.read_text("utf8")) if path.exists() else {"revision": 0, "entries": {}}


def resolve(book, speech, feedback):
    roles = feedback.get("plan", {}).get("roles", [])
    turns, final = speech["turns"], speech["final"]
    labels, pending, candidates = {}, [], {}
    entries = book["entries"]
    locate = speakers.indexer(turns) if final and entries else None
    overrides = speech.get("voices")
    if locate and overrides is None:
        overrides = speakers.project(speech, feedback)["voices"]
    for key, item in entries.items():
        name = item["name"]
        if key.startswith("r"):
            i = int(key[1:])
            if i < len(roles) and roles[i] == item["role"]:
                labels[key] = name
        elif key.startswith("v") and final:
            # Final provider IDs are independent. Use timing, never the letter.
            indices = [locate(s) for s in item["anchors"]]
            # Disregard examples reassigned or split after the original naming.
            indices = [i for i in indices if i is None or i not in overrides
                       or [p["who"] for p in overrides[i]] == [speakers.raw(turns[i], True)]]
            targets = {speakers.raw(turns[i], True) for i in indices if i is not None}
            if len(targets) != 1 or None in indices or "" in targets:
                if name:
                    pending.append(name)
            else:
                candidates.setdefault(targets.pop(), []).append(name)
        elif key.startswith("d") == final:
            labels[key] = name
    for target, names in candidates.items():
        if target in labels:
            continue
        if len(names) == 1:
            labels[target] = names[0]
        else:
            pending.extend(n for n in names if n)
    return {"aliases": labels, "aliasRevision": book["revision"], "unmappedNames": pending}


def save(d, request):
    name = request.name.strip()
    if not name.isprintable():
        raise ValueError("姓名或職稱不可含換行或控制字元。")
    key = request.key
    with _lock:
        speech = transcription.status(d)
        feedback = marks.read(d)
        book = read(d)
        item = {"name": name}
        if key.startswith("r"):
            roles = feedback.get("plan", {}).get("roles", [])
            i = int(key[1:])
            if i >= len(roles) or request.role != roles[i]:
                raise ValueError("角色已變更，請重新確認講者。")
            item["role"] = roles[i]
        else:
            turns = speech["turns"]
            found = [i for i,t in enumerate(turns) if speakers.raw(t,speech["final"]) == key]
            if not found:
                raise ValueError("逐字稿已更新，請核對講者後再命名。")
            if not speech["final"]:
                projection = speakers.project(speech,feedback)
                skip = {c["ref"] for c in projection["checks"]}
                eligible = [speakers.span(turns[i]) for i in found if i+1 not in skip
                            and [p["who"] for p in projection["voices"].get(i,[])] in ([],[key])]
                item["anchors"] = sorted(eligible,key=lambda s:s["end"]-s["start"],reverse=True)[:3]
        # An explicit empty name also overrides any name inherited from a replay.
        book["entries"][key] = item
        book["revision"] += 1
        temp = d / "speaker-names.tmp"
        temp.write_text(json.dumps(book, ensure_ascii=False), encoding="utf8")
        temp.replace(d / "speaker-names.json")
        return {**resolve(book,speech,feedback),"final":speech["final"]}
