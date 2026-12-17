"""Bounded local live PCM: ASR first, provisional speakers later, final pass elsewhere."""
import asyncio
import json
import threading
import time

from server import gemini, local_models, transcription

RATE = 16000
TEXT_BYTES = 6 * RATE * 2
SPEAKER_BYTES = 30 * RATE * 2
MAX_BYTES = 8 * 3600 * RATE * 2
_sessions = set()


async def relay(ws, directory, authorized, *, playback=None):
    if len(_sessions) >= 4:
        raise local_models.Problem("地端即時工作繁忙，請稍後再試。")
    _sessions.add(directory)
    stopped = threading.Event()
    text_queue = asyncio.Queue(maxsize=16)
    speaker_queue = asyncio.Queue(maxsize=3)
    pending = bytearray()
    received = 0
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
            await text_queue.put(bytes(pending[:TEXT_BYTES]))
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
            await text_queue.put(bytes(pending))
            pending.clear()
        await text_queue.put(None)

    async def queue_speakers(start, pcm):
        # Text keeps priority if speaker analysis falls behind. A skipped
        # preview window keeps its text and is covered by the full final pass.
        if speaker_queue.full():
            speaker_queue.get_nowait()
        await speaker_queue.put((start, pcm))

    async def recognize():
        position = 0
        speaker_start = 0
        speaker_pcm = bytearray()
        while True:
            pcm = await text_queue.get()
            if pcm is None:
                if speaker_pcm:
                    await queue_speakers(speaker_start, bytes(speaker_pcm))
                await speaker_queue.put(None)
                return
            if cancelled():
                raise gemini.Problem("即時轉錄已停止。")
            text = await asyncio.to_thread(local_models.live_chunk, directory, pcm, cancelled=cancelled)
            start, end = position / 32000, (position + len(pcm)) / 32000
            position += len(pcm)
            if text.strip():
                turns = [{"at": round(start, 3), "end": round(end, 3), "speaker": None, "text": text.strip()}]
                result = await asyncio.to_thread(transcription.commit_stream, directory, turns)
                if not result:
                    raise gemini.Problem("即時轉錄已停止。")
                count, updated = result
                await ws.send_json({"kind": "turns", "turns": turns, "count": count, "updated": updated})
            speaker_pcm.extend(pcm)
            if len(speaker_pcm) >= SPEAKER_BYTES:
                await queue_speakers(speaker_start, bytes(speaker_pcm))
                speaker_start = position / 32000
                speaker_pcm.clear()

    async def label_speakers():
        while True:
            item = await speaker_queue.get()
            if item is None:
                return
            if cancelled():
                raise gemini.Problem("即時轉錄已停止。")
            start, pcm = item
            try:
                turns = await asyncio.to_thread(local_models.live_chunk, directory, pcm, speakers=True, cancelled=cancelled)
                if not turns:
                    continue
                updated = await asyncio.to_thread(transcription.replace_stream, directory, start,
                    start + len(pcm) / 32000, turns, int(start // 30) + 1)
                if updated is not None:
                    await ws.send_json({"kind": "refresh", "updated": updated, "phase": "speakers"})
            except gemini.Problem:
                if cancelled():
                    raise
                await ws.send_json({"kind": "status", "text": "文字持續辨識中，部分講者標籤將在會後核對。"})

    jobs = []
    try:
        await ws.send_json({"kind": "ready", "provider": "local", "text_seconds": 6, "speaker_seconds": 30})
        jobs = [asyncio.create_task(function()) for function in (upload, recognize, label_speakers)]
        # A failed consumer must unblock a producer waiting on a full queue.
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_EXCEPTION)
        for job in done:
            job.result()
    finally:
        stopped.set()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        _sessions.discard(directory)
