"""Time-bound corrections over immutable turns. Never match live IDs to batch IDs by number."""
from bisect import bisect_left, bisect_right
import re
from typing import Literal
from pydantic import BaseModel, Field

from server import marks, gemini


class Request(BaseModel):
    version: int = Field(ge=0)
    final: bool
    refs: list[int] = Field(default_factory=list, max_length=100)


class Edit(Request):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    action: Literal["assign", "split", "merge"]
    target: str = Field(max_length=32)
    other: str = Field(default="", max_length=32)
    cut: int = Field(default=0, ge=0)
    accepted_match: bool = False


def raw(t, final):
    if t.get("speaker") is None:
        return ""
    return ("d" if final else "v") + str(t["speaker"]) + ("_" + str(t["part"]) if t.get("part") else "")


def span(t):
    return {"start": t["at"], "end": t.get("end", t["at"] + 1)}


def indexer(turns):
    starts = [t["at"] for t in turns]
    ordered = starts == sorted(starts)

    def locate(s):
        a, b = s["start"], s["end"]
        # A provider may move a boundary slightly on the final pass. Never
        # stamp an entire merged utterance with one short correction.
        lo, hi = (bisect_left(starts, a - (b-a)), bisect_right(starts, b)) if ordered else (0, len(turns))
        matches = []
        for i in range(lo, hi):
            t = turns[i]
            start, end = t["at"], t.get("end", t["at"] + 1)
            if min(b, end) - max(a, start) >= .7 * max(.001, b-a, end-start):
                matches.append(i)
        return matches[0] if len(matches) == 1 else None
    return locate


def project(speech, feedback):
    turns, final = speech["turns"], speech["final"]
    locate = indexer(turns)
    voices, review = {}, []
    for item in feedback["items"]:
        if "edits" not in item:
            continue
        unresolved = False
        for s, edit in zip(item["spans"], item["edits"]):
            i = locate(s)
            if i is None:
                unresolved = True
                continue
            if item.get("automatic") and i in voices:
                # A final resegmentation can align two formerly distinct turns.
                unresolved = True
                continue
            text = turns[i]["text"]
            if edit.get("cut") and text != edit["text"]:
                unresolved = True
                continue
            keys = []
            for key in edit["who"]:
                if final and key.startswith("v"):
                    # A confirmed role is stable. A preview label needs an
                    # independent, unambiguous example from the same recording.
                    anchor = item.get("anchors", {}).get(key)
                    j = locate(anchor) if anchor else None
                    mapped = raw(turns[j], True) if j is not None else ""
                    if mapped:
                        key = mapped
                    else:
                        unresolved = True
                keys.append(key)
            cut = edit.get("cut", 0)
            texts = [text[:cut], text[cut:]] if cut else [text]
            voices[i] = [{"who": k, "text": txt} for k, txt in zip(keys, texts)]
            if item.get("automatic"):
                voices[i][0]["autoId"] = item["id"]
            elif item.get("accepted_match"):
                voices[i][0]["acceptedMatch"] = True
        if unresolved:
            review.append(item["id"])
    checks = []
    for check in feedback.get("voice_checks", {}).values():
        i = locate(check["span"])
        if i in voices:
            continue
        who = check["who"]
        if final and who.startswith("v"):
            # Never equate provider IDs from independent diarization passes.
            anchors = [locate(s) for s in check["anchors"]]
            ids = {raw(turns[j], True) for j in anchors if j is not None}
            who = ids.pop() if len(ids)==1 and None not in anchors else ""
        checks.append(dict(id=check["id"],at=check["span"]["start"],who=who,
                           reason=check["reason"],ref=i+1 if i is not None else None))
    return {"voices": voices, "review": review, "checks": checks}


def all_rows(speech, feedback):
    overrides = project(speech, feedback)["voices"]
    return [overrides.get(i, [{"who":raw(t, speech["final"]), "text":t["text"]}])
            for i,t in enumerate(speech["turns"])]


def keys_for(speech, feedback, rows):
    return ({raw(t, speech["final"]) for t in speech["turns"]} |
            {p["who"] for row in rows for p in row} |
            {"r"+str(i) for i,_ in enumerate(feedback.get("plan", {}).get("roles", []))}) - {""}


def validate(req, speech, feedback):
    if (req.version != feedback["version"] or req.final != speech["final"]
            or not speech["turns"] or any(i < 1 or i > len(speech["turns"]) for i in req.refs)):
        raise ValueError("逐字稿或標記已變更，請重新讀取再操作。")


def next_label(speech, roles, rows, checks=()):
    # Reserve numbered roles first, including legacy meetings. Provider IDs
    # can be sparse, restart in another part, or be fully resolved by voice.
    reserved = set()
    for role in roles:
        match = re.fullmatch(r"(?:(?:手動|發言者) )?([A-Z]|[0-9]+)", role)
        if match:
            reserved.add(match[1])
    providers = set()
    pending = {c["ref"] for c in checks}
    for ref,(t,row) in enumerate(zip(speech["turns"], rows),1):
        if ref in pending:
            continue
        if not (row[0].get("autoId") or row[0].get("acceptedMatch")):
            providers.add(raw(t, speech["final"]))
        providers.update(p["who"] for p in row if not p["who"].startswith("r"))
    providers.discard("")
    remaining = len(providers)
    for n in range(len(reserved) + remaining + 1):
        code = chr(65+n) if n < 26 else str(n+1)
        if code not in reserved:
            if not remaining:
                return "發言者 " + code
            remaining -= 1


