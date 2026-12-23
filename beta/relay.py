"""Single-process, ephemeral WebSocket relay. No 1.x configuration or storage."""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from contextlib import suppress
from pathlib import Path

from anyio import CancelScope
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
origin = os.getenv("BETA_ORIGIN", "https://beta.shengxu.wfhai.org")
# First digest belongs to the Mac. Each additional digest is a separate pilot code.
digests = os.getenv("BETA_DIGESTS", "").split(",")
worker = None
clients = {}


def stream_limit():
    try:
        return min(5, max(1, int(os.getenv("BETA_STREAMS", "1"))))
    except ValueError:
        return 1


limit = stream_limit()
errors = (ValueError, WebSocketDisconnect, RuntimeError, TimeoutError, OSError)


@app.middleware("http")
async def headers(request, call_next):
    response = await call_next(request)
    response.headers.update({
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
        "X-Content-Type-Options": "nosniff",
        "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
        "Content-Security-Policy": "default-src 'self'; media-src 'self' blob:; "
            "connect-src 'self' " + origin.replace("https:", "wss:").replace("http:", "ws:") +
            "; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; object-src 'none'",
    })
    return response


@app.get("/health")
def health():
    return {"site": "shengxu-2-beta", "asr": worker is not None}


def authorized(key, allowed):
    if not isinstance(key, str) or not 32 <= len(key) <= 100:
        return False
    digest = hashlib.sha256(key.encode()).hexdigest()
    return any(hmac.compare_digest(digest, expected.strip()) for expected in allowed)


def summary_chunks(text):
    """Keep the existing worker contract. Prefer complete utterances."""
    parts = []
    while len(text) > 4000:
        cut = text.rfind("\n", 2000, 4000) + 1
        if not cut:
            cut = max(text.rfind(c, 2000, 4000) for c in "。！？.?!") + 1
        cut = cut or 4000
        parts.append(text[:cut])
        text = text[cut:]
    parts.append(text)
    return [part for part in parts if part.strip()]


class Room:
    def __init__(self, ws, peer, pilot):
        self.ws = ws
        self.peer = peer
        self.pilot = pilot
        self.id = secrets.token_hex(16)
        self.state = "live"
        self.queue = asyncio.Queue(maxsize=24)
        self.summaries = 0
        self.parts = []
        self.answers = []

    async def forward(self, kind, **fields):
        if self.peer is not worker:
            raise ValueError()
        await asyncio.wait_for(self.peer.send_json(dict(id=self.id, type=kind, **fields)), 3)

    async def receive(self):
        # Limit accumulated audio credit even after long silences.
        credit, last = 64000, time.monotonic()
        rate, started = 33600, False
        while True:
            timeout = 40 if self.state == "live" else 1800
            msg = await asyncio.wait_for(self.ws.receive(), timeout)
            if msg["type"] == "websocket.disconnect":
                return
            data = msg.get("bytes")
            if data and self.state == "live":
                now = time.monotonic()
                started = True
                credit = min(64000, credit + (now-last)*rate) - len(data)
                last = now
                if credit < 0 or len(data) > 6400 or len(data) % 2:
                    return
                await self.forward("audio", pcm=base64.b64encode(data).decode())
                continue
            obj = json.loads(msg.get("text") or "{}")
            if not isinstance(obj, dict):
                return
            # A fresh stream can replay saved 16 kHz mono PCM at up to 3x.
            # It uses the same authentication, slot and worker as live capture.
            if obj.get("type") == "catchup" and not started and self.state == "live":
                rate, started = 96000, True
                continue
            if obj.get("type") == "paused" and self.state == "live":
                continue
            if obj.get("type") == "end" and self.state == "live":
                self.state = "ending"
                await self.forward("end")
            elif obj.get("type") == "summary" and self.state == "done":
                text = obj.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 8000 or self.summaries >= 3:
                    return
                self.summaries += 1
                self.state = "queued"
                self.parts = summary_chunks(text)
                await self.forward("summary", text=self.parts[0])
            else:
                return

    async def emit(self):
        while True:
            obj = await self.queue.get()
            if obj is None:
                return
            kind = obj["type"]
            if kind in ("queued", "running", "completed", "failed"):
                if self.state != "queued" or not self.parts:
                    continue
                obj.update(part=len(self.answers)+1, total=len(self.parts))
                if kind == "completed":
                    self.answers.append(obj["text"])
                    if len(self.answers) < len(self.parts):
                        await self.forward("summary", text=self.parts[len(self.answers)])
                        continue
                    if len(self.answers) > 1:
                        obj["text"] = "\n\n".join(
                            f"【第 {i} 段】\n{answer}" for i, answer in enumerate(self.answers, 1))
                if kind in ("completed", "failed"):
                    self.parts.clear()
                    self.answers.clear()
            if kind in ("done", "completed", "failed"):
                self.state = "done"
            await asyncio.wait_for(self.ws.send_json(obj), 4)
            if kind == "error":
                return


@app.websocket("/api/beta/worker")
async def upstream(ws: WebSocket):
    global worker
    key = ws.headers.get("authorization", "").removeprefix("Bearer ")
    if ws.headers.get("origin") or not authorized(key, digests[:1]) or worker:
        await ws.close()
        return
    worker = ws
    try:
        await ws.accept()
        while True:
            event = await ws.receive_json()
            room = clients.get(event.pop("id", None))
            if room and room.peer is ws:
                try:
                    room.queue.put_nowait(event)
                except asyncio.QueueFull:
                    room.queue.get_nowait()
                    room.queue.put_nowait(None)
    except errors:
        pass
    finally:
        if worker is ws:
            worker = None
        for room in list(clients.values()):
            if room.peer is ws:
                if room.queue.full():
                    room.queue.get_nowait()
                room.queue.put_nowait(None)


@app.websocket("/api/beta/live")
async def live(ws: WebSocket):
    if ws.headers.get("origin") != origin:
        await ws.close()
        return
    await ws.accept()
    room = None
    tasks = []
    try:
        key = await asyncio.wait_for(ws.receive_text(), 8)
        if not authorized(key, digests[1:]):
            await ws.close(4403)
            return
        pilot = hashlib.sha256(key.encode()).digest()
        del key
        active = [r for r in clients.values() if r.state in ("live", "ending")]
        if not worker or len(active) >= limit or len(clients) >= 12:
            await ws.close(4429 if worker else 4503)
            return
        if any(r.pilot == pilot for r in active):
            await ws.close(4409)
            return
        room = Room(ws, worker, pilot)
        clients[room.id] = room
        await room.forward("start")
        tasks = [asyncio.create_task(coro) for coro in (room.receive(), room.emit())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except errors:
        pass
    finally:
        if room:
            clients.pop(room.id, None)
        for task in tasks:
            task.cancel()
        # Finish teardown even if the browser leaves while the peer is writing.
        with CancelScope(shield=True):
            await asyncio.gather(*tasks, return_exceptions=True)
            if room:
                with suppress(*errors):
                    await room.forward("cancel")
            with suppress(*errors):
                await ws.close()


app.mount("/", StaticFiles(directory=Path(__file__).with_name("public"), html=True))
