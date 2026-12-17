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

    def test_text_arrives_with_stable_speakers_and_final_keeps_numbers_and_marks(self):
        count = 0

        def chunk(directory, pcm, *, prefix=0., cancelled=None):
            nonlocal count
            count += 1
            if count == 1:
                self.assertEqual((len(pcm), prefix), (6 * 32000, 0.))
                return {"turns": [{"at": 0., "end": 6., "speaker": 0, "text": "甲先發言"}],
                        "voices": [{"speaker": 0, "embedding": [1., 0.], "seconds": 6., "spans": [[0., 6.]]}],
                        "speaker_error": False}
            self.assertEqual((len(pcm), prefix), (8 * 32000, 2.))
            return {"turns": [{"at": 2., "end": 5., "speaker": 1, "text": "還是甲"},
                              {"at": 5., "end": 8., "speaker": 0, "text": "乙回應"}],
                    "voices": [{"speaker": 1, "embedding": [1., .1], "seconds": 5., "spans": [[0., 5.]]},
                               {"speaker": 0, "embedding": [0., 1.], "seconds": 3., "spans": [[5., 8.]]}],
                    "speaker_error": False}

        with patch.object(local_models, "live_speakers", side_effect=chunk):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                ready = ws.receive_json()
                self.assertEqual((ready["kind"], ready["provider"], ready["stream_speakers"]), ("ready", "local", True))
                self.send(ws, 6)
                text = ws.receive_json()
                self.assertEqual(text["turns"][0]["speaker"], 0)
                self.assertEqual(text["turns"][0]["text"], "甲先發言")
                mark = {"id": "a" * 32, "tag": "重點", "spans": [{"start": 1., "end": 2.}]}
                self.client.post(self.base + "/marks", json=mark).raise_for_status()
                self.send(ws, 6)
                self.assertEqual(ws.receive_json()["count"], 3)
                rows = transcription.status(self.directory)["turns"]
                self.assertEqual([row["speaker"] for row in rows], [0, 0, 1])
                self.assertTrue(all("part" not in row for row in rows))
                ws.send_text("stop")
        final = [{"at": 0., "end": 9., "speaker": 5, "text": "甲整場校正"},
                 {"at": 9., "end": 12., "speaker": 2, "text": "乙整場校正"}]
        with patch.object(local_models, "_infer", return_value=final) as infer:
            self.client.put(self.base + "/parts/0?last=true", content=wav()).raise_for_status()
            self.client.post(self.base + "/finish", json={"expected": 1, "mime": "audio/wav"}).raise_for_status()
            transcription._local_pool.submit(lambda: None).result(8)
            infer.assert_called_once()
        data = self.client.get(self.base + "/transcription").json()
        self.assertTrue(data["final"])
        self.assertEqual(data["turns"], [{**row, "speaker": key} for row, key in zip(final, [0, 1])])
        self.assertEqual(marks.align(data["marks"]["items"], data["turns"])[0]["refs"], [1])
        self.cloud.assert_not_called()
        self.cloud_asr.assert_not_called()
        self.cloud_notes.assert_not_called()

    def test_short_tail_is_flushed_and_missing_voice_evidence_keeps_the_text(self):
        def chunk(directory, pcm, *, prefix=0., cancelled=None):
            self.assertEqual(len(pcm), 2 * 32000)
            return {"turns": [{"at": 0., "end": 2., "speaker": None, "text": "最後兩秒"}],
                    "voices": [], "speaker_error": True}
        with patch.object(local_models, "live_speakers", side_effect=chunk):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                self.assertEqual(ws.receive_json()["kind"], "ready")
                self.send(ws, 2)
                ws.send_text("stop")
                self.assertEqual(ws.receive_json()["turns"][0]["text"], "最後兩秒")
                self.assertEqual(ws.receive_json()["kind"], "status")
        self.assertEqual(transcription.status(self.directory)["turns"][0]["text"], "最後兩秒")
        self.cloud.assert_not_called()

    def test_confirmed_voice_fills_prior_unknown_without_replacing_text_or_marks(self):
        count = 0
        def chunk(directory, pcm, *, prefix=0., cancelled=None):
            nonlocal count
            count += 1
            start = prefix
            return {"turns": [{"at": start, "end": start + 1.5, "speaker": 0, "text": "短句" + str(count)}],
                    "voices": [{"speaker": 0, "embedding": [1., 0.] if count == 1 else [.8, .6],
                                "seconds": 1.5, "spans": [[start, start + 1.5]]}], "speaker_error": False}
        with patch.object(local_models, "live_speakers", side_effect=chunk):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
                self.send(ws, 6)
                self.assertIsNone(ws.receive_json()["turns"][0]["speaker"])
                self.client.post(self.base + "/marks", json={"id": "c" * 32, "tag": "重點",
                    "spans": [{"start": 0., "end": 1.5}]}).raise_for_status()
                self.send(ws, 6)
                self.assertEqual(ws.receive_json()["turns"][0]["speaker"], 0)
                self.assertEqual(ws.receive_json()["kind"], "refresh")
                ws.send_text("stop")
        data = self.client.get(self.base + "/transcription").json()
        self.assertEqual([row["speaker"] for row in data["turns"]], [0, 0])
        self.assertEqual([row["text"] for row in data["turns"]], ["短句1", "短句2"])
        self.assertEqual(len(data["marks"]["items"]), 1)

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
        with patch.object(local_models, "live_speakers") as chunk:
            for origin, token in [("https://elsewhere", self.tab), ("https://testserver", "invalid")]:
                with self.assertRaises(WebSocketDisconnect):
                    with self.client.websocket_connect(self.base + "/live", headers={"origin": origin}) as ws:
                        ws.send_text(token)
                        ws.receive_json()
            chunk.assert_not_called()
