import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from server import gemini, minutes, transcription


def example(text="週二辦理教育訓練。"):
    return {"overview": text, "discussion": [], "decisions": [{"text": text, "refs": [1]}],
            "actions": [{"text": "確認教室", "owner": "教學組", "due": "週五下午三點", "refs": [1]}],
            "questions": []}


def turn(n=0):
    return {"speaker": n, "at": n * 10, "text": "決議週二辦理教育訓練，教學組星期五下午三點確認教室"}


class MinutesTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        token = "local-test-credentials-only"
        self.use(patch.dict(os.environ, SHENGXU_TOKEN=token, SHENGXU_DATA=temp.name,
                            GEMINI_API_KEY="mock-gemini", DEEPGRAM_API_KEY="mock-speech"))
        from server import app
        self.use(patch.multiple(app, DATA=self.root, TOKEN=token))
        self.use(patch.object(app, "queue_drive_upload"))
        self.transcribe = self.use(patch.object(transcription, "transcribe", side_effect=lambda *args: (18000, [turn()])))
        self.post = self.use(patch.object(gemini.requests, "post"))
        self.response = self.post.return_value.__enter__.return_value
        self.response.status_code = 200
        self.answer(example())
        self.client = TestClient(app.app, headers={"Authorization": "Bearer " + token})
        self.addCleanup(self.client.close)
        self.addCleanup(self.wait)

    def use(self, ctx):
        obj = ctx.start()
        self.addCleanup(ctx.stop)
        return obj

    def answer(self, notes):
        self.response.json.return_value = {"candidates": [{"finishReason": "STOP", "content": {
            "parts": [{"text": json.dumps(notes)}]}}]}

    def wait(self):
        for pool in (transcription._pool, minutes._pool):
            pool.submit(lambda: None).result(timeout=8)

    def create(self, query=""):
        m = self.client.post("/api/meetings" + query).json()
        self.base = "/api/meetings/" + m["id"]
        self.path = self.root / m["id"]

    def data(self):
        self.wait()
        return self.client.get(self.base + "/transcription").json()

    def finish(self):
        self.client.post(self.base + "/finish", json={"expected":1})

    def test_retired_form_never_forwards_local_text(self):
        self.create()
        res = self.client.post(self.base + "/summary", json={"transcript": "僅限原本本機處理"})
        self.assertEqual(res.status_code, 410)
        self.assertNotIn("僅限原本本機處理", res.text)
        self.post.assert_not_called()
        self.transcribe.assert_not_called()
        home = self.client.get("/").text
        self.assertIn('id="speechNotes"', home)
        self.assertNotIn("帶入本機整理", home)
        self.assertNotIn("Ollama", home)

    def test_consent_and_auth(self):
        self.create("?transcribe=true")
        with TestClient(self.client.app) as anon:
            self.assertEqual(anon.post(self.base + "/minutes").status_code, 401)
        self.assertEqual(self.client.post(self.base + "/minutes").status_code, 409)
        self.assertEqual(self.client.post("/api/meetings?summarize=true").status_code, 400)
        self.client.put(self.base + "/parts/0?last=true", content=b"sample")
        self.finish()
        self.assertEqual(self.data()["minutes"]["status"], "idle")
        self.post.assert_not_called()
        self.client.put(self.base + "/speakers", json={"0":"私人姓名"})
        self.client.post(self.base + "/minutes")
        self.assertTrue(self.data()["minutes"]["final"])
        self.client.post(self.base + "/minutes")
        self.wait()
        self.assertEqual(self.post.call_count, 1)
        self.assertNotIn("私人姓名", str(self.post.call_args))
        self.assertNotIn("mock-gemini", str(self.post.call_args.args))
        self.assertNotIn("mock-gemini", self.client.get("/api/transcription").text)
        self.assertNotIn("確認教室", self.client.get("/api/meetings").text)
        self.assertEqual(self.transcribe.call_count, 1)

    def test_live_final_is_independent(self):
        self.create("?transcribe=true&summarize=true")
        self.answer(example("暫稿提議不同日期"))
        self.client.put(self.base + "/parts/0", content=b"sample")
        self.assertFalse(self.data()["minutes"]["final"])
        self.answer(example())
        self.finish()
        data = self.data()
        self.assertTrue(data["minutes"]["final"])
        self.assertNotIn("暫稿提議不同日期", str(self.post.call_args))
        self.assertNotIn("暫稿提議不同日期", str(data))
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(data["minutes"]["notes"]["actions"][0]["due"], "星期五下午三點")
        self.assertEqual(self.client.get("/api/meetings").json()[0]["speech"]["minutes"]["status"], "complete")

    def test_manual_combined_failure_and_retry_minutes_only(self):
        self.create()
        self.client.put(self.base + "/parts/0", content=b"sample")
        self.finish()
        self.response.status_code = 402
        self.client.post(self.base + "/transcription?summarize=true")
        result = self.data()
        self.assertTrue(result["final"])
        self.assertIn("402",result["minutes"]["message"])
        self.response.status_code = 200
        self.client.post(self.base + "/minutes")
        self.assertEqual(self.data()["minutes"]["status"], "complete")
        self.assertEqual(self.transcribe.call_count, 1)
        self.assertEqual(self.post.call_count, 2)

    def test_silence_and_no_key(self):
        self.create("?transcribe=true&summarize=true")
        self.transcribe.side_effect = lambda *args: (16000, [])
        self.client.put(self.base + "/parts/0?last=true", content=b"silence")
        self.finish()
        self.assertEqual(self.data()["minutes"]["status"], "idle")
        self.assertEqual(self.client.post(self.base + "/minutes").status_code, 409)
        os.environ.pop("GEMINI_API_KEY")
        self.assertEqual(self.client.post(self.base + "/minutes").status_code, 503)
        self.assertEqual(self.client.post("/api/meetings?transcribe=true&summarize=true").status_code, 503)
        self.post.assert_not_called()

    def test_no_invented_attribution_or_missing_source(self):
        obj = example()
        obj["actions"][0].update(owner="陳主任",due="週四")
        action = gemini.checked(json.dumps(obj), [turn()])["actions"][0]
        self.assertEqual((action["owner"],action["due"]), ("待確認","待確認"))
        obj["decisions"][0]["refs"] = [0, 9999]
        with self.assertRaises(gemini.Problem):
            gemini.checked(json.dumps(obj), [turn()])
        self.response.json.return_value = {"candidates":[{"finishReason":"MAX_TOKENS"}]}
        with self.assertRaises(gemini.Problem):
            gemini.summarize([turn()], True)

    def test_final_supersedes_delayed_preview(self):
        busy, release = threading.Event(), threading.Event()
        def slow(turns, final, prior):
            busy.set()
            release.wait(4)
            return example("正式" if final else "暫定")
        mock = self.use(patch.object(gemini,"summarize",side_effect=slow))
        self.create()
        one = {"final":False,"turns":[turn()]}
        final = {"final":True,"turns":[turn(1)]}
        minutes.enqueue(self.path, one)
        self.assertTrue(busy.wait(2))
        minutes.enqueue(self.path, final)
        minutes.enqueue(self.path, final)
        self.assertNotIn("notes",minutes.status(self.path, final))
        release.set()
        self.wait()
        self.assertEqual(minutes.status(self.path, final)["notes"]["overview"], "正式")
        self.assertEqual(mock.call_count,2)

    def test_tag_revisits_earlier_evidence_and_requires_matching_times(self):
        from server import marks
        self.create()
        turns = [turn(i) for i in range(8)]
        turns[0]["text"] = "原來的提案"
        marks.change(self.path, "a"*32, marks.Mark(
            id="a"*32, tag="下次追蹤", note="查明試辦日期", spans=[{"start":0, "end":1}]))
        marks.change(self.path, "b"*32, marks.Mark(
            id="b"*32, tag="校正", note="無法對應的內容", spans=[{"start":100, "end":101}]))
        minutes.enqueue(self.path, {"turns":turns[:6], "final":False})
        self.wait()
        minutes.enqueue(self.path, {"turns":turns, "final":False})
        self.wait()
        raw = self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("原來的提案", raw)
        self.assertIn("查明試辦日期", raw)
        self.assertNotIn("無法對應的內容", raw)
        self.assertEqual(json.loads(raw)["紀錄者標記"][0]["refs"], [1])

    def test_incremental_preview_reuses_previous_notes(self):
        self.create()
        turns = [turn(i) for i in range(8)]
        turns[0]["text"] = "前段已處理的內容"
        minutes.enqueue(self.path, {"turns":turns[:6], "final":False})
        self.wait()
        minutes.enqueue(self.path, {"turns":turns, "final":False})
        self.wait()
        user_content = self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertNotIn("前段已處理的內容",user_content)
        self.assertIsNotNone(json.loads(user_content)["舊暫稿"])
