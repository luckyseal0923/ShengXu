"""Opt-in speaker comparison. All audio windows and embeddings die with the socket."""
import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import subprocess
import sys
import threading
import time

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


def read_file(d, start, end, count=0):
    env = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","TEMP","TMP","LANG") if k in os.environ}
    result = subprocess.run([sys.executable,"-m","server.sim_pcm",str(d),str(start),str(end),str(count)],
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,timeout=10)
    return result.stdout if result.returncode == 0 else b""


def assess(samples, query, ref):
    """Use only earlier manual examples. Abstain on ties and weak evidence."""
    scores = {}
    for i, (_, who, v) in samples.items():
        if i < ref:
            scores.setdefault(who,[]).append(float(v @ query))
    if not scores:
        return None, "abstain"
    ranked = sorted(((sum(vals)/len(vals), key) for key,vals in scores.items()), reverse=True)
    top, key = ranked[0]
    gap = top-ranked[1][0] if len(ranked)>1 else 2
    if top < (.78 if len(ranked)==1 else .72) or gap < .10:
        return None, "abstain"
    # These are cosine thresholds, not calibrated probabilities. Require
    # independent, mutually consistent examples and a stricter lead for writes.
    vectors = [v for i,(_,who,v) in samples.items() if i<ref and who==key]
    if len(vectors)<3:
        return key, "examples"
    if gap<.15:
        return key, "close"
    if any(float(v @ w)<.75 for i,v in enumerate(vectors) for w in vectors[:i]):
        return key, "inconsistent"
    if top<.85 or min(scores[key])<.78:
        return key, "similarity"
    return key, None


def classify(samples, query, ref):
    key, reason = assess(samples, query, ref)
    return key, reason is None


def winner(samples, query, ref):
    return classify(samples,query,ref)[0]


def latest(data, t):
    s = speakers.span(t)
    for item in reversed(data["items"]):
        if "edits" in item and s in item["spans"]:
            return item
    return None


class Session:
    def __init__(self, d, simulation, *, local=False):
        self.d = d
        self.simulation = simulation
        self.local = local
        self.frames = deque()
        self.guard = threading.Lock()
        self.samples = {}
        self.after = {}
        self.applied = {}
        self.proposal = None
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
            self.applied.clear()
            self.after.clear()
            self.proposal = None

    def run(self, event):
        data = marks.read(self.d)
        action = event.get("action")
        if action not in ("learn","compare","sync","apply"):
            raise ValueError()
        # Only the immediately preceding comparison on this socket can be applied.
        proposal, self.proposal = self.proposal, None
        reset = set()
        changed = data["version"] != self.version
        if changed or action!="sync":
            speech = transcription.status(self.d)
            if speech["final"]:
                raise ValueError()
            turns = speech["turns"]
        if changed:
            with self.guard:
                if self.applied:
                    by_span = {(s["start"],s["end"]):(m["id"],edit["who"])
                               for m in data["items"] for s,edit in zip(m["spans"],m.get("edits",[]))}
                    for ref,(mid,key) in list(self.applied.items()):
                        row = turns[ref-1] if ref<=len(turns) else {}
                        new_id, people = by_span.get((row.get("at"),row.get("end")), (None,[]))
                        if new_id!=mid:
                            del self.applied[ref]
                            if people!=[key]:
                                reset.add(key)
                for ref,(mid,key,_) in list(self.samples.items()):
                    if key in reset or ref>len(turns) or (latest(data,turns[ref-1]) or {}).get("id") != mid:
                        del self.samples[ref]
            self.version = data["version"]
        with self.guard:
            known = self.samples.copy()
        response = dict(action=action, version=self.version)
        if reset:
            response["reset"] = sorted(reset)
        if action!="sync":
            ref = event.get("ref")
            if type(ref) is not int or not 1<=ref<=len(turns):
                return {**response,"reason":"pending","refs":list(known)}
            response["ref"] = ref
            if action=="apply":
                reason = self.apply(proposal,ref,speech,response)
            else:
                reason = self.process(action,ref,turns,data,event,known,response)
            if reason:
                response["reason"] = reason
        with self.guard:
            counts = {}
            for _,key,_ in self.samples.values():
                counts[key] = counts.get(key,0)+1
            return {**response,"refs":list(self.samples),"counts":counts}

    def apply(self, proposal, ref, speech, response):
        if not proposal or proposal[:2]!=(ref,self.version) or self.closed:
            return "invalid"
        who = proposal[2]
        edit = speakers.Edit(id=secrets.token_hex(16), action="assign", refs=[ref],
                             version=self.version, target=who, final=False)
        try:
            updated = speakers.apply(self.d,speech,edit,automatic=True)
        except ValueError:
            response["suggestion"] = who
            return "conflict"
        self.applied[ref] = (edit.id,who)
        self.version = updated["version"]
        response.update(applied=who,version=self.version)
        return None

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
        minimum = 1.2 if learn else .9
        if self.local:
            # Bound the worker wait to less than the browser's socket timeout.
            deadline = time.monotonic() + 20
            vector = voice_model.vector(pcm, minimum, local_directory=self.d,
                                        cancelled=lambda: self.closed or time.monotonic() >= deadline)
        else:
            vector = voice_model.vector(pcm, minimum)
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
                # Don't change speech already visible when the third example arrived.
                self.after[who] = len(turns)
            response["learned"] = who
        else:
            key, reason = assess(known,vector,ref)
            if key and key!=speakers.raw(t,False):
                response["suggestion"] = key
                if b-a<2:
                    response["reviewReason"] = "short"
                elif ref<=self.after.get(key,0):
                    response["reviewReason"] = "earlier"
                elif reason:
                    response["reviewReason"] = reason
                elif key in self.after:
                    self.proposal = (ref,self.version,key)
                    response["eligible"] = True
                if event.get("quiet") is True and sum(who==key for _,who,_ in known.values())>=3:
                    # Save before replying, so closing the tab cannot lose an
                    # outstanding decision. A successful edit removes this hint.
                    anchors = [speakers.span(turns[i-1]) for i,(_,who,_) in known.items() if who==key]
                    cid = next((c["id"] for c in data.get("voice_checks",{}).values()
                                if c["span"]==speakers.span(t)), None) or secrets.token_hex(16)
                    check = dict(id=cid,span=speakers.span(t),who=key,anchors=anchors,
                                 reason=response.get("reviewReason","manual"))
                    if marks.remember_check(self.d,check,self.version):
                        response["check"] = dict(id=cid,ref=ref,at=a,who=key,reason=check["reason"])
                    else:
                        response["checkFailed"] = True
        return None


async def serve(ws,d,simulation,authorized,*,local=False):
    if d in _active or len(_active)>=8:
        await ws.close(code=1013)
        return
    session = Session(d,simulation,local=local)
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
