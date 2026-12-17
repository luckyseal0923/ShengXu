import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import gemini, live, local_live, local_models, marks, transcription
from server.sessions import Sessions


def wav(seconds=12):
    data = io.BytesIO()
    with wave.open(data, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        audio.writeframes(bytes(32000 * seconds))
    return data.getvalue()


class LocalLive(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.enterContext(patch.dict(os.environ, SHENGXU_DATA=self.temp, SHENGXU_TOKEN="local-live-test-only",
                                    DEEPGRAM_API_KEY="", GEMINI_API_KEY="", SHENGXU_LOCAL_TRANSPORT="direct"))
        from server import app
        self.app = app
        self.sessions = Sessions(self.root, "local-live-test-only")
        self.enterContext(patch.multiple(app, DATA=self.root, sessions=self.sessions))
        self.tab = self.sessions.issue(False)[0]
        self.ready = self.enterContext(patch.object(local_models, "settings", return_value={
            "configured": True, "summary": True, "message": "Mac 已連線"}))
        self.cloud = self.enterContext(patch.object(live, "connect", side_effect=AssertionError("cloud websocket")))
        self.cloud_asr = self.enterContext(patch.object(transcription, "deepgram", side_effect=AssertionError("cloud ASR")))
        self.cloud_notes = self.enterContext(patch.object(gemini, "summarize", side_effect=AssertionError("cloud summary")))
        self.client = self.enterContext(TestClient(app.app, base_url="https://testserver",
            headers={"x-shengxu-session": self.tab}))
        self.origin = {"origin": "https://testserver"}
        response = self.client.post("/api/meetings?provider=local&transcribe=true&stream=true")
        self.assertEqual(response.status_code, 200, response.text)
        self.meeting = response.json()
        self.directory = self.root / self.meeting["id"]
        self.base = "/api/meetings/" + self.meeting["id"]

    def send(self, ws, seconds):
        for _ in range(seconds * 2):
            ws.send_bytes(bytes(16000))

    def test_text_precedes_speakers_then_final_realigns_without_losing_marks(self):
        started, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        count = 0

        def chunk(directory, pcm, *, speakers=False, cancelled=None):
            nonlocal count
            if speakers:
                started.set()
                if not release.wait(4):
                    raise AssertionError("speaker test was not released")
                return [{"at": 0., "end": 6., "speaker": 0, "text": "講者暫稿甲"},
                        {"at": 6., "end": 12., "speaker": 1, "text": "講者暫稿乙"}]
            count += 1
            return "先出的文字" + str(count)

        with patch.object(local_models, "live_chunk", side_effect=chunk), \
                patch.object(local_live, "SPEAKER_BYTES", 12 * 32000):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                ready = ws.receive_json()
                self.assertEqual((ready["kind"], ready["provider"]), ("ready", "local"))
                self.send(ws, 6)
                text = ws.receive_json()
                self.assertEqual(text["turns"][0]["speaker"], None)
                self.assertEqual(text["turns"][0]["text"], "先出的文字1")
                mark = {"id": "a" * 32, "tag": "重點", "spans": [{"start": 1., "end": 2.}]}
                self.client.post(self.base + "/marks", json=mark).raise_for_status()
                self.send(ws, 6)
                self.assertEqual(ws.receive_json()["count"], 2)
                self.assertTrue(started.wait(2))
                self.assertTrue(all(row["speaker"] is None for row in transcription.status(self.directory)["turns"]))
                release.set()
                self.assertEqual(ws.receive_json()["phase"], "speakers")
                rows = transcription.status(self.directory)["turns"]
                self.assertEqual([row["speaker"] for row in rows], [0, 1])
                self.assertTrue(all(row["part"] == 1 for row in rows))
                ws.send_text("stop")
        final = [{"at": 0., "end": 12., "speaker": 2, "text": "整場校正後的全稿"}]
        with patch.object(local_models, "_infer", return_value=final) as infer:
            self.client.put(self.base + "/parts/0?last=true", content=wav()).raise_for_status()
            self.client.post(self.base + "/finish", json={"expected": 1, "mime": "audio/wav"}).raise_for_status()
            transcription._local_pool.submit(lambda: None).result(8)
            infer.assert_called_once()
        data = self.client.get(self.base + "/transcription").json()
        self.assertTrue(data["final"])
        self.assertEqual(data["turns"], final)
        self.assertEqual(marks.align(data["marks"]["items"], data["turns"])[0]["refs"], [1])
        self.cloud.assert_not_called()
        self.cloud_asr.assert_not_called()
        self.cloud_notes.assert_not_called()

    def test_short_tail_is_flushed_and_label_failure_keeps_the_text(self):
        def chunk(directory, pcm, *, speakers=False, cancelled=None):
            if speakers:
                raise gemini.Problem("speaker offline")
            self.assertEqual(len(pcm), 2 * 32000)
            return "最後兩秒"
        with patch.object(local_models, "live_chunk", side_effect=chunk):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                self.assertEqual(ws.receive_json()["kind"], "ready")
                self.send(ws, 2)
                ws.send_text("stop")
                self.assertEqual(ws.receive_json()["turns"][0]["text"], "最後兩秒")
                self.assertEqual(ws.receive_json()["kind"], "status")
        self.assertEqual(transcription.status(self.directory)["turns"][0]["text"], "最後兩秒")
        self.cloud.assert_not_called()

    def test_local_stream_starts_without_full_preparation_and_stop_never_reads_future_audio(self):
        self.client.put(self.base + "/parts/0?last=true", content=wav()).raise_for_status()
        with patch.object(local_models, "_infer", return_value=[]):
            self.client.post(self.base + "/finish", json={"expected": 1}).raise_for_status()
            transcription._local_pool.submit(lambda: None).result(8)
        with patch.object(local_models, "start") as prepare:
            result = self.client.post(self.base + "/simulate", json={"provider": "local", "mode": "local_stream"})
            self.assertEqual(result.status_code, 201, result.text)
            meeting = result.json()["meeting"]
            self.assertIsNone(result.json()["seed"])
            self.assertTrue(meeting["stream"])
            prepare.assert_not_called()
        with patch.object(transcription, "enqueue") as final:
            response = self.client.post("/api/meetings/" + meeting["id"] + "/simulate/progress",
                json={"position": 2, "action": "stop"})
            self.assertEqual(response.json()["state"], "stopped")
            final.assert_not_called()
        self.cloud.assert_not_called()

    def test_invalid_origin_or_login_never_gets_local_audio_processing(self):
        with patch.object(local_models, "live_chunk") as chunk:
            for origin, token in [("https://elsewhere", self.tab), ("https://testserver", "invalid")]:
                with self.assertRaises(WebSocketDisconnect):
                    with self.client.websocket_connect(self.base + "/live", headers={"origin": origin}) as ws:
                        ws.send_text(token)
                        ws.receive_json()
            chunk.assert_not_called()
