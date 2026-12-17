"""Bounded local PCM with continuous speaker tracking and labeled text updates."""
import asyncio
import json
import threading
import time

from server import gemini, local_models, transcription
from server.local_speakers import Tracker
from server.local_speakers import unit
from server.local_captions import Captions

RATE = 16000
TEXT_BYTES = 3 * RATE * 2
CONTEXT_BYTES = 5 * RATE * 2
MAX_BYTES = 8 * 3600 * RATE * 2
_sessions = set()


async def relay(ws, directory, authorized, *, playback=None):
    if len(_sessions) >= 4:
        raise local_models.Problem("地端即時工作繁忙，請稍後再試。")
    _sessions.add(directory)
    stopped = threading.Event()
    queue = asyncio.Queue(maxsize=10)
    tracker = Tracker()
    captions = Captions()
    pending = bytearray()
    received = 0
    last_partial = None
    started = time.monotonic()

    def cancelled():
        if stopped.is_set():
            return True
        try:
            return not authorized()
        except (OSError, ValueError):
            return True

    async def accept(pcm):
        nonlocal received
        if not pcm or len(pcm) > 16000 or len(pcm) % 2 or received + len(pcm) > MAX_BYTES:
            raise ValueError("Invalid PCM")
        received += len(pcm)
        pending.extend(pcm)
        while len(pending) >= TEXT_BYTES:
            await queue.put(bytes(pending[:TEXT_BYTES]))
            del pending[:TEXT_BYTES]

    class Sink:
        async def send(self, data):
            if isinstance(data, bytes):
                await accept(data)
            elif json.loads(data).get("type") not in ("KeepAlive", "CloseStream"):
                raise ValueError("Invalid playback control")

    async def upload():
        if playback:
            await playback(ws, Sink(), directory, authorized)
        else:
            check_at = started
            while True:
                message = await asyncio.wait_for(ws.receive(), timeout=12)
                if message["type"] == "websocket.disconnect" or message.get("text") == "stop":
                    break
                now = time.monotonic()
                if now >= check_at:
                    if not await asyncio.to_thread(authorized):
                        raise ValueError("Stream stopped")
                    check_at = now + 10
                pcm = message.get("bytes")
                if not pcm or received + len(pcm) > 32000 * min(28800, now - started + 14):
                    raise ValueError("Audio sent too quickly")
                await accept(pcm)
        if pending:
            await queue.put(bytes(pending))
            pending.clear()
        await queue.put(None)

    async def warm():
        try:
            await asyncio.to_thread(local_models.warmup, directory, cancelled=cancelled)
        except gemini.Problem:
            pass

    async def recognize():
        position, context, warned, cache = 0, b"", False, {}

        async def caption(action):
            nonlocal last_partial
            if not action:
                return
            if not action['final'] and queue.qsize():
                return
            key = action['at'], action['end']
            if key not in cache:
                cache[key] = await asyncio.to_thread(local_models.live_chunk, directory,
                                                     action['pcm'], cancelled=cancelled)
            text = cache[key]
            if len(cache) > 4:
                del cache[next(iter(cache))]
            if action['final']:
                if text.strip():
                    turns = [{k: action[k] for k in ('at', 'end', 'speaker')}]
                    turns[0]['text'] = text.strip()
                    committed = await asyncio.to_thread(transcription.commit_stream, directory, turns)
                    if not committed:
                        raise gemini.Problem("即時轉錄已停止。")
                    count, updated = committed
                    last_partial = None
                    await ws.send_json({"kind": "turns", "turns": turns, "count": count, "updated": updated})
                await ws.send_json({"kind": "partial", "text": ""})
            else:
                last_partial = {"at": action['at'], "end": action['end'],
                                "speaker": action['speaker'], "text": text}
                await ws.send_json({"kind": "partial", "text": text, "speaker": action['speaker'],
                                    "at": action['at'], "end": action['end']})

        while True:
            pcm = await queue.get()
            if pcm is None:
                await caption(captions.finish())
                return
            if cancelled():
                raise gemini.Problem("即時轉錄已停止。")
            start = (position - len(context)) / 32000
            boundary = position / 32000
            result = await asyncio.to_thread(local_models.live_speakers, directory, context + pcm,
                prefix=len(context) / 32000, cancelled=cancelled, recognition=False)
            if cancelled():
                raise gemini.Problem("即時轉錄已停止。")
            local = [{"at": a, "end": b, "speaker": v['speaker'], "text": ""}
                     for v in result['voices'] for a, b in v['spans']]
            turns = tracker.apply({**result, "turns": local}, start, boundary)
            vectors = [unit(v['embedding']) for v in result['voices'] for _ in v['spans']]
            for turn, vector in zip(turns, vectors):
                turn['vector'] = vector
            if result['speaker_error'] and not turns:
                from array import array
                samples = array('h', pcm)
                if samples and sum(x*x for x in samples) / len(samples) > 100 ** 2:
                    turns = [{"at": boundary, "end": boundary + len(pcm) / 32000,
                              "speaker": None, "vector": None}]
            position += len(pcm)
            context = (context + pcm)[-CONTEXT_BYTES:]
            captions.resolve(tracker.resolved)
            actions = captions.append(pcm, turns, lambda key, row: row['vector'] is not None and
                                      tracker.score(key, row['vector']) < .48)
            for action in actions:
                await caption(action)
            if tracker.resolved:
                updated = await asyncio.to_thread(transcription.label_stream, directory, tracker.resolved)
                if updated is not None:
                    await ws.send_json({"kind": "refresh", "updated": updated, "phase": "speakers"})
            if result["speaker_error"] and not warned:
                warned = True
                await ws.send_json({"kind": "status", "text": "文字持續辨識中，部分講者待確認，會後再校正全稿。"})
            if queue.qsize() > 2:
                await ws.send_json({"kind": "status", "text": "地端辨識稍有延遲，正在依序補上文字與講者；原音持續保存。"})

    jobs = []
    try:
        await ws.send_json({"kind": "ready", "provider": "local", "text_seconds": 3,
                            "speaker_seconds": 3, "stream_speakers": True, "sentence_stream": True})
        jobs = [asyncio.create_task(function()) for function in (warm, upload, recognize)]
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_EXCEPTION)
        for job in done:
            job.result()
    finally:
        stopped.set()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        try:
            if last_partial and last_partial['text'].strip():
                await asyncio.to_thread(transcription.commit_stream, directory, [last_partial])
        finally:
            tracker.close()
            captions.clear()
            pending.clear()
            _sessions.discard(directory)
