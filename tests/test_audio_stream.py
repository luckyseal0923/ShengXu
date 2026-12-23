import asyncio
import json
import os
import socket
import threading
import time
from contextlib import asynccontextmanager, contextmanager, nullcontext
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import uvicorn
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import stream_link, stream_session, local_live, transcription, local_models, stream_gateway
from server.stream_engine import SECOND, StreamEngine, clean_audio


async def sample(kind, pcm):
    if kind == "speaker_embedding":
        return {"embedding": [1., 0.]}
    if kind == "transcription":
        return {"text": "今天開會"}
    a = {"speaker": 8, "start": 0., "end": len(pcm)/SECOND}
    return {"exclusive_segments": [a], "segments": [a]}


class EngineChecks(IsolatedAsyncioTestCase):
    async def test_interrupted_connection_preserves_draft_without_resending_audio(self):
        @asynccontextmanager
        async def session(model):
            yield object()
        async def play(ws, sink, directory, allowed):
            for _ in range(4):
                await sink.send(bytes(SECOND//2))
        engine = StreamEngine(sample)
        packet = await engine.feed(bytes(SECOND))
        exchange = AsyncMock(side_effect=[packet, ConnectionError()])
        with patch.dict(os.environ, SHENGXU_AUDIO_STREAM="1"), \
                patch.object(stream_link, "session", session), \
                patch.object(stream_link, "exchange", exchange), \
                patch.object(local_models, "asr_model", return_value="test"), \
                patch.object(transcription, "commit_stream") as commit:
            with self.assertRaises(ConnectionError):
                await local_live.relay(AsyncMock(), "d", lambda: True, playback=play)
            self.assertEqual(exchange.await_count, 2)
            commit.assert_called_once_with("d", [packet["partial"]])
            self.assertNotIn("d", local_live._sessions)

    async def test_ten_minutes_one_meeting_bounded_history(self):
        engine = StreamEngine(sample)
        rows = []
        block = bytes(SECOND)
        for i in range(600):
            reply = await engine.feed(block)
            rows.extend(reply["turns"])
            self.assertLessEqual(len(engine.history), 7*SECOND)
            self.assertLessEqual(len(engine.captions.audio), 25*SECOND)
        rows.extend((await engine.feed(None))["turns"])
        self.assertEqual(rows[0]["at"], 0)
        self.assertEqual(rows[-1]["end"], 600)
        self.assertTrue(all(a["end"] == b["at"] for a,b in zip(rows, rows[1:])))
        self.assertEqual({r["speaker"] for r in rows}, {0})

    async def test_single_session_and_short_tail(self):
        engine = StreamEngine(sample)
        heads = []
        for i in range(8):
            reply = await engine.feed(bytes(SECOND))
            self.assertEqual(reply["received"], (i+1)*SECOND)
            heads.append(reply["partial"])
        self.assertIsNone(heads[0]["speaker"])
        self.assertEqual(heads[-1]["speaker"], 0)
        await engine.feed(bytes(8000))
        end = await engine.feed(None)
        self.assertTrue(end["done"])
        self.assertEqual(end["turns"], [dict(at=0., end=8.25, text="今天開會", speaker=0)])
        self.assertIsNone(end["partial"])
        with self.assertRaises(ValueError):
            await engine.feed(bytes(SECOND))
        engine.clear()
        self.assertFalse(engine.history or engine.tracker.profiles or engine.captions.audio)

    async def test_pause_closes_sentence_without_duplicates(self):
        async def pauses(kind, data):
            if kind == "segmentation" and len(data) >= 3*SECOND:
                return {"exclusive_segments": []}
            return await sample(kind, data)
        engine = StreamEngine(pauses)
        replies = [await engine.feed(bytes(SECOND)) for _ in range(5)]
        self.assertEqual(sum(len(r["turns"]) for r in replies), 1)
        self.assertEqual(replies[2]["turns"][0]["end"], 2)
        self.assertEqual((await engine.feed(None))["turns"], [])

    async def test_audio_bounds_and_response_offsets(self):
        engine = StreamEngine(sample)
        for frame in (b"", b"x", bytes(SECOND+2)):
            with self.assertRaises(ValueError):
                await engine.feed(frame)
        result = await engine.feed(bytes(SECOND//2))
        with self.assertRaises(ValueError):
            await engine.feed(bytes(SECOND))
        with self.assertRaises(ValueError):
            stream_session.decode(result, SECOND, False, 0)
        result["partial"]["end"] = 10.
        with self.assertRaises(ValueError):
            stream_session.decode(result, SECOND//2, False, 0)

    async def test_overlap_not_used_for_voice(self):
        span = {"start":0., "end":2., "speaker":2}
        data = clean_audio(bytes(SECOND*2), span, [dict(start=.5,end=1.5,speaker=3)])
        self.assertEqual(len(data), SECOND)


@contextmanager
def listening(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    service = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", ws="websockets-sansio"))
    thread = threading.Thread(target=service.run, kwargs={"sockets":[sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic()+5
        while not service.started:
            if time.monotonic() > deadline:
                raise TimeoutError("local test server")
            time.sleep(.01)
        yield "http://127.0.0.1:" + str(sock.getsockname()[1])
    finally:
        service.should_exit = True
        thread.join(5)
        sock.close()


class GatewayChecks(TestCase):
    def test_recheck_permission_on_ping_and_close_interrupted(self):
        events, permissions = [], {"asr", "speaker", "voice"}
        async def models():
            return [dict(name=k, kind=v, eligible=True) for k,v in
                    zip(("asr","speaker","voice"), ("transcription","diarization","speaker_embedding"))]
        def reserve(*args):
            events.append("reserved")
            return 7
        def finish(request_id, status, *args, **kwargs):
            events.append((request_id, status))
        gate = SimpleNamespace(app=FastAPI(), api_user=lambda ws: dict(key_id=2),
            speech=SimpleNamespace(PYANNOTE="speaker",CAMPPLUS="voice"),
            db=lambda: nullcontext(SimpleNamespace(execute=lambda *args: None)),
            policy_allows=lambda db,key,name: name in permissions,
            reserve=reserve, finish=finish, installed_models=models)
        stream_gateway.install(gate)
        async def loopback(scope, receive, send):
            await gate.app(dict(scope, client=("127.0.0.1", 1234)), receive, send)
        with TestClient(loopback) as client, patch.dict(os.environ, LOCALGATE_STREAM_KEY_IDS="2"):
            for headers in ({"origin":"https://testserver"}, {"x-forwarded-for":"127.0.0.1"}):
                with self.assertRaises(WebSocketDisconnect), client.websocket_connect(stream_gateway.PATH, headers=headers):
                    pass
            with client.websocket_connect(stream_gateway.PATH) as ws:
                ws.send_json(dict(protocol=1, asr="asr"))
                self.assertTrue(ws.receive_json()["ready"])
                ws.send_text("ping")
                self.assertTrue(ws.receive_json()["pong"])
                permissions.remove("voice")
                ws.send_text("ping")
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
            self.assertEqual(events, ["reserved", (7, "interrupted")])


class BridgeChecks(TestCase):
    def test_mac_opt_in_and_explicit_site_disable(self):
        with patch.dict(os.environ, SHENGXU_LOCAL_TRANSPORT="worker"), patch.object(stream_link, "_linked", False):
            os.environ.pop("SHENGXU_AUDIO_STREAM", None)
            self.assertFalse(stream_link.enabled())
            stream_link._linked = True
            self.assertTrue(stream_link.enabled())
            os.environ["SHENGXU_AUDIO_STREAM"] = "0"
            self.assertFalse(stream_link.enabled())
        with self.assertRaises(ValueError):
            stream_link.start(SimpleNamespace(config={"audio_stream_slots": 2}))

    def test_busy_or_offline_never_calls_legacy_models(self):
        for busy in (True, False):
            ws = AsyncMock()
            with patch.dict(os.environ, SHENGXU_AUDIO_STREAM="1", SHENGXU_LOCAL_TRANSPORT="worker"), \
                    patch.object(local_live, "_sessions", {"first"} if busy else set()), \
                    patch.object(stream_link, "_idle", set()):
                asyncio.run(local_live.relay(ws, "second", lambda: True))
                ws.send_json.assert_awaited_once_with({"kind": "stream_busy" if busy else "stream_offline"})
                self.assertNotIn("second", local_live._sessions)

    def test_worker_requires_token_and_switch(self):
        app = FastAPI()
        @app.websocket("/stream")
        async def link(ws: WebSocket):
            await stream_link.worker_socket(ws)
        with TestClient(app) as c, patch.dict(os.environ, SHENGXU_WORKER_TOKEN="t"*40,
                                               SHENGXU_LOCAL_TRANSPORT="worker"):
            for flag, headers in (("1",{}), ("0",{"authorization":"Bearer "+"t"*40}),
                                  ("1",{"authorization":"Bearer "+"t"*40,"origin":"https://testserver"})):
                with patch.dict(os.environ, SHENGXU_AUDIO_STREAM=flag), self.assertRaises(WebSocketDisconnect):
                    with c.websocket_connect("/stream", headers=headers):
                        pass

    def test_real_websockets_one_session_per_recording_and_playback(self):
        gate = FastAPI()
        runs, frames, messages, commits = [], [], [], []
        @gate.websocket("/v1/audio/stream")
        async def receive(ws: WebSocket):
            await ws.accept()
            runs.append((ws.headers["authorization"], await ws.receive_json()))
            await ws.send_json(dict(protocol=1, ready=True))
            engine = StreamEngine(sample)
            try:
                while True:
                    packet = await ws.receive()
                    if packet.get("text") == "finish":
                        await ws.send_json(await engine.feed(None))
                        break
                    frames.append(packet["bytes"])
                    await ws.send_json(await engine.feed(packet["bytes"]))
            finally:
                engine.clear()
                await ws.close()
        site = FastAPI()
        @site.websocket("/api/local-worker/audio-stream")
        async def slot(ws: WebSocket):
            await stream_link.worker_socket(ws)
        @site.websocket("/live")
        async def live(ws: WebSocket, simulation: bool = False):
            await ws.accept()
            async def playback(ws, sink, d, allowed):
                for i in range(5):
                    await sink.send(bytes([i])*16000)
            await local_live.relay(ws, "test", lambda: True, playback=playback if simulation else None)
            await ws.close()
        def save(d,rows):
            commits.extend(rows)
            return len(commits), time.time()
        from websockets.sync.client import connect
        with listening(gate) as base, listening(site) as url, patch.dict(os.environ,
                SHENGXU_WORKER_TOKEN="t"*40, SHENGXU_AUDIO_STREAM="1", SHENGXU_LOCAL_TRANSPORT="worker",
                SHENGXU_LOCALGATE_KEY="lg_"+"g"*40, SHENGXU_LOCALGATE_URL=base), \
                patch.object(local_models,"asr_model",return_value="local-test"), \
                patch.object(transcription,"commit_stream",side_effect=save), \
                patch.object(transcription,"label_stream",return_value=None), \
                patch.object(local_models,"live_speakers",side_effect=AssertionError("legacy scan")), \
                patch.object(local_models,"live_chunk",side_effect=AssertionError("legacy ASR")):
            worker = SimpleNamespace(config=dict(audio_stream_slots=1,server_url=url,token="t"*40), stopping=False)
            thread = stream_link.start(worker)
            try:
                for sim in (False, True):
                    deadline = time.monotonic()+5
                    while not stream_link._idle and time.monotonic()<deadline:
                        time.sleep(.02)
                    self.assertTrue(stream_link._idle)
                    with connect(url.replace("http:", "ws:")+"/live?simulation="+str(int(sim)),proxy=None) as ws:
                        self.assertTrue(json.loads(ws.recv(timeout=5))["continuous"])
                        if not sim:
                            with connect(url.replace("http:", "ws:")+"/live",proxy=None) as other:
                                self.assertEqual(json.loads(other.recv(timeout=5)), {"kind":"stream_busy"})
                            for i in range(5):
                                ws.send(bytes([i])*16000)
                            ws.send("stop")
                        for packet in ws:
                            messages.append(json.loads(packet))
                self.assertEqual(len(runs), 2)
                self.assertTrue(all(key=="Bearer lg_"+"g"*40 and msg==dict(protocol=1,asr="local-test")
                                    for key,msg in runs))
                self.assertEqual(b"".join(frames), b"".join(bytes([i])*16000 for i in range(5))*2)
                self.assertEqual([r["end"] for r in commits], [2.5,2.5])
                self.assertGreaterEqual(sum(x["kind"]=="partial" and bool(x["text"]) for x in messages),2)
            finally:
                worker.stopping = True
                thread.join(5)
