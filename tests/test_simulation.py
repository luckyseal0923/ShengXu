import asyncio
import io
import os
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import gemini, minutes, simulation, transcription, live, local_models


def audio():
    b = io.BytesIO()
    with wave.open(b, "wb") as f:
        f.setparams((1,2,16000,0,"NONE","NONE"))
        f.writeframes(b"\x01\x00"*32000)
    return b.getvalue()


class Runs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        token = "mock-simulation-test-only"
        self.use(patch.dict(os.environ, SHENGXU_TOKEN=token, SHENGXU_DATA=tmp.name,
                            DEEPGRAM_API_KEY="mock", GEMINI_API_KEY="mock"))
        from server import app
        from server.sessions import Sessions
        sessions = Sessions(self.root,token)
        self.tab = sessions.issue(False)[0]
        self.use(patch.multiple(app, DATA=self.root, TOKEN=token, sessions=sessions))
        self.queue = self.use(patch.object(app,"queue_drive_upload"))
        self.client = TestClient(app.app,base_url="https://testserver",
                                 headers={"x-shengxu-session":self.tab})
        self.addCleanup(self.client.close)
        self.key = secrets.token_hex(16)
        self.source = self.root/self.key
        self.source.mkdir()
        (self.source/"recording.original").write_bytes(audio())
        app.write(self.source,dict(id=self.key,filename="demo.wav",size=len(audio()),state="complete",
                                   source="upload",parts={},mime="audio/wav",created_at=1))
        self.rows = [dict(speaker=0,at=.1,end=1,text="第一段"), dict(speaker=1,at=321,end=322,text="未來內容")]
        transcription.save(self.source, dict(status="complete",final=True,turns=self.rows,names={"0":"甲"}))
        self.base = "/api/meetings/"+self.key
        self.dg = self.use(patch.object(transcription,"transcribe",return_value=(32000,self.rows)))
        self.ws = self.use(patch.object(live,"connect"))
        self.ai = self.use(patch.object(gemini,"summarize",return_value={"overview":"完成"}))
        self.local_settings = self.use(patch.object(local_models, "settings", return_value={
            "configured": True, "summary": True, "message": "地端模型已就緒。"}))
        self.local_asr = self.use(patch.object(local_models, "transcribe", return_value=[
            {**row, "text": "地端" + row["text"]} for row in self.rows]))
        self.local_ai = self.use(patch.object(local_models, "summarize", return_value={"overview":"地端完成"}))
        self.addCleanup(self.wait)

    def use(self,ctx):
        value = ctx.start()
        self.addCleanup(ctx.stop)
        return value

    def wait(self):
        for pool in [local_models._pool,transcription._pool,minutes._pool,minutes._local_pool]:
            pool.submit(lambda:None).result(8)

    def start(self,mode="replay",summarize=False,provider="cloud"):
        r = self.client.post(self.base+"/simulate",json={"mode":mode,"summarize":summarize,"provider":provider})
        self.assertEqual(r.status_code,201,r.text)
        self.m = r.json()["meeting"]
        self.url = "/api/meetings/"+self.m["id"]
        return r.json()["seed"]

    def advance(self,pos,action="progress"):
        r = self.client.post(self.url+"/simulate/progress",json={"position":pos,"action":action})
        self.assertEqual(r.status_code,200,r.text)
        self.wait()
        return r.json()

    def speech(self):
        return self.client.get(self.url+"/transcription").json()

    def test_replay_is_independent_and_never_retranscribes(self):
        self.assertEqual(self.start()["turns"], self.rows)
        mark = dict(id="a"*32,tag="重點",spans=[dict(start=.1,end=1)])
        self.client.post(self.url+"/marks",json=mark)
        self.advance(.5)
        self.assertEqual(self.speech()["turns"],[])
        self.advance(1)
        self.assertEqual(self.speech()["turns"],self.rows[:1])
        self.advance(1,"finish")
        self.assertTrue(self.speech()["final"])
        self.assertEqual(len(self.speech()["marks"]["items"]),1)
        self.assertEqual(self.speech()["turns"],self.rows)
        self.assertEqual(self.client.post(self.url+"/transcription").status_code,409)
        self.assertEqual(self.client.put(self.url+"/speakers",json={"0":"測試"}).status_code,200)
        self.assertEqual(transcription.status(self.source)["names"],{"0":"甲"})
        first=self.url
        self.start()
        self.assertNotEqual(first,self.url)
        self.assertEqual(self.speech()["marks"]["items"],[])
        self.assertFalse((self.source/"marks.json").exists())
        self.dg.assert_not_called()
        self.ws.assert_not_called()
        self.queue.assert_not_called()
        self.ai.assert_not_called()
        self.local_asr.assert_not_called()
        self.local_ai.assert_not_called()

    def test_local_generates_own_turns_and_routes_notes_without_cloud_keys(self):
        with patch.dict(os.environ, DEEPGRAM_API_KEY="", GEMINI_API_KEY=""):
            self.assertIsNone(self.start("local", True, "local"))
            self.wait()
            prepared = self.client.get(self.url+"/simulate/preparation").json()
            self.assertEqual(prepared["status"], "complete")
            self.assertEqual(prepared["seed"]["names"], {})
            self.assertEqual(prepared["seed"]["turns"], self.local_asr.return_value)
            self.assertEqual(self.m["model_provider"], "local")
            self.assertFalse(self.m["stream"])
            self.advance(.5)
            self.assertFalse(self.speech()["turns"])
            self.advance(300)
            self.assertEqual(self.local_ai.call_count, 1)
            self.assertNotIn("未來內容", str(self.local_ai.call_args))
            self.advance(322,"finish")
            self.assertEqual(self.local_ai.call_count, 2)
            self.assertEqual(self.speech()["minutes"]["provider"], "local")
            self.assertEqual(self.speech()["model_provider"], "local")
            self.assertTrue(self.speech()["final"])
            self.assertEqual(transcription.status(self.source)["turns"], self.rows)
            self.assertFalse((self.root/self.m["id"]/"seed.json").exists())
            self.dg.assert_not_called()
            self.ai.assert_not_called()
            self.ws.assert_not_called()
            self.queue.assert_not_called()

    def test_local_endpoints_cannot_accidentally_call_cloud(self):
        self.start("local", False, "local")
        self.wait()
        self.advance(2,"finish")
        with patch.object(gemini,"proofread") as proofread, patch.object(simulation.local_models,"settings",return_value={"summary":False}):
            for suffix, body in [("/transcription", None), ("/proofread?version=0&final=true", None),
                                 ("/speaker-suggestions", {"version":0,"final":True}), ("/minutes", None)]:
                res = self.client.post(self.url+suffix, json=body)
                self.assertIn(res.status_code, (409,503), res.text)
            proofread.assert_not_called()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(self.url+"/live",headers={"origin":"https://testserver"}) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
        self.dg.assert_not_called()
        self.ai.assert_not_called()
        self.ws.assert_not_called()

    def test_local_not_ready_rejects_without_fallback_and_mismatches_reject(self):
        self.local_settings.return_value = {"configured":False,"summary":False,"message":"尚未就緒"}
        r = self.client.post(self.base+"/simulate",json={"provider":"local","mode":"local"})
        self.assertEqual(r.status_code,503)
        for provider, mode in [("local","replay"),("local","stream"),("cloud","local")]:
            r = self.client.post(self.base+"/simulate",json={"provider":provider,"mode":mode})
            self.assertEqual(r.status_code,422)
        self.local_asr.assert_not_called()
        self.dg.assert_not_called()

    def test_local_preparation_auth_and_cancel_never_publishes_unplayed_seed(self):
        entered, release = threading.Event(), threading.Event()
        def work(_):
            entered.set()
            release.wait(4)
            return self.rows
        self.local_asr.side_effect = work
        self.addCleanup(release.set)
        self.start("local", True, "local")
        self.assertTrue(entered.wait(2))
        with TestClient(self.client.app) as anon:
            self.assertEqual(anon.get(self.url+"/simulate/preparation").status_code,401)
        from server import app
        app.sessions.register("test-123456", {"email":"other@example.invalid"})
        uid = app.sessions.members()[0]["id"]
        app.sessions.review(uid, "approve")
        other = app.sessions.issue(False, owner=uid)[0]
        self.assertEqual(self.client.get(self.url+"/simulate/preparation",headers={"x-shengxu-session":other}).status_code,404)
        self.assertEqual(self.client.get(self.url+"/simulate/preparation").json()["status"],"working")
        self.assertEqual(self.client.post(self.url+"/simulate/progress",json={"position":0,"action":"finish"}).status_code,409)
        r = self.client.post(self.url+"/simulate/progress",json={"position":0,"action":"stop"})
        self.assertEqual(r.json()["state"],"stopped")
        self.assertEqual(self.client.get(self.url+"/simulate/preparation").json()["status"],"cancelled")
        release.set()
        self.wait()
        self.assertNotIn("seed",self.client.get(self.url+"/simulate/preparation").json())
        self.assertFalse((self.root/self.m["id"]/"seed.json").exists())
        self.assertFalse(self.speech()["turns"])
        self.local_ai.assert_not_called()
        self.dg.assert_not_called()
        self.ai.assert_not_called()

    def test_local_failure_stays_failed_and_cloud_keeps_original_provider(self):
        self.local_asr.side_effect = local_models.Problem("地端辨識測試失敗")
        self.start("local", False, "local")
        self.wait()
        state = self.client.get(self.url+"/simulate/preparation").json()
        self.assertEqual(state["status"], "failed")
        self.assertIn("地端辨識測試失敗", state["message"])
        self.dg.assert_not_called()
        self.start()
        self.assertEqual(self.m["model_provider"],"cloud")
        self.assertEqual(self.client.get(self.url+"/simulate/preparation").status_code,409)

    def test_local_summary_failure_is_retryable_without_cloud_fallback(self):
        self.local_ai.side_effect = local_models.Problem("地端摘要測試失敗")
        self.start("local", True, "local")
        self.wait()
        self.advance(322,"finish")
        self.assertEqual(self.speech()["minutes"]["status"], "failed")
        self.assertTrue(self.speech()["turns"])
        self.local_ai.side_effect = None
        self.assertEqual(self.client.post(self.url+"/minutes").status_code,202)
        self.wait()
        self.assertEqual(self.speech()["minutes"]["status"], "complete")
        self.assertEqual(self.local_asr.call_count, 1)
        self.ai.assert_not_called()
        self.dg.assert_not_called()

    def test_only_played_material_goes_to_optional_previews(self):
        self.start(summarize=True)
        self.advance(299.9)
        self.ai.assert_not_called()
        self.advance(300)
        self.advance(301)
        self.assertEqual(self.ai.call_count,1)
        self.assertNotIn("未來內容",str(self.ai.call_args))
        self.advance(322,"finish")
        self.advance(322,"finish")
        self.assertEqual(self.ai.call_count,2)
        self.assertTrue(self.ai.call_args.args[1])
        self.assertEqual(len(self.ai.call_args.args[0]),2)
        self.dg.assert_not_called()

    def test_stop_does_not_send_full_recording(self):
        for mode in ["stream","replay"]:
            self.start(mode,True)
            self.assertEqual(self.advance(2,"stop")["state"],"stopped")
            self.assertEqual(self.advance(2,"finish")["state"],"stopped")
            self.assertFalse(self.speech()["final"])
            self.assertNotIn("未來內容",str(self.speech()))
        self.dg.assert_not_called()
        self.ai.assert_not_called()

    def test_stop_before_first_sentence_keeps_quick_mark_visible(self):
        self.start()
        mark = dict(id="b"*32,tag="重點",spans=[dict(start=0,end=.5)])
        self.client.post(self.url+"/marks",json=mark).raise_for_status()
        self.advance(.5,"stop")
        rows = self.client.get("/api/meetings").json()
        speech = next(row for row in rows if row["id"] == self.m["id"])["speech"]
        self.assertFalse(speech["has_text"])
        self.assertEqual(speech["marks_version"],1)
        self.assertEqual(len(self.speech()["marks"]["items"]),1)

    def test_stream_final_dedup_and_immutable_original(self):
        self.assertIsNone(self.start("stream",True))
        self.assertEqual(self.client.put(self.url+"/parts/0",content=b"X").status_code,409)
        self.assertEqual(self.client.post(self.url+"/finish",json={"expected":1}).status_code,409)
        self.advance(1,"finish")
        self.advance(1,"finish")
        self.dg.assert_called_once_with(self.root/self.m["id"],0,0)
        self.assertEqual(self.ai.call_count,1)
        self.assertEqual(self.client.get(self.url+"/audio").content,audio())
        self.assertEqual(self.client.get(self.base+"/audio").content,audio())
        self.queue.assert_not_called()

    def test_invalid_source_and_session(self):
        with TestClient(self.client.app) as anon:
            self.assertEqual(anon.post(self.base+"/simulate",json={"mode":"stream"}).status_code,401)
        self.assertEqual(self.client.post(self.base+"/simulate/progress",json={"position":1}).status_code,409)
        self.start()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(self.url+"/live",headers={"origin":"https://testserver"}) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
        self.ws.assert_not_called()
        transcription.save(self.source,dict(final=False,status="preview",turns=self.rows))
        self.assertEqual(self.client.post(self.base+"/simulate",json={"mode":"replay"}).status_code,409)

    def test_practice_upload_no_drive(self):
        key = secrets.token_hex(16)
        raw = audio()
        url = "/api/uploads/"+key+"?offset=0&size="+str(len(raw))
        headers = {"X-ShengXu-Filename":"practice.wav"}
        r = self.client.put(url+"&practice=true",headers=headers,content=raw)
        self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(self.client.put(url,headers=headers,content=raw).status_code,409)
        self.queue.assert_not_called()

    def test_pcm_follows_file_clock_and_pause(self):
        class Browser:
            times = iter(["0.5","0.5","0.75","1.25","stop"])
            async def receive(self):
                return {"type":"websocket.receive","text":next(self.times)}
        class Provider:
            sent = []
            async def send(self, data):
                self.sent.append(data)
        upstream = Provider()
        asyncio.run(simulation.feed(Browser(),upstream,self.source,lambda:True))
        self.assertEqual(len(b"".join(upstream.sent[:-1])),40000)
        self.assertEqual(upstream.sent[-1],'{"type":"CloseStream"}')