def quick_role(speech, data, req, allowed, rows):
    """Allocate a reusable local role and its first correction in one revision."""
    if "new" not in (req.target, req.other):
        return req, None
    if (len(req.refs) != 1 or req.action == "merge" or req.target == req.other
            or (req.action == "assign" and req.target != "new")):
        raise ValueError("新增講者時請只選一段發言。")
    roles = data.get("plan", {}).get("roles", [])
    key = "r" + str(len(roles))
    label = next_label(speech, roles, rows, project(speech,data)["checks"])
    allowed.add(key)
    field = "target" if req.target == "new" else "other"
    return req.model_copy(update={field:key}), label


def apply(d, speech, req, *, automatic=False):
    data = marks.read(d)
    if any(m["id"] == req.id for m in data["items"]):
        return data
    validate(req, speech, data)
    if automatic and (speech["final"] or req.action != "assign" or len(req.refs)!=1
                      or req.target=="new" or req.refs[0]-1 in project(speech,data)["voices"]):
        raise ValueError("這段發言已變更，無法自動校正。")
    rows = all_rows(speech, data)
    allowed = keys_for(speech, data, rows)
    req, new_role = quick_role(speech, data, req, allowed, rows)
    if req.target not in allowed or (req.action != "assign" and
            (req.other not in allowed or req.other == req.target)):
        raise ValueError("請選擇有效且不同的講者。")
    turns = speech["turns"]
    refs = sorted({n-1 for n in req.refs})
    if req.action == "merge":
        refs = [i for i, row in enumerate(rows) if any(p["who"] == req.other for p in row)]
    if not refs or (req.action == "split" and len(refs) != 1):
        raise ValueError("請確認要調整的發言。")
    changes = []
    for i in refs:
        text = turns[i]["text"]
        change = {"who":[req.target]}
        if req.action == "split":
            if not text[:req.cut].strip() or not text[req.cut:].strip():
                raise ValueError("請把分隔位置移到兩段發言之間。")
            change.update(who=[req.target,req.other], cut=req.cut, text=text)
        if req.action == "merge" and len(rows[i]) == 2:
            pair = [req.target if p["who"] == req.other else p["who"] for p in rows[i]]
            if pair[0] != pair[1]:
                change.update(who=pair, cut=len(rows[i][0]["text"]), text=text)
        changes.append(change)
    anchors = {}
    if not speech["final"]:
        skip = set(refs)
        needed = {key for edit in changes for key in edit["who"] if key.startswith("v")}
        for i,t in enumerate(turns):
            key = raw(t, False)
            if i not in skip and key in needed and len(rows[i]) == 1 and rows[i][0]["who"] == key:
                if key not in anchors or span(t)["end"]-t["at"] > anchors[key]["end"]-anchors[key]["start"]:
                    anchors[key] = span(t)
    tag = {"assign":"指定講者","split":"拆分講者","merge":"合併講者"}[req.action]
    item = dict(id=req.id,tag=tag,spans=[span(turns[i]) for i in refs], edits=changes, anchors=anchors,note="")
    if automatic:
        item.update(tag="聲音自動校正", automatic=True)
    elif req.accepted_match and req.action == "assign" and len(refs) == 1 and not new_role:
        item["accepted_match"] = True
    return marks.change(d, req.id, item, revision=req.version, new_role=new_role)


def manual_feedback(feedback):
    # Model guesses must never be presented as recorder-confirmed evidence.
    return {**feedback, "items":[m for m in feedback["items"] if not m.get("automatic")]}


def for_minutes(speech, feedback):
    overrides = project(speech, manual_feedback(feedback))["voices"]
    if not overrides:
        return speech["turns"]
    result = list(speech["turns"])
    for i, pieces in overrides.items():
        # Preserve one source number per original turn, including split turns.
        anonymous = []
        for p in pieces:
            k = p["who"]
            value = int(k[1:]) if "_" not in k and k.startswith(("d","v")) and not (
                speech["final"] and k.startswith("v")) else k
            anonymous.append([value,p["text"]])
        result[i] = {**result[i], "speaker": anonymous[0][0] if len(anonymous)==1 else anonymous}
    return result


def suggest(speech, data, req):
    validate(req, speech, data)
    manual = manual_feedback(data)
    rows = all_rows(speech, manual)
    # Only the selected lines and their immediate context are sent.
    picked = set(req.refs) or set(range(max(1,len(rows)-39),len(rows)+1))
    corrected = set(project(speech, data)["voices"])
    targets = {i for i in picked if i-1 not in corrected}
    if not targets:
        raise ValueError("選取的發言都已校正，沒有待判斷的段落。")
    confirmed = set(project(speech,manual)["voices"])
    context = sorted({n for i in targets for n in range(max(1,i-2),min(len(rows),i+2)+1)})
    roles = {"r"+str(i):s for i,s in enumerate(data.get("plan",{}).get("roles",[]))}
    allowed = set(roles) | {p["who"] for n in context for p in rows[n-1] if p["who"]}
    payload = {"roles":roles, "targets":sorted(targets),
               "rows":[[n,rows[n-1],n-1 in confirmed] for n in context]}
    allowed.add("new")
    candidates = gemini.suggest_speakers(payload)
    seen, accepted = set(), []
    for c in candidates:
        if (c.ref not in targets or c.ref in seen or c.target not in allowed
                or c.target == rows[c.ref-1][0]["who"] or c.evidence not in speech["turns"][c.ref-1]["text"]):
            continue
        seen.add(c.ref)
        accepted.append(c.model_dump())
    return accepted
