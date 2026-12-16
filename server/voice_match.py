"""Opt-in speaker comparison. All audio windows and embeddings die with the socket."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import threading

from server import marks, speakers, transcription, voice_model

RATE = 16000
WINDOW = 180 * RATE * 2
_active = {}
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-match")


def observe(d, offset, frame):
    # Called on the relay event loop, never wait for model inference here.
    session = _active.get(d)
    if session is not None and not session.simulation:
        session.append(offset, frame)


def read_file(d, start, end):
    env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","LANG") if k in os.environ}
    result = subprocess.run([sys.executable,"-m","server.sim_pcm",str(d),str(start),str(end)],
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,timeout=10)
    return result.stdout if result.returncode == 0 else b""


def winner(samples, query, ref):
    """Use only earlier manual examples. Abstain on ties and weak evidence."""
    scores = {}
    for i, (_, who, v) in samples.items():
        if i < ref:
            scores.setdefault(who,[]).append(float(v @ query))
    if not scores:
        return None
    ranked = sorted(((sum(vals)/len(vals), key) for key,vals in scores.items()), reverse=True)
    top, key = ranked[0]
    if top < (.78 if len(ranked)==1 else .72):
        return None
    if len(ranked)>1 and top-ranked[1][0] < .10:
        return None
    return key


def latest(data, t):
    s = speakers.span(t)
    for item in reversed(data["items"]):
        if "edits" in item and s in item["spans"]:
            return item
    return None


class Session:
    def __init__(self, d, simulation):
        self.d = d
        self.simulation = simulation
        self.frames = deque()
        self.guard = threading.Lock()
        self.samples = {}
        self.version = -1
        self.closed = False

    def append(self, offset, frame):
        with self.guard:
            self.frames.append((offset,frame))
            while self.frames and self.frames[0][0] < offset+len(frame)-WINDOW:
                self.frames.popleft()

    def clip(self, start, end):
        if self.simulation:
            return read_file(self.d,start,end)
        lo,hi = 2*start,2*end
        with self.guard:
            frames = list(self.frames)
        if not frames or frames[0][0]>lo:
            return b""
        result = bytearray()
        for offset,frame in frames:
            if offset>lo:
                return b""
            if offset+len(frame)>lo:
                result.extend(frame[lo-offset:hi-offset])
                lo = offset+len(frame)
            if lo>=hi:
                break
        return bytes(result)

    def close(self):
        with self.guard:
            self.closed = True
            self.frames.clear()
            self.samples.clear()

    def run(self, event):
        data = marks.read(self.d)
        action = event.get("action")
        if action not in ("learn","compare","sync"):
            raise ValueError()
        changed = data["version"] != self.version
        if changed or action!="sync":
            speech = transcription.status(self.d)
            if speech["final"]:
                raise ValueError()
            turns = speech["turns"]
        if changed:
            with self.guard:
                for ref,(mid,_,_) in list(self.samples.items()):
                    if ref>len(turns) or (latest(data,turns[ref-1]) or {}).get("id") != mid:
                        del self.samples[ref]
            self.version = data["version"]
        with self.guard:
            known = self.samples.copy()
        response = dict(action=action, version=self.version)
        if action!="sync":
            ref = event.get("ref")
            if type(ref) is not int or not 1<=ref<=len(turns):
                return {**response,"reason":"pending","refs":list(known)}
            response["ref"] = ref
            reason = self.process(action,ref,turns,data,event,known,response)
            if reason:
                response["reason"] = reason
        with self.guard:
            return {**response,"refs":list(self.samples)}

    def process(self, action, ref, turns, data, event, known, response):
        t = turns[ref-1]
        correction = latest(data,t)
        learn = action=="learn"
        if learn:
            if (not correction or correction["id"]!=event.get("id") or correction["tag"]!="指定講者"
                    or len(correction["spans"])!=1 or correction["edits"][0].get("cut")):
                return "invalid"
            who = correction["edits"][0]["who"][0]
            if ref in known and known[ref][0]==correction["id"]:
                return None
        elif correction or not any(i<ref for i in known):
            return "skip"
        a,b = t["at"],t.get("end",t["at"])
        if b-a < (2.0 if learn else 1.5):
            return "short"
        if any(min(b,other.get("end",other["at"]))-max(a,other["at"])>.12
               for other in turns[max(0,ref-2):ref+1] if other is not t):
            return "overlap"
        start = round((a+max(0,(b-a-8)/2))*RATE)
        end = min(start+8*RATE,round(b*RATE))
        pcm = self.clip(start,end)
        if len(pcm)<2*(end-start-RATE*.12):
            return "audio"
        vector = voice_model.vector(pcm,1.2 if learn else .9)
        if vector is None:
            return "quiet"
        if learn:
            with self.guard:
                if self.closed:
                    return "skip"
                same = [i for i,(_,k,_) in self.samples.items() if k==who]
                if len(same)>=3:
                    del self.samples[same[0]]
                if len(self.samples)>=60:
                    return "limit"
                self.samples[ref] = (correction["id"],who,vector)
            response["learned"] = who
        else:
            key = winner(known,vector,ref)
            if key and key!=speakers.raw(t,False):
                response["suggestion"] = key
        return None


async def serve(ws,d,simulation,authorized):
    if d in _active or len(_active)>=8:
        await ws.close(code=1013)
        return
    session = Session(d,simulation)
    _active[d] = session
    try:
        await ws.send_json({"action":"ready"})
        loop = asyncio.get_running_loop()
        while True:
            raw = await asyncio.wait_for(ws.receive_text(),timeout=40)
            if raw=="stop" or len(raw)>256 or not await asyncio.to_thread(authorized):
                return
            event = json.loads(raw)
            result = await loop.run_in_executor(_pool,session.run,event)
            if not await asyncio.to_thread(authorized):
                return
            await ws.send_json(result)
    finally:
        _active.pop(d,None)
        session.close()
