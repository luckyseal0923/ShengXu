"""Translate bounded LocalGate replies to the existing meeting event format."""
import asyncio
import math

from server import local_models, stream_link, transcription, worker_queue


def decode(result, received, done, floor):
    if result.get("received") != received or result.get("done") is not done:
        raise ValueError("wrong stream position")
    rows = result["turns"]
    draft = result["partial"]
    if not isinstance(rows, list) or len(rows) > 64 or (done and draft is not None):
        raise ValueError("invalid turns")
    checked = worker_queue.validate_turns(rows + ([draft] if draft is not None else []))
    if any(t["end"] > received / 32000 + .002 or t["at"] < floor - .002 for t in checked):
        raise ValueError("invalid sample offset")
    spans = result["resolved"]
    if not isinstance(spans, list) or len(spans) > 256:
        raise ValueError("invalid spans")
    for a, b, speaker in spans:
        if (not all(isinstance(x, (float, int)) and math.isfinite(x) for x in (a,b))
                or not 0 <= a < b <= received / 32000 + .002
                or type(speaker) is not int or not 0 <= speaker < 32):
            raise ValueError("invalid speaker span")
    if checked:
        checked = local_models._traditional(checked)
    return checked[:len(rows)], checked[-1] if draft is not None else None, spans


async def consume(socket, queue, ws, directory, cancelled, remember_partial):
    received = 0
    floor = 0.
    tail = None
    while True:
        try:
            frame = await asyncio.wait_for(queue.get(), 12)
        except asyncio.TimeoutError:
            if cancelled() or await stream_link.exchange(socket, "ping") != {"pong": True}:
                raise ValueError("stream stopped")
            continue
        if cancelled():
            raise ValueError("meeting ended")
        if frame is not None:
            received += len(frame)
        packet = await stream_link.exchange(socket, "finish" if frame is None else frame)
        rows, draft, spans = await asyncio.to_thread(decode, packet, received, frame is None, floor)
        if cancelled():
            raise ValueError("meeting ended")
        if rows:
            # Never save the old draft again if the browser drops after this commit.
            remember_partial(None)
            committed = await asyncio.to_thread(transcription.commit_stream, directory, rows)
            if not committed:
                raise ValueError("meeting closed")
            count, updated = committed
            floor = rows[-1]["end"]
            await ws.send_json({"kind": "turns", "turns": rows, "count": count, "updated": updated})
        if tail != draft:
            tail = draft
            remember_partial(draft)
            await ws.send_json({"kind": "partial", **(draft or {"text": ""})})
        if spans:
            updated = await asyncio.to_thread(transcription.label_stream, directory, spans)
            if updated is not None:
                await ws.send_json({"kind": "refresh", "updated": updated, "phase": "speakers"})
        if frame is None:
            return
        if queue.qsize() > 2:
            await ws.send_json({"kind": "status", "text": "地端串流正在追趕進度，原音持續保存。"})
