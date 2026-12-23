import io
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

import av
from fastapi.testclient import TestClient

from server import transcription as speech
from server.audio_slice import extract


def audio():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        output.writeframes(bytes(32000 * 5))
    return buf.getvalue()


class BriefTests(unittest.TestCase):
    def test_metadata_cache_respects_owner_file_replacement_and_jobs(self):
        with tempfile.TemporaryDirectory() as root:
            a,b=[Path(root)/owner/"same" for owner in ("alice","bob")]
            for d in (a,b):
                d.mkdir(parents=True)
            self.assertFalse(speech.brief(a)["has_text"])
            speech.save(a,dict(status="preview",turns=[{"text":"測試"}],updated=1,final=False))
            with patch.object(speech,"load",wraps=speech.load) as load:
                self.assertTrue(speech.brief(a)["has_text"])
                self.assertEqual(speech.brief(a)["status"],"preview")
                self.assertEqual(load.call_count,1)
            self.assertFalse(speech.brief(b)["has_text"])
            with patch.object(speech,"_active",{a}):
                self.assertEqual(speech.brief(a)["status"],"working")
            speech.save(a,dict(status="complete",turns=[{"text":"測試"}],updated=2,final=True))
            self.assertEqual(speech.brief(a)["updated"],2)
            self.assertEqual(speech.brief(a)["status"],"complete")
            self.assertNotIn("測試",str(speech.brief(a)))
            (a/"speech.json").unlink()
            self.assertFalse(speech.brief(a)["has_text"])


class SpeechTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        token = secrets.token_urlsafe()
        self.auth = {"Authorization": "Bearer " + token}
        self.key = secrets.token_hex(20)
        self.use(patch.dict(os.environ, SHENGXU_DATA=tmp.name, SHENGXU_TOKEN=token, DEEPGRAM_API_KEY=self.key))
        from server import app
        self.use(patch.multiple(app, DATA=self.data, TOKEN=token, sessions=app.Sessions(self.data,token)))
        self.use(patch.object(app, "queue_drive_upload"))
        self.post = self.use(patch.object(speech.requests, "post"))
        self.result = self.post.return_value.__enter__.return_value
        self.result.status_code = 200
        self.result.json.return_value = {"results": {"utterances": [
            {"speaker": 0, "start": 0.2, "transcript": "會議開始。"},
            {"speaker": 1, "start": 1.4, "transcript": "請再確認。"}]}}
        self.client = TestClient(app.app, headers=self.auth)
        self.addCleanup(self.client.close)
        self.addCleanup(lambda: speech._pool.submit(lambda: None).result(timeout=10))

    def use(self, p):
        value = p.start()
        self.addCleanup(p.stop)
        return value

    def create(self, automatic=True):
        r = self.client.post("/api/meetings", params={"transcribe": automatic})
        self.base = "/api/meetings/" + r.json()["id"]
        self.url = self.base + "/transcription"

    def finish(self, expected=1):
        r = self.client.post(self.base + "/finish", json={"expected": expected, "mime": "audio/wav"})
        self.assertEqual(r.status_code, 200)

    def wait(self):
        speech._pool.submit(lambda: None).result(timeout=10)
        return self.client.get(self.url).json()

    def test_private_off_by_default_and_no_key(self):
        self.create(False)
        with TestClient(self.client.app) as anonymous:
            for method, path in [("GET", self.url), ("POST", self.url), ("GET", "/api/transcription"),
                                 ("PUT", self.base + "/speakers")]:
                self.assertEqual(anonymous.request(method, path, json={}).status_code, 401)
        self.assertEqual(self.client.post(self.url).status_code, 409)
        self.client.put(self.base + "/parts/0", content=audio())
        self.finish()
        self.assertEqual(self.wait()["status"], "idle")
        os.environ.pop("DEEPGRAM_API_KEY")
        self.assertEqual(self.client.get("/api/transcription").json()["configured"], False)
        self.assertEqual(self.client.post(self.url).status_code, 503)
        self.assertEqual(self.client.post("/api/meetings?transcribe=true").status_code, 503)
        self.post.assert_not_called()

    def test_segment_order_dedup_final_and_names(self):
        self.create()
        raw = audio()
        chunks = [raw[:64044], raw[64044:128044], raw[128044:]]
        for index in [1, 0, 0]:
            self.assertEqual(self.client.put(self.base + f"/parts/{index}", content=chunks[index]).status_code, 200)
            data = self.wait()
            if index == 1:
                self.assertEqual(data["status"], "idle")
        self.assertEqual(self.post.call_count, 1)
        self.assertEqual(data["turns"][0]["part"], 2)
        self.assertEqual(data["samples"], 64000)
        self.assertEqual(self.client.put(self.base + "/speakers", json={"0":"甲"}).status_code, 409)
        self.assertEqual(self.client.post(self.base + "/finish", json={"expected":3}).status_code, 409)
        self.client.put(self.base + "/parts/2", content=chunks[2])
        self.assertEqual(self.wait()["turns"][2]["at"], 4.2)
        self.finish(3)
        final = self.wait()
        self.assertTrue(final["final"])
        self.assertEqual(len(final["turns"]), 2)
        self.assertNotIn("part", final["turns"][0])
        self.assertEqual(self.client.put(self.base + "/speakers", json={"3":"丙"}).status_code, 409)
        self.client.put(self.base + "/speakers", json={"0":"教學組", "1":"主任"})
        self.assertEqual(self.client.get(self.url).json()["names"]["1"], "主任")
        self.finish(3)
        self.client.post(self.url)
        self.assertEqual(self.wait()["status"], "complete")
        self.assertEqual(self.post.call_count, 3)
        url = self.post.call_args.args[0]
        for query in ("language=zh-TW", "diarize_model=v2", "mip_opt_out=true", "model=nova-3"):
            self.assertIn(query, url)
        self.assertNotIn(self.key, url)
        self.assertFalse(self.post.call_args.kwargs["allow_redirects"])
        self.assertNotIn(self.key, self.client.get(self.url).text)
        self.assertNotIn("教學組", self.client.get("/api/meetings").text)

    def test_import_manual_failure_retry_silence(self):
        raw = audio()
        key = secrets.token_hex(16)
        r = self.client.put(f"/api/uploads/{key}?offset=0&size={len(raw)}", content=raw,
                            headers={"X-ShengXu-Filename": "demo.wav"})
        self.assertEqual(r.status_code, 200)
        self.url = f"/api/meetings/{key}/transcription"
        self.post.assert_not_called()
        self.result.status_code = 401
        self.result.text = self.key
        self.assertEqual(self.client.post(self.url).status_code, 202)
        data = self.wait()
        self.assertEqual(data["status"], "failed")
        self.assertNotIn(self.key, data["message"])
        self.result.status_code = 200
        self.result.json.return_value = {"results":{"channels":[{"alternatives":[{"transcript":""}]}]}}
        self.client.post(self.url)
        data = self.wait()
        self.assertEqual(data["turns"], [])
        self.assertTrue(data["final"])
        self.assertEqual(self.post.call_count, 2)

    def test_queued_final_replaces_preview(self):
        started, release = threading.Event(), threading.Event()
        def processing(*args):
            started.set()
            release.wait(5)
            return 123, []
        fake = self.use(patch.object(speech, "transcribe", side_effect=processing))
        self.create()
        self.client.put(self.base + "/parts/0", content=b"blob")
        self.assertTrue(started.wait(2))
        self.finish()
        self.client.post(self.url)
        self.assertEqual(self.client.get(self.url).json()["status"], "working")
        release.set()
        self.assertTrue(self.wait()["final"])
        self.assertEqual([c.args[1] for c in fake.call_args_list], [1, 0])

    def test_incomplete_then_final_failure_preserves_audio(self):
        self.create()
        self.client.put(self.base + "/parts/0", content=b"incomplete")
        self.assertEqual(self.wait()["status"], "waiting")
        self.finish()
        self.assertEqual(self.wait()["status"], "failed")
        self.assertEqual(self.client.get(self.base + "/audio").content, b"incomplete")
        self.post.assert_not_called()

    def test_media_recorder_continuous_containers(self):
        (self.data / "parts").mkdir()
        original = self.data / "recording.original"
        output = self.data / "slice.flac"
        for fmt, codec, options in [
            ("mp4", "aac", {"movflags":"frag_keyframe+empty_moov+default_base_moof", "frag_duration":"1000000"}),
            ("webm", "libopus", {"cluster_time_limit":"500"}),
        ]:
            with av.open(str(original), "w", format=fmt, options=options) as media:
                stream = media.add_stream(codec, rate=48000)
                stream.layout = "mono"
                for _ in range(500):
                    frame = av.AudioFrame(format="s16", layout="mono", samples=960)
                    frame.sample_rate = 48000
                    frame.planes[0].update(bytes(1920))
                    media.mux(stream.encode(frame))
                media.mux(stream.encode(None))
            raw = original.read_bytes()
            half = len(raw) // 2
            (self.data / "parts/0.bin").write_bytes(raw[:half])
            (self.data / "parts/1.bin").write_bytes(raw[half:])
            first = extract(self.data, 1, 0, output)
            second = extract(self.data, 2, first, output)
            with av.open(str(output)) as media:
                self.assertEqual(sum(f.samples for f in media.decode(audio=0)), second - first)
            self.assertAlmostEqual(extract(self.data, 0, 0, output) / 16000, 10, delta=0.05)
