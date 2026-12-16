"""Temporary one-shot check, isolated from all meeting folders and browser traffic."""
import asyncio
import os
import time
import threading
import tempfile
from pathlib import Path

import av

from server import transcription, live, gemini


class Synthetic:
    ready = False
    partial = False
    count = 0

    def __init__(self):
        self.frames = iter(self.pcm())

    def pcm(self):
        resample = av.AudioResampler(format="s16", layout="mono", rate=16000)
        with av.open(str(Path(__file__).with_name("sx_probe.ogg"))) as audio:
            raw = b"".join(bytes(f.planes[0])[:f.samples*2] for src in audio.decode(audio=0)
                           for f in resample.resample(src))
        raw = raw[:32000*12] + bytes(64000)
        for start in range(0,len(raw),3200):
            yield raw[start:start+3200]

    async def receive(self):
        await asyncio.sleep(.1)
        block = next(self.frames, None)
        return {"type":"websocket.receive", "bytes":block, "text":"stop" if block is None else None}

    async def send_json(self, event):
        if event["kind"] == "ready":
            self.ready = True
        elif event["kind"] == "turns":
            self.count = event["count"]
        elif event["kind"] == "partial" and event["text"]:
            self.partial = True


def run():
    with tempfile.TemporaryDirectory() as folder:
        d = Path(folder)
        test = Synthetic()
        transcription.claim_stream(d)
        try:
            asyncio.run(asyncio.wait_for(live.relay(test,d,lambda:True),timeout=30))
        except Exception as exc:
            print("SX_LIVE_ERROR",type(exc).__name__,getattr(getattr(exc,"response",None),"status_code",None),flush=True)
        finally:
            transcription.release_stream(d)
        turns = transcription.status(d)["turns"]
        print("SX_LIVE_RESULT",test.ready,test.partial,test.count,
              any(any("一" <= ch <= "鿿" for ch in t["text"]) for t in turns),flush=True)
        try:
            notes = gemini.summarize([dict(text="週一只是提案。"),dict(text="決定改成週三試辦。"),
                                      dict(text="夜班是否參加，請下次會議追蹤。")], True,
                                     {"marks":[dict(tag="下次追蹤",note="",refs=[3],review=False)]})
            print("SX_MARK_RESULT",bool(notes["decisions"]),any(3 in x["refs"] for x in notes["followups"]),flush=True)
        except Exception as exc:
            print("SX_MARK_ERROR",type(exc).__name__,flush=True)


def once(data):
    if (str(data) != "/data" or time.time() > 1797413418 or
            os.getenv("GOOGLE_DRIVE_REDIRECT_URI","").strip() != "https://shengxu.wfhai.org/api/drive/callback"):
        return
    try:
        (data / ".sx-live-once-20261216").touch(exist_ok=False)
    except OSError:
        return
    threading.Thread(target=run,daemon=True).start()
