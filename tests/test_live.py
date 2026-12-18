import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import live, marks, minutes, transcription, gemini
from server.segments import Segmenter, batch_turns
from server.sessions import Sessions


def word(text, start, speaker=0):
    return dict(punctuated_word=text, start=start, end=start+.2, speaker=speaker)


def event(words, final=True, pause=False):
    alt = {"words": words, "transcript": "".join(w["punctuated_word"] for w in words)}
    return dict(type="Results", is_final=final, speech_final=pause, channel={"alternatives":[alt]})


class Segments(unittest.TestCase):
    def test_partial_short_pause_and_long_pause(self):
        p = Segmenter()
        self.assertEqual(p.event(event([word("週一",0)],False)),([], "週一"))
        self.assertEqual(p.event(event([word("週三",0)],True,True)),([], "週三"))
        self.assertEqual(p.event(event([word("試辦",.6)])),([], "週三試辦"))
        self.assertEqual(p.event({"type":"UtteranceEnd","last_word_end":.2}),([],None))
        self.assertEqual(p.event({"type":"UtteranceEnd","last_word_end":.8})[0][0]["text"],"週三試辦")

    def test_speaker_pause_and_length(self):
        words = [word("嗯",0),word("現在",.3),word("開會。",.7),word("先試辦",1),word("好",1.3,1),word("等等",3,1)]
        rows = batch_turns([{"words":words}])
        self.assertEqual([t["text"] for t in rows],["嗯現在開會。","先試辦","好","等等"])
        self.assertEqual(rows[2]["speaker"],1)
        text = "今天討論有關下個月新進同仁的教育訓練"
        rows = Segmenter().add([word(text,0),word("下一題",.8)])
        self.assertEqual(rows[0]["text"],text)
        p = Segmenter()
        rows = p.add([word("甲",i*.33) for i in range(125)]) + p.flush()
        self.assertEqual(sum(len(r["text"]) for r in rows),125)
        self.assertTrue(all(len(r["text"]) <= 78 for r in rows))


class Provider:
    def __init__(self):
        self.queue = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def send(self, data):
        if isinstance(data,bytes):
            await self.queue.put(event([word("暫時",0)],False))
            await self.queue.put(event([word("最後決議。",0),word("收到。",.4,1)]))

    def __aiter__(self):
        return self

    async def __anext__(self):
        return json.dumps(await self.queue.get())


