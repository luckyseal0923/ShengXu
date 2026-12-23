"""Bounded local PCM with continuous speaker tracking and labeled text updates."""
import asyncio
from contextlib import AsyncExitStack
import json
import threading
import time

from server import gemini, local_models, transcription, voice_match
from server.local_speakers import Tracker
from server.local_speakers import unit
from server.local_captions import Captions
from server import stream_link, stream_session

RATE = 16000
TEXT_BYTES = RATE * 2
CONTEXT_BYTES = 7 * RATE * 2
REFINE_SECONDS = 3
MAX_BYTES = 8 * 3600 * RATE * 2
_sessions = set()


async def relay(ws, directory, authorized, *, playback=None):
    # Reserve synchronously on the site's event loop, before any model call.
    if stream_link.enabled() and (_sessions or not stream_link.available()):
        await ws.send_json({"kind": "stream_busy" if _sessions else "stream_offline"})
        return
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

    def remember_partial(row):
        nonlocal last_partial
        last_partial = row

    async def accept(pcm):
        nonlocal received
        if not pcm or len(pcm) > 16000 or len(pcm) % 2 or received + len(pcm) > MAX_BYTES:
            raise ValueError("Invalid PCM")
        if not playback:
            voice_match.observe(directory, received, pcm)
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
            probe_at = started
            while True:
                message = await asyncio.wait_for(ws.receive(), timeout=12)
                if message["type"] == "websocket.disconnect" or message.get("text") == "stop":
                    break
                now = time.monotonic()
                if message.get("text") == "check":
                    if now < probe_at:
                        continue
                    probe_at = now + 1
                    if not await asyncio.to_thread(authorized):
                        raise ValueError("Stream stopped")
                    await ws.send_json({"kind": "health"})
                    continue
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
            await asyncio.to_thread(local_models.prewarm, local_models.asr_model(directory))
        except (gemini.Problem, TimeoutError):
            pass

    async def recognize():
        position, context, warned, cache = 0, b"", False, {}
        last_deep, previous_speaker = -3., None

        async def caption(action, *, preview=False):
            nonlocal last_partial, previous_speaker
            if not action:
                return
            fresh = last_partial is None or last_partial['at'] != action['at']
            if (not action['final'] and last_partial and action['at'] < last_partial['at'] - .35
                    and action['speaker'] != (last_partial['speaker'] if last_partial['speaker'] is not None else last_partial.get('hint'))):
                return
            if (preview or not action['final']) and fresh and len(action['pcm']) < (.2 if preview else .3) * 32000:
                return
            if not preview and not action['final'] and not fresh and action['end'] - last_partial['end'] < REFINE_SECONDS:
                if action['speaker'] != last_partial['speaker']:
                    last_partial['speaker'] = action['speaker']
                    await ws.send_json({"kind": "partial", **last_partial, "hint": action.get('hint')})
                return
            key = action['at'], action['end']
            if key not in cache:
                cache[key] = await asyncio.to_thread(local_models.live_chunk, directory,
                                                     action['pcm'], cancelled=cancelled)
            text = cache[key]
            if len(cache) > 4:
                del cache[next(iter(cache))]
            if action['final'] and not preview:
                if action['speaker'] is None and action['end'] - action['at'] >= 2:
                    try:
                        vector = await asyncio.to_thread(local_models.signature, directory, action['pcm'], cancelled=cancelled)
                        action['speaker'] = tracker.confirm(vector, action['at'], action['end'])
                        if action['speaker'] is not None:
                            previous_speaker = action['speaker']
                    except gemini.Problem:
                        pass
                close_tail = last_partial is None or last_partial['at'] == action['at']
                if text.strip():
                    turns = [{k: action[k] for k in ('at', 'end', 'speaker')}]
                    turns[0]['text'] = text.strip()
                    committed = await asyncio.to_thread(transcription.commit_stream, directory, turns)
                    if not committed:
                        raise gemini.Problem("即時轉錄已停止。")
                    count, updated = committed
                    if close_tail:
                        last_partial = None
                    await ws.send_json({"kind": "turns", "turns": turns, "count": count, "updated": updated})
                if close_tail:
                    await ws.send_json({"kind": "partial", "text": ""})
            else:
                last_partial = {"at": action['at'], "end": action['end'],
                                "speaker": action['speaker'], "hint": action.get('hint'), "text": text}
                await ws.send_json({"kind": "partial", "text": text, "speaker": action['speaker'],
                                    "hint": action.get('hint'), "at": action['at'], "end": action['end']})

        while True:
            pcm = await queue.get()
            if pcm is None:
                await caption(captions.finish())
                return
            if cancelled():
                raise gemini.Problem("即時轉錄已停止。")
            start = (position - len(context)) / 32000
            boundary = position / 32000
            anchors = [[max(0., a-start), min(boundary-start, b-start)] for a, b, key in tracker.history
                       if min(boundary, b) - max(start, a) >= .35]
            known = []
            if boundary - last_deep < REFINE_SECONDS:
                known = anchors
            else:
                last_deep = boundary
            window_pcm = context + pcm
            result = await asyncio.to_thread(local_models.live_speakers, directory, window_pcm,
                prefix=len(context) / 32000, cancelled=cancelled, recognition='head', known=known,
                anchors=anchors, shown=last_partial['at']-start if last_partial else None)
            if cancelled():
                raise gemini.Problem("即時轉錄已停止。")
            local = [{"at": a, "end": b, "speaker": v['speaker'], "local_speaker": v['speaker'], "text": ""}
                     for v in result['voices'] for a, b in v['spans']]
            turns = tracker.apply({**result, "turns": local}, start, boundary)
            vectors = [unit(v['embedding']) for v in result['voices'] for _ in v['spans']]
            for turn, vector in zip(turns, vectors):
                turn['vector'] = vector
                turn['hint'] = tracker.hint(vector, previous_speaker) if turn['speaker'] is None else None
                if turn['speaker'] is not None:
                    previous_speaker = turn['speaker']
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
            labels = {row['local_speaker']: row for row in turns if 'local_speaker' in row}
            for quick in result['turns']:
                row = labels.get(quick['speaker'])
                if not row:
                    continue
                at, end = round(start + quick['at'], 3), round(start + quick['end'], 3)
                if last_partial and abs(at - last_partial['at']) < .65:
                    continue
                if captions.draft and row['speaker'] is not None and row['speaker'] == captions.draft['speaker'] and captions.draft['at'] < at - .65:
                    continue
                hint = row.get('hint')
                if row['speaker'] is None and captions.draft and captions.draft['speaker'] is not None:
                    hint = len(tracker.profiles) if len(tracker.profiles) < 32 else hint
                cache[at, end] = quick['text']
                await caption({'at': at, 'end': end, 'speaker': row['speaker'], 'hint': hint,
                               'pcm': window_pcm[round(quick['at'] * RATE) * 2:round(quick['end'] * RATE) * 2],
                               'final': False}, preview=True)
            if actions and last_partial and actions[-1]['at'] != last_partial['at']:
                await caption(actions[-1], preview=True)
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
    links = AsyncExitStack()
    try:
        continuous = stream_link.enabled()
        if continuous:
            socket = await links.enter_async_context(stream_link.session(local_models.asr_model(directory)))
            if cancelled():
                return
        await ws.send_json({"kind": "ready", "provider": "local", "health_check": not playback, "text_seconds": 1,
                            "continuous": continuous,
                            "speaker_seconds": 1, "stream_speakers": True, "sentence_stream": True, "adaptive_stream": True})
        jobs = [asyncio.create_task(upload())]
        if continuous:
            jobs.append(asyncio.create_task(stream_session.consume(
                socket, queue, ws, directory, cancelled, remember_partial)))
        else:
            jobs.extend(asyncio.create_task(function()) for function in (warm, recognize))
        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_EXCEPTION)
        for job in done:
            job.result()
    finally:
        stopped.set()
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        try:
            await links.aclose()
            if last_partial and last_partial['text'].strip() and (not continuous or authorized()):
                await asyncio.to_thread(transcription.commit_stream, directory, [last_partial])
        finally:
            tracker.close()
            captions.clear()
            pending.clear()
            _sessions.discard(directory)
