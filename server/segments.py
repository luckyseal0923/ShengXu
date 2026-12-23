"""Assemble stable words into immutable, time-addressable meeting turns."""
import re

STOP = re.compile(r"[。！？!?；;.]([」』”])?$")
SOFT = re.compile(r"[，、,：:]$")
FILL = {"嗯", "呃", "啊", "那個", "就是"}
LINK = ("因為", "所以", "但是", "如果", "以及", "我想", "就是", "那個", "的", "跟", "和", "然後")


def join(a, b):
    space = a and b and a[-1].isascii() and a[-1].isalnum() and b[0].isascii() and b[0].isalnum()
    return a + (" " if space else "") + b


class Segmenter:
    def __init__(self):
        self.pending = None
        self.last = -1

    def flush(self):
        if not self.pending:
            return []
        item, self.pending = self.pending, None
        return [item]

    def add(self, words, speaker=None):
        out = []
        for w in words:
            text = (w.get("punctuated_word") or w.get("word") or "").strip()
            if not text:
                continue
            start = round(float(w["start"]), 3)
            end = round(max(start + .01, float(w.get("end", start + .15))), 3)
            who = w.get("speaker", speaker)
            p = self.pending
            if p:
                gap = start - p["end"]
                prev = p["text"]
                soft = gap >= .5 and len(prev) >= 15 and not prev.rstrip("，,").endswith(LINK)
                limit = (len(prev) >= 60 or start - p["at"] >= 20) and (gap >= .22 or SOFT.search(prev))
                if (p["speaker"] != who or gap >= 1.2 or soft or limit or
                        start - p["at"] >= 30 or len(prev) + len(text) > 78):
                    out.extend(self.flush())
            if not self.pending:
                self.pending = {"at": start, "end": end, "speaker": who, "text": ""}
            p = self.pending
            p["text"] = join(p["text"], text)
            p["end"] = max(p["end"], end)
            self.last = end
            if STOP.search(p["text"]) and p["text"][:-1] not in FILL:
                out.extend(self.flush())
        return out

    def event(self, event):
        """Return confirmed turns and a replaceable tail. Never persist interim guesses."""
        if event.get("type") == "UtteranceEnd":
            at = event.get("last_word_end", -1)
            if at >= 0 and at + .05 >= self.last:
                return self.flush(), ""
            return [], None
        if event.get("type") != "Results":
            return [], None
        alt = event["channel"]["alternatives"][0]
        text = alt.get("transcript", "").strip()
        if not event.get("is_final"):
            return [], join((self.pending or {}).get("text", ""), text)
        words = alt.get("words") or []
        if not words and text:
            start = event.get("start", 0)
            words = [dict(start=start, end=start + event.get("duration", .2), word=text)]
        out = self.add(words)
        if self.pending and not words and event.get("start", 0) + event.get("duration", 0) >= self.last + 1.2:
            out.extend(self.flush())
        if self.pending and event.get("speech_final"):
            pending = self.pending["text"].rstrip("，,")
            if len(pending) >= 15 and not pending.endswith(LINK):
                out.extend(self.flush())
        return out, (self.pending or {}).get("text", "")


def batch_turns(utterances):
    result = []
    for t in utterances:
        if t.get("words"):
            parser = Segmenter()
            result.extend(parser.add(t["words"], t.get("speaker")))
            result.extend(parser.flush())
        elif t["transcript"].strip():
            item = dict(at=round(float(t["start"]), 2), speaker=t.get("speaker"), text=t["transcript"].strip())
            if "end" in t:
                item["end"] = float(t["end"])
            result.append(item)
    return result
