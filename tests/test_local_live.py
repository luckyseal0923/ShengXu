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
            "configured": True, "summary": True, "realtime": True, "message": "Mac 已連線"}))
        self.enterContext(patch.object(local_models, "prewarm", return_value={"ready": True}))
        self.enterContext(patch.object(local_live, "TEXT_BYTES", 3 * 32000))
        self.enterContext(patch.object(local_live, "CONTEXT_BYTES", 5 * 32000))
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

    def test_local_matching_uses_local_readiness_and_needs_consent(self):
        self.assertFalse(self.meeting["voice_match"])
        m = self.client.post("/api/meetings?provider=local&transcribe=true&stream=true&match=true").json()
        self.assertTrue(m["voice_match"])
        with patch.object(self.app.voice_model, "configured", return_value=False):
            with self.client.websocket_connect("/api/meetings/"+m["id"]+"/voice-match", headers=self.origin) as ws:
                ws.send_text(self.tab)
                self.assertEqual(ws.receive_json()["action"], "ready")
                ws.send_text("stop")
        self.cloud.assert_not_called()

    def test_local_summary_waits_for_full_transcript_even_after_stream_disconnect(self):
        response = self.client.post("/api/meetings?provider=local&transcribe=true&summarize=true")
        response.raise_for_status()
        meeting = response.json()
        folder = self.root / meeting["id"]
        meeting["parts"] = {"0": {}}
        def sample(*args):
            return 32000, [{"at": 0, "end": 1, "text": "會議開始", "speaker": 0}]
        with patch.object(transcription, "transcribe", side_effect=sample), \
                patch.object(transcription.minutes, "enqueue") as summarize:
            transcription.enqueue(folder, meeting)
            transcription._local_pool.submit(lambda: None).result(timeout=5)
            self.assertEqual(transcription.status(folder)["status"], "preview")
            summarize.assert_not_called()
            transcription.enqueue(folder, {**meeting, "state": "complete"})
            transcription._local_pool.submit(lambda: None).result(timeout=5)
            summarize.assert_called_once()
            self.assertTrue(summarize.call_args.args[1]["final"])

    def test_model_warmup_requires_login_and_creates_no_meeting(self):
        before = {p.name for p in self.root.iterdir()}
        with patch.object(local_models, 'prewarm', return_value={'ready': True}) as warm:
            self.client.post('/api/local-models/warmup').raise_for_status()
            warm.assert_called_once_with(local_models.asr_model())
        self.assertEqual({p.name for p in self.root.iterdir()}, before)
        with TestClient(self.app.app, base_url='https://testserver') as anon:
            self.assertEqual(anon.post('/api/local-models/warmup').status_code, 401)
        with patch.object(local_models, 'prewarm', side_effect=gemini.Problem('private failure')):
            failed = self.client.post('/api/local-models/warmup')
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn('private failure', failed.text)

    def test_health_check_uses_no_inference_and_keeps_the_same_stream(self):
        with patch.object(local_models, 'live_speakers') as voices:
            with self.client.websocket_connect(self.base+'/live', headers=self.origin) as ws:
                ws.send_text(self.tab)
                self.assertTrue(ws.receive_json()['health_check'])
                ws.send_text('check')
                self.assertEqual(ws.receive_json(), {'kind': 'health'})
                voices.assert_not_called()
                ws.send_text('stop')
        self.cloud.assert_not_called()

    def test_health_check_rejects_a_revoked_session(self):
        with self.client.websocket_connect(self.base+'/live', headers=self.origin) as ws:
            ws.send_text(self.tab);ws.receive_json()
            self.client.delete('/api/session').raise_for_status()
            ws.send_text('check')
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()

    def test_one_second_head_is_tentative_then_confirmed_without_resegmenting(self):
        calls = 0
        def window(directory, pcm, *, prefix=0., cancelled=None, recognition=False, known=None, anchors=None, shown=None):
            nonlocal calls
            calls += 1
            return {'turns': [], 'voices': [{'speaker': 0, 'embedding': [1., 0.],
                     'seconds': float(calls), 'spans': [[0., float(calls)]]}], 'speaker_error': False}
        with patch.object(local_live, 'TEXT_BYTES', 32000), \
                patch.object(local_models, 'live_speakers', side_effect=window), \
                patch.object(local_models, 'live_chunk', side_effect=['你好', '你好，今天開會。']):
            with self.client.websocket_connect(self.base + '/live', headers=self.origin) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
                self.send(ws, 1)
                first = ws.receive_json()
                self.assertEqual((first['text'], first['speaker'], first['hint']), ('你好', None, 0))
                self.send(ws, 1)
                confirmed = ws.receive_json()
                self.assertEqual((confirmed['text'], confirmed['speaker']), ('你好', 0))
                self.assertFalse(transcription.status(self.directory)['turns'])
                ws.send_text('stop')
                self.assertEqual(ws.receive_json()['turns'][0]['text'], '你好，今天開會。')

    def test_growing_text_is_not_committed_at_packet_boundaries_and_final_keeps_marks(self):
        count = 0
        def window(directory, pcm, *, prefix=0., cancelled=None, recognition=False, known=None, anchors=None, shown=None):
            nonlocal count
            count += 1
            if count == 1:
                voices = [{"speaker": 0, "embedding": [1., 0.], "seconds": 3., "spans": [[0., 3.]]}]
            elif count == 2:
                voices = [{"speaker": 0, "embedding": [1., 0.], "seconds": 6., "spans": [[0., 6.]]}]
            else:
                voices = [{"speaker": 1, "embedding": [1., 0.], "seconds": 5.4, "spans": [[0., 5.4]]},
                          {"speaker": 0, "embedding": [0., 1.], "seconds": 2.3, "spans": [[5.7, 8.]]}]
            return {"turns": [], "voices": voices, "speaker_error": False}
        with patch.object(local_models, "live_speakers", side_effect=window), \
                patch.object(local_models, "live_chunk", side_effect=["甲開頭", "甲繼續未完的句子", "乙回應。", "甲完整句子。"]):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                self.assertEqual(ws.receive_json()["text_seconds"], 1)
                self.send(ws, 3)
                first = ws.receive_json()
                self.assertEqual((first["kind"], first["speaker"]), ("partial", 0))
                self.send(ws, 3)
                self.assertEqual(ws.receive_json()["text"], "甲繼續未完的句子")
                self.assertFalse(transcription.status(self.directory)["turns"])
                self.client.post(self.base + "/marks", json={"id": "a" * 32, "tag": "重點",
                    "spans": [{"start": 1., "end": 2.}]}).raise_for_status()
                self.send(ws, 3)
                self.assertEqual(ws.receive_json()["speaker"], 1)
                committed = ws.receive_json()
                self.assertEqual(committed["turns"][0]["text"], "甲完整句子。")
                ws.send_text("stop")
                self.assertEqual(ws.receive_json()["turns"][0]["speaker"], 1)
        final = [{"at": 0., "end": 6.4, "speaker": 5, "text": "甲整場校正"},
                 {"at": 6.7, "end": 9., "speaker": 2, "text": "乙整場校正"}]
        with patch.object(local_models, "_infer", return_value=final):
            self.client.put(self.base + "/parts/0?last=true", content=wav()).raise_for_status()
            self.client.post(self.base + "/finish", json={"expected": 1, "mime": "audio/wav"}).raise_for_status()
            transcription._local_pool.submit(lambda: None).result(8)
        data = self.client.get(self.base + "/transcription").json()
        self.assertTrue(data["final"])
        self.assertEqual([row["speaker"] for row in data["turns"]], [0, 1])
        self.assertEqual(marks.align(data["marks"]["items"], data["turns"])[0]["refs"], [1])
        self.cloud.assert_not_called()
        self.cloud_asr.assert_not_called()

    def test_short_tail_and_unknown_speaker_keep_the_text(self):
        window = {"turns": [], "voices": [{"speaker": 0, "embedding": None, "seconds": 2., "spans": [[0., 2.]]}],
                  "speaker_error": True}
        with patch.object(local_models, "live_speakers", return_value=window), \
                patch.object(local_models, "live_chunk", return_value="最後兩秒"):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
                self.send(ws, 2)
                ws.send_text("stop")
                self.assertEqual(ws.receive_json()["kind"], "partial")
                self.assertEqual(ws.receive_json()["kind"], "status")
                self.assertEqual(ws.receive_json()["turns"][0]["text"], "最後兩秒")
        self.assertIsNone(transcription.status(self.directory)["turns"][0]["speaker"])

    def test_disconnect_retains_text_already_displayed_without_future_audio(self):
        window = {"turns": [], "voices": [{"speaker": 0, "embedding": [1., 0.],
                  "seconds": 3., "spans": [[0., 3.]]}], "speaker_error": False}
        with patch.object(local_models, "live_speakers", return_value=window), \
                patch.object(local_models, "live_chunk", return_value="已顯示但尚未收段的句子"):
            with self.client.websocket_connect(self.base + "/live", headers=self.origin) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
                self.send(ws, 3)
                self.assertEqual(ws.receive_json()["kind"], "partial")
            data = transcription.status(self.directory)
            self.assertEqual(data['turns'][0]['text'], "已顯示但尚未收段的句子")
            self.assertEqual(data['turns'][0]['end'], 3.)

    def test_local_stream_starts_without_full_preparation_and_stop_never_reads_future_audio(self):
        self.client.put(self.base + "/parts/0?last=true", content=wav()).raise_for_status()
        with patch.object(local_models, "_infer", return_value=[]):
            self.client.post(self.base + "/finish", json={"expected": 1}).raise_for_status()
            transcription._local_pool.submit(lambda: None).result(8)
        with patch.object(local_models, "start") as prepare:
            result = self.client.post(self.base + "/simulate", json={"provider": "local", "mode": "local_stream",
                                                                     "voice_match": True})
            self.assertEqual(result.status_code, 201, result.text)
            meeting = result.json()["meeting"]
            self.assertIsNone(result.json()["seed"])
            self.assertTrue(meeting["stream"])
            self.assertTrue(meeting["voice_match"])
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
