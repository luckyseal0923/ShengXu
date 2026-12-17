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
        self.use(patch.multiple(app, DATA=self.root, TOKEN=token, sessions=app.Sessions(self.root,token)))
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
        self.assertNotIn('id="localTranscript"', home)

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

    def test_meeting_note_follows_preview_final_and_manual_updates(self):
        self.create("?transcribe=true&summarize=true")
        url = self.base + "/meeting-note"
        first = {"text":"PICC 試辦範圍\n核對下次追蹤時間", "revision":0}
        with TestClient(self.client.app) as anon:
            self.assertEqual(anon.put(url,json=first).status_code,401)
        self.assertEqual(self.client.put(url,json={**first,"text":"a"*8001}).status_code,422)
        saved = self.client.put(url,json=first).json()
        self.assertEqual(saved["note_revision"],1)
        self.assertEqual(self.client.put(url,json=first).json(),saved)
        self.assertEqual(self.data()["marks"]["meeting_note"],first["text"])
        self.assertNotIn("PICC",self.client.get("/api/meetings").text)
        self.post.assert_not_called()

        def source():
            return json.loads(self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"])
        self.client.put(self.base + "/parts/0", content=b"sample").raise_for_status()
        self.assertFalse(self.data()["minutes"]["final"])
        self.assertEqual(source()["本場會議筆記"], first["text"])
        self.assertFalse(source()["紀錄者標記"])
        self.finish()
        self.assertTrue(self.data()["minutes"]["final"])
        self.assertEqual(source()["本場會議筆記"], first["text"])
        self.assertIsNone(source()["舊暫稿"])
        self.assertEqual(self.post.call_count,2)
        self.assertEqual(self.client.put(url,json={"text":"過期分頁", "revision":0}).status_code,409)
        self.client.put(url,json={"text":"修正後的筆記","revision":1}).raise_for_status()
        self.assertTrue(self.data()["minutes"]["stale"])
        self.assertEqual(self.post.call_count,2)
        self.client.post(self.base+"/minutes").raise_for_status()
        self.assertFalse(self.data()["minutes"]["stale"])
        self.assertEqual(source()["本場會議筆記"],"修正後的筆記")
        self.assertNotIn("PICC",str(source()))
        self.client.put(url,json={"text":"","revision":2}).raise_for_status()
        self.assertTrue(self.data()["minutes"]["stale"])
        self.client.post(self.base+"/minutes").raise_for_status()
        self.wait()
        self.assertEqual(source()["本場會議筆記"],"")

    def test_note_change_restarts_preview_from_first_turn_without_overwriting_tags(self):
        self.create()
        rows=[turn(i) for i in range(12)]
        def preview(count):
            minutes.enqueue(self.path,{"turns":rows[:count],"final":False})
            self.wait()
            return json.loads(self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"])
        preview(6)
        url = self.base + "/meeting-note"
        self.client.put(url,json={"text":"特別留意人力","revision":0}).raise_for_status()
        changed=preview(8)
        self.assertIsNone(changed["舊暫稿"])
        self.assertEqual(len(changed["發言（編號、片段、匿名講者、內容）"]),8)
        later=preview(12)
        self.assertEqual(later["本場會議筆記"],"特別留意人力")
        self.assertIsNotNone(later["舊暫稿"])
        self.assertEqual(later["發言（編號、片段、匿名講者、內容）"][0][0],1)
        mark={"id":"b"*32,"spans":[{"start":0,"end":1}],"tag":"重點"}
        self.client.post(self.base+"/marks",json=mark).raise_for_status()
        result=self.client.put(url,json={"text":"保留標籤","revision":1}).json()
        self.assertEqual(result["items"][0]["id"],mark["id"])
        self.assertEqual(result["meeting_note"],"保留標籤")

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

    def test_context_windows_preserve_separate_mark_targets(self):
        turns = [turn(i) for i in range(1, 51)]
        feedback = [
            dict(tag="忽略", note="", refs=[2, 4, 28], review=False),
            dict(tag="已決議", note="", refs=[8], review=False),
            dict(tag="校正", note="不可送出", refs=[18, 19], review=True),
        ]
        prior = dict(notes=example(), count=47, marks=feedback)
        source = gemini.summary_source(turns, False, prior)
        self.assertEqual(source["紀錄者標記"], [
            {"標記":"忽略", "說明":"", "refs":[2, 4, 28], "參考範圍":[[1, 9], [23, 33]]},
            {"標記":"已決議", "說明":"", "refs":[8], "參考範圍":[[3, 13]]},
        ])
        ids = [row[0] for row in source["發言（編號、片段、匿名講者、內容）"]]
        self.assertEqual(ids, [*range(1, 14), *range(23, 34), *range(45, 51)])
        self.assertNotIn("不可送出", str(source))

    def test_picc_topic_survives_interruption_then_final_realigns(self):
        from server import marks
        self.create()
        turns = [dict(turn(i), part=i // 10, text=f"其他事項 {i+1}") for i in range(40)]
        turns[4]["text"] = "PICC 提議兩個病房試辦八週。"
        turns[9]["text"] = "這個先等等。"
        turns[14]["text"] = "一般內科人力不足。"
        turns[20]["text"] = "回到 PICC，改為只在腫瘤病房試辦四週，先送審。"
        turns[39]["text"] = "PICC 的單一病房四週方案已通過。"
        mark = marks.Mark(id="c"*32, tag="待決議", spans=[{"start":90, "end":91}])
        marks.change(self.path, mark.id, mark)

        def run(rows, section, text, refs, final=False):
            notes = dict(overview=text, discussion=[], decisions=[], actions=[], questions=[])
            notes[section] = [dict(text=text, refs=refs)]
            self.answer(notes)
            minutes.enqueue(self.path, {"turns":rows, "final":final})
            self.wait()
            self.assertEqual(minutes.status(self.path, {"turns":rows, "final":final})["status"], "complete")
            raw = self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
            source = json.loads(raw)
            return source, [r[0] for r in source["發言（編號、片段、匿名講者、內容）"]]

        first, ids = run(turns[:10], "questions", "試辦範圍待確認", [5, 10])
        self.assertEqual(ids, list(range(1, 11)))
        self.assertEqual(first["紀錄者標記"][0]["參考範圍"], [[5, 10]])
        self.assertNotIn("人力不足", str(first))
        second, ids = run(turns[:30], "questions", "四週方案等候核准", [21])
        self.assertEqual(second["紀錄者標記"][0]["參考範圍"], [[5, 15]])
        self.assertIn(5, ids)
        self.assertIn(15, ids)
        self.assertIn("試辦範圍待確認", str(second["舊暫稿"]))
        third, ids = run(turns, "decisions", "一個病房四週", [21, 40])
        self.assertEqual(ids, [*range(5, 16), 21, *range(28, 41)])
        self.assertEqual(third["舊暫稿"]["questions"][0]["refs"], [21])
        self.assertEqual(third["紀錄者標記"][0]["refs"], [10])
        # Final transcription has different row numbers at the same timestamp.
        final, ids = run(turns[2:], "decisions", "一個病房四週", [19, 38], final=True)
        self.assertIsNone(final["舊暫稿"])
        self.assertEqual(final["紀錄者標記"][0]["refs"], [8])
        self.assertEqual(final["紀錄者標記"][0]["參考範圍"], [[3, 13]])
        self.assertEqual(ids, list(range(1, 39)))
        self.assertEqual(self.post.call_count, 4)
