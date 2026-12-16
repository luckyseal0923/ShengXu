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
    endpointing=500, utterance_end_ms=1200, mip_opt_out="true",
))


async def relay(ws, directory, authorized, *, playback=None):
    key = os.environ["DEEPGRAM_API_KEY"].strip()
    async with connect(URL, additional_headers={"Authorization": "Token " + key},
                       open_timeout=8, close_timeout=2, compression=None) as upstream:
        await ws.send_json({"kind": "ready"})
        start = time.monotonic()

        async def upload():
            if playback:
                return await playback(ws, upstream, directory, authorized)
            sent = 0
            check_at = start
            while True:
                msg = await asyncio.wait_for(ws.receive(), timeout=12)
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("text") == "stop":
                    await upstream.send('{"type":"CloseStream"}')
                    return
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
            parser = Segmenter()
            async for raw in upstream:
                event = json.loads(raw)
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

        jobs = [asyncio.create_task(fn()) for fn in (upload, download)]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
