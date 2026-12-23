"""Outbound worker bridge. One occupied connection belongs to exactly one meeting."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
import threading
from urllib.parse import urlsplit

from websockets.asyncio.client import connect

from server import localgate, worker_queue


_linked = False


def enabled():
    # With no site override, only an authenticated, opted-in Mac can
    # activate streaming. A temporary disconnect must not revive per-frame calls.
    flag = os.getenv("SHENGXU_AUDIO_STREAM")
    return flag == "1" or (flag is None and _linked and worker_queue.enabled())


def available():
    return not worker_queue.enabled() or bool(_idle)


class _Connect(connect):
    def process_redirect(self, exc):
        # Never follow redirects carrying the worker or model credential.
        return exc


def _open(base, path, headers):
    url = urlsplit(base)
    if url.scheme == "https":
        scheme = "wss"
    elif url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"):
        scheme = "ws"
    else:
        raise ValueError("secure endpoint required")
    return _Connect(scheme + "://" + url.netloc + path, additional_headers=headers,
                    proxy=None, compression=None, max_size=512*1024, max_queue=4,
                    open_timeout=6, close_timeout=2)


def gateway():
    base, headers = localgate.configuration()
    return _open(base, "/v1/audio/stream", headers)


# The application already requires one ASGI process. Only its event loop mutates this set.
_idle = set()


class _Slot:
    def __init__(self, ws):
        self.ws = ws
        self.replies = asyncio.Queue(maxsize=2)
        self.closed = False

    async def send(self, msg):
        if self.closed:
            raise ConnectionError()
        if isinstance(msg, bytes):
            await self.ws.send_bytes(msg)
        else:
            await self.ws.send_text(msg)

    async def recv(self):
        if self.closed:
            raise ConnectionError()
        msg = await self.replies.get()
        if msg is None:
            raise ConnectionError()
        return msg


async def worker_socket(ws):
    global _linked
    from fastapi import HTTPException, WebSocketDisconnect
    slot = _Slot(ws)
    try:
        if os.getenv("SHENGXU_AUDIO_STREAM") not in (None, "1") or "origin" in ws.headers or _idle:
            raise ValueError()
        worker_queue.authorize(ws)
        await ws.accept()
        _linked = True
        _idle.add(slot)
        while True:
            msg = await ws.receive_text()
            if slot in _idle or len(msg) > 512*1024 or slot.replies.full():
                break
            slot.replies.put_nowait(msg)
    except (HTTPException, WebSocketDisconnect, ValueError, RuntimeError, OSError, KeyError):
        pass
    finally:
        _idle.discard(slot)
        slot.closed = True
        if not slot.replies.full():
            slot.replies.put_nowait(None)
        try:
            await ws.close()
        except (RuntimeError, OSError, WebSocketDisconnect):
            pass


@asynccontextmanager
async def channel():
    if not worker_queue.enabled():
        async with gateway() as ws:
            yield ws
        return
    if not _idle:
        raise ConnectionError("No available streaming worker")
    slot = _idle.pop()
    try:
        yield slot
    finally:
        slot.closed = True
        try:
            await slot.ws.close()
        except (RuntimeError, OSError):
            pass


async def exchange(ws, data, timeout=38):
    await asyncio.wait_for(ws.send(data), 5)
    raw = await asyncio.wait_for(ws.recv(), timeout)
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("invalid stream packet")
    return result


@asynccontextmanager
async def session(model):
    async with channel() as socket:
        hello = json.dumps({"protocol": 1, "asr": model})
        if await exchange(socket, hello, 10) != {"ready": True, "protocol": 1}:
            raise ValueError("stream unavailable")
        yield socket


async def _bridge(config):
    headers = {"Authorization": "Bearer " + config["token"]}
    async with _open(config["server_url"], "/api/local-worker/audio-stream", headers) as site:
        hello = await site.recv()
        if not isinstance(hello, str) or len(hello) > 1024:
            return
        async with gateway() as gate:
            await gate.send(hello)
            await site.send(await asyncio.wait_for(gate.recv(), 9))
            async for frame in site:
                if isinstance(frame, bytes):
                    if not 0 < len(frame) <= 32000 or len(frame) % 2:
                        return
                elif frame not in ("ping", "finish"):
                    return
                await gate.send(frame)
                await site.send(await asyncio.wait_for(gate.recv(), 36))
                if frame == "finish":
                    return


async def maintain(worker):
    async def loop():
        while not worker.stopping:
            try:
                await _bridge(worker.config)
                await asyncio.sleep(.25)
            except Exception:
                # Never write request headers, transcript data or exception bodies to logs.
                await asyncio.sleep(5)
    n = worker.config["audio_stream_slots"]
    tasks = [asyncio.create_task(loop()) for _ in range(n)]
    try:
        while not worker.stopping:
            await asyncio.sleep(.25)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def start(worker):
    count = worker.config.get("audio_stream_slots", 0)
    if type(count) is not int or not 0 <= count <= 1:
        raise ValueError("audio_stream_slots must be 0 or 1")
    if count:
        thread = threading.Thread(target=lambda: asyncio.run(maintain(worker)),
                                  name="audio-stream", daemon=True)
        thread.start()
        return thread