class Live(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        token = "mock-live-test-only"
        self.enterContext(patch.dict(os.environ, SHENGXU_DATA=tmp.name, SHENGXU_TOKEN=token,
                                     DEEPGRAM_API_KEY="mock-dg", GEMINI_API_KEY="mock-g"))
        from server import app
        sessions = Sessions(root,token)
        self.enterContext(patch.multiple(app, DATA=root, TOKEN=token, sessions=sessions))
        self.enterContext(patch.object(app, "queue_drive_upload"))
        self.tab = sessions.issue(False)[0]
        self.client = self.enterContext(TestClient(app.app,base_url="https://testserver",
                                                   headers={"x-shengxu-session":self.tab}))
        self.origin = {"origin":"https://testserver"}
        m = self.client.post("/api/meetings?transcribe=true&stream=true&summarize=true").json()
        self.d = root/m["id"]
        self.base = "/api/meetings/"+m["id"]
        self.dg = self.enterContext(patch.object(live,"connect",side_effect=lambda *a,**kw:Provider()))
        self.mock = self.enterContext(patch.object(gemini,"summarize",return_value={"overview":"摘要"}))
        self.addCleanup(self.wait)

    def wait(self):
        for pool in [transcription._pool,minutes._pool]:
            pool.submit(lambda:None).result(8)

    def test_auth_and_consent(self):
        for origin,tab in [("https://wrong.example",self.tab),("https://testserver","invalid")]:
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/api/meetings/"+self.d.name+"/live",headers={"origin":origin}) as ws:
                    ws.send_text(tab)
                    ws.receive_json()
        m = self.client.post("/api/meetings").json()
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/api/meetings/"+m["id"]+"/live",headers=self.origin) as ws:
                ws.send_text(self.tab)
                ws.receive_json()
        self.dg.assert_not_called()
        with TestClient(self.client.app) as anon:
            self.assertEqual(anon.delete(self.base+"/marks/abc").status_code,401)

    def test_single_pass_final_realign_and_revision(self):
        mark = dict(id="a"*32,tag="下次追蹤",spans=[dict(start=0,end=.2),dict(start=.4,end=.6)])
        for _ in range(2):
            self.assertEqual(self.client.post(self.base+"/marks",json=mark).json()["version"],1)
        with self.client.websocket_connect(self.base+"/live", headers=self.origin) as ws:
            ws.send_text(self.tab)
            self.assertEqual(ws.receive_json()["kind"],"ready")
            ws.send_bytes(bytes(3200))
            self.assertEqual(ws.receive_json()["text"],"暫時")
            self.assertEqual(ws.receive_json()["count"],2)
            with patch.object(transcription,"transcribe") as batch:
                self.client.put(self.base+"/parts/0",content=b"test")
                self.wait()
                batch.assert_not_called()
                self.assertEqual(self.mock.call_args.args[2]["marks"][0]["refs"],[1,2])
            ws.send_text("stop")
        turns = [dict(at=0,end=.7,speaker=5,text="整場重切。")]
        with patch.object(transcription,"transcribe",return_value=(16000,turns)) as batch:
            self.client.post(self.base+"/finish",json={"expected":1})
            self.wait()
            batch.assert_called_once_with(self.d,0,0)
        self.assertEqual(self.mock.call_args.args[2]["marks"][0]["refs"],[1])
        data = self.client.get(self.base+"/transcription").json()
        self.assertTrue(data["final"])
        self.assertNotIn("暫時",str(data))
        self.assertFalse(data["minutes"]["stale"])
        self.client.delete(self.base+"/marks/"+mark["id"])
        self.assertTrue(self.client.get(self.base+"/transcription").json()["minutes"]["stale"])
        self.client.post(self.base+"/minutes")
        self.wait()
        self.assertEqual(self.mock.call_count,3)
        self.assertEqual(self.mock.call_args.args[2]["marks"],[])

    def test_health_check_is_authorized_and_never_sent_to_the_model(self):
        provider = Provider()
        with patch.object(live, 'connect', return_value=provider), patch.object(provider, 'send', wraps=provider.send) as send:
            with self.client.websocket_connect(self.base+'/live', headers=self.origin) as ws:
                ws.send_text(self.tab)
                self.assertTrue(ws.receive_json()['health_check'])
                ws.send_text('check')
                self.assertEqual(ws.receive_json(), {'kind': 'health'})
                send.assert_not_called()
                ws.send_bytes(bytes(3200))
                self.assertEqual(ws.receive_json()['text'], '暫時')
                self.assertEqual(ws.receive_json()['count'], 2)
                ws.send_text('stop')

    def test_health_check_rejects_a_revoked_session(self):
        with self.client.websocket_connect(self.base+'/live', headers=self.origin) as ws:
            ws.send_text(self.tab);ws.receive_json()
            self.client.delete('/api/session').raise_for_status()
            ws.send_text('check')
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()

    def test_failure_fallback_and_skip(self):
        self.assertTrue(transcription.claim_stream(self.d))
        transcription.commit_stream(self.d,[dict(at=0,end=1.2,text="已辨識",speaker=0)])
        transcription.release_stream(self.d)
        with patch.object(transcription,"transcribe",return_value=(40000,[dict(at=0,end=1,speaker=1,text="補上")])) as batch:
            self.client.put(self.base+"/parts/0",content=b"sample")
            self.wait()
            batch.assert_called_once_with(self.d,1,19200)
        data = transcription.status(self.d)
        self.assertEqual(data["turns"][-1]["end"],2.2)
        self.assertEqual(data["turns"][-1]["at"],1.2)

    def test_unmatched_and_invalid(self):
        m = dict(id="a"*32,tag="校正",spans=[dict(start=3,end=4)],note="詞彙")
        self.assertTrue(marks.align([m],[dict(at=1,end=2)])[0]["review"])
        self.assertTrue(marks.align([m],[dict(at=3,end=3.5),dict(at=3.5,end=4)])[0]["review"])
        m["spans"][0]["end"] = 1
        self.assertEqual(self.client.post(self.base+"/marks",json=m).status_code,422)
