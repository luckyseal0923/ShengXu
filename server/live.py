"""Same-origin, session-bound linear PCM relay. No credentials in URLs."""
import asyncio
import json
import os
import time
from urllib.parse import urlencode

from websockets.asyncio.client import connect
from server import transcription, voice_match
from server.segments import Segmenter

URL = "wss://api.deepgram.com/v1/listen?" + urlencode(dict(
    model="nova-3", language="zh-TW", encoding="linear16", sample_rate=16000,
    channels=1, diarize_model="v1", punctuate="true", interim_results="true",
    endpointing=500, utterance_end_ms=1200, mip_opt_out="true", redact_usage="true",
))

# Updated only on the application's event loop. Each authorized meeting has
# its own stream. Notifications carry no document contents or client hints.
_watchers = {}


def plan_changed(directory):
    event = _watchers.get(directory)
    if event is not None:
        event.set()


async def relay(ws, directory, authorized, *, playback=None):
    changed = _watchers[directory] = asyncio.Event()
    try:
        await _relay(ws, directory, authorized, playback, changed)
    finally:
        if _watchers.get(directory) is changed:
            _watchers.pop(directory, None)


async def _relay(ws, directory, authorized, playback, changed):
    key = os.environ["DEEPGRAM_API_KEY"].strip()
    async with connect(URL, additional_headers={"Authorization": "Token " + key},
                       open_timeout=8, close_timeout=2, compression=None) as upstream:
        active = []
        acknowledged = asyncio.Event()
        acknowledged.set()
        pending = None

        async def configure(terms):
            nonlocal pending
            pending = terms
            acknowledged.clear()
            await upstream.send(json.dumps({"type":"Configure", "keyterms":terms},ensure_ascii=False))

        # Order the initial Configure before the first PCM frame. Subsequent
        # edits coalesce while waiting for the provider's previous reply.
        initial = await asyncio.to_thread(transcription.meeting_keyterms, directory)
        if initial:
            await configure(initial)

        async def updates():
            while True:
                await changed.wait()
                await acknowledged.wait()
                changed.clear()
                if not await asyncio.to_thread(authorized):
                    return
                terms = await asyncio.to_thread(transcription.meeting_keyterms, directory)
                if terms != active:
                    await configure(terms)

        await ws.send_json({"kind": "ready", "health_check": not playback})
        start = time.monotonic()

        async def upload():
            if playback:
                return await playback(ws, upstream, directory, authorized)
            sent = 0
            check_at = start
            probe_at = start
            while True:
                msg = await asyncio.wait_for(ws.receive(), timeout=12)
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("text") == "stop":
                    await upstream.send('{"type":"CloseStream"}')
                    return
                if msg.get("text") == "check":
                    now = time.monotonic()
                    if now < probe_at:
                        continue
                    probe_at = now + 1
                    if not await asyncio.to_thread(authorized):
                        raise ValueError()
                    await ws.send_json({"kind": "health"})
                    continue
                frame = msg.get("bytes")
                if not frame or len(frame) > 16000 or len(frame) % 2:
                    raise ValueError()
                now = time.monotonic()
                if now >= check_at:
                    if not await asyncio.to_thread(authorized):
                        raise ValueError()
                    check_at = now + 10
                sent += len(frame)
                if sent > 32000 * min(28800, now - start + 14):
                    raise ValueError()
                voice_match.observe(directory, sent-len(frame), frame)
                await upstream.send(frame)

        async def download():
            nonlocal active, pending
            parser = Segmenter()
            async for raw in upstream:
                event = json.loads(raw)
                if event.get("type") in ("ConfigureSuccess","ConfigureFailure"):
                    if pending is None:
                        continue
                    ok = event["type"] == "ConfigureSuccess"
                    if ok:
                        active = pending
                    elif pending and event.get("code") == "CONFIGURE_KEYTERM_LIMIT_EXCEEDED" and len(pending)>1:
                        await configure(pending[:len(pending)//2])
                        continue
                    pending = None
                    acknowledged.set()
                    await ws.send_json({"kind":"keyterms","ok":ok,"count":len(active)})
                    continue
                if event.get("type") == "Error":
                    raise ValueError()
                turns, tail = parser.event(event)
                if turns:
                    result = await asyncio.to_thread(transcription.commit_stream, directory, turns)
                    if not result:
                        return
                    count, updated = result
                    await ws.send_json(dict(kind="turns", turns=turns, count=count, updated=updated))
                if tail is not None:
                    await ws.send_json({"kind": "partial", "text": tail})

        jobs = [asyncio.create_task(fn()) for fn in (upload, download, updates)]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
