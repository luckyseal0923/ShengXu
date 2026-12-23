"""One meeting per instance. PCM16 mono, 16 kHz. No network or file ownership."""
from server.local_captions import Captions
from server.local_speakers import Tracker, unit

SECOND = 32000
MAX_AUDIO = 8 * 3600 * SECOND


def clean_audio(pcm, interval, segments):
    """Discard overlapping talk before making a voice sample."""
    pieces = [(interval["start"], interval["end"])]
    for other in segments:
        if str(other["speaker"]) == str(interval["speaker"]):
            continue
        lo, hi = other["start"], other["end"]
        pieces = [(a, b) for x, y in pieces for a, b in ((x, min(y, lo)), (max(x, hi), y)) if b > a]
    return b"".join(pcm[round(a*16000)*2:round(b*16000)*2] for a, b in pieces)


class StreamEngine:
    def __init__(self, infer):
        self.infer = infer
        self.tracker = Tracker()
        self.captions = Captions()
        self.history = b""
        self.received = 0
        self.tail = None
        self.closed = False
        self.short = False

    async def scan(self, pcm):
        boundary = self.received / SECOND
        offset = boundary - len(self.history) / SECOND
        window = self.history + pcm
        self.history = window[-7*SECOND:]
        spans = await self.infer("segmentation", window)
        voices, turns = [], []
        for span in spans["exclusive_segments"]:
            a, b = max(0., float(span["start"])), min(len(window)/SECOND, float(span["end"]))
            if b - a < .12 or b + offset <= boundary:
                continue
            if len(voices) >= 32:
                raise ValueError("too many intervals")
            vector = None
            anchored = any(min(b+offset, hi) - max(a+offset, lo) >= .35
                           for lo, hi, _ in self.tracker.history)
            # Refresh evidence periodically even if speech hasn't paused.
            samples = clean_audio(window, dict(span, start=a, end=b), spans.get("segments", []))
            if len(samples) >= .7*SECOND and (not anchored or int(boundary) % 3 == 0):
                vector = (await self.infer("speaker_embedding", samples)).get("embedding")
            key = len(voices)
            voices.append(dict(speaker=key, embedding=vector, seconds=len(samples)/SECOND, spans=[[a,b]]))
            turns.append(dict(at=a, end=b, speaker=key, vector=unit(vector)))
        return self.tracker.apply(dict(voices=voices, turns=turns), offset, boundary)

    async def feed(self, pcm):
        if self.closed:
            raise ValueError("session closed")
        if pcm is None:
            actions = [self.captions.finish()]
            self.closed = True
            self.tracker.resolved = []
        else:
            if (self.short or not isinstance(pcm, bytes) or not 0 < len(pcm) <= SECOND or
                    len(pcm) % 2 or self.received + len(pcm) > MAX_AUDIO):
                raise ValueError("invalid frame")
            self.short = len(pcm) < SECOND
            turns = await self.scan(pcm)
            self.received += len(pcm)
            self.captions.resolve(self.tracker.resolved)
            actions = self.captions.append(pcm, turns, lambda key, row:
                row["vector"] is not None and self.tracker.score(key, row["vector"]) < .48)
        committed = []
        for action in actions:
            if not action or not action["pcm"]:
                continue
            same = self.tail and self.tail["at"] == action["at"]
            if same and not action["final"] and action["end"] - self.tail["end"] < 3:
                self.tail = {**self.tail, "speaker": action["speaker"]}
                continue
            if same and self.tail["end"] == action["end"]:
                text = self.tail["text"]
            else:
                text = (await self.infer("transcription", action["pcm"]))["text"].strip()
            row = {k: action[k] for k in ("at", "end", "speaker")}
            row["text"] = text
            if action["final"]:
                if row["speaker"] is None and row["end"] - row["at"] >= 2:
                    vector = await self.infer("speaker_embedding", action["pcm"][-8*SECOND:])
                    row["speaker"] = self.tracker.confirm(vector.get("embedding"), row["at"], row["end"])
                if text:
                    committed.append(row)
                self.tail = None
            elif text:
                self.tail = row
        return {"received": self.received, "turns": committed, "partial": self.tail,
                "resolved": list(self.tracker.resolved), "done": self.closed}

    def clear(self):
        self.closed = True
        self.tracker.close()
        self.captions.clear()
        self.history = b""
        self.tail = None
