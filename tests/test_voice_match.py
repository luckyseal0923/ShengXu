import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server import marks, speakers, transcription, voice_match as vm, voice_model
from server.sessions import Sessions


class VoiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        token = "local-test-sound-only"
        self.enterContext(patch.dict(os.environ, SHENGXU_TOKEN=token, SHENGXU_DATA=temp.name, DEEPGRAM_API_KEY="fake"))
        from server import app
        self.app = app
        sessions = Sessions(root,token)
        self.enterContext(patch.multiple(app,DATA=root,TOKEN=token,sessions=sessions))
        self.enterContext(patch.object(voice_model,"PATH",Path(__file__)))
        self.tab = sessions.issue(False)[0]
        self.client = self.enterContext(TestClient(app.app,base_url="https://testserver",
                         headers={"x-shengxu-session":self.tab}))
        self.origin = {"origin":"https://testserver"}
        self.url = "/api/meetings?transcribe=true&stream=true"
        m = self.client.post(self.url+"&match=true").json()
        self.d = root/m["id"]
        self.base = "/api/meetings/"+m["id"]
        self.turns = [dict(at=i*4,end=i*4+3,speaker=0,text="第"+str(i)+"段") for i in range(4)]
        self.speech = dict(status="preview",turns=self.turns,final=False,names={})
        transcription.save(self.d,self.speech)
        self.edit = speakers.Edit(id="a"*32,action="assign",target="new",version=0,final=False,refs=[2])
        speakers.apply(self.d,self.speech,self.edit)
        self.learn = dict(action="learn",ref=2,id=self.edit.id)

    def test_auth_and_opt_in(self):
        opt_out = self.client.post(self.url).json()
        for path,token,origin in [(self.base,self.tab,{"origin":"https://invalid.test"}),
              (self.base,"wrong",self.origin),("/api/meetings/"+opt_out["id"],self.tab,self.origin)]:
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(path+"/voice-match",headers=origin) as ws:
                    ws.send_text(token)
                    ws.receive_json()
        self.assertNotIn(self.d,vm._active)

    def test_session_hints_only_forward_and_deleted_sample_evicted(self):
        with patch.object(voice_model,"vector",return_value=np.array([1.,0.])), self.client.websocket_connect(
                self.base+"/voice-match",headers=self.origin) as ws:
            ws.send_text(self.tab)
            self.assertEqual(ws.receive_json()["action"],"ready")
            s=vm._active[self.d]
            for i in range(160):
                vm.observe(self.d,3200*i,bytes(3200))
            ws.send_json(self.learn)
            self.assertEqual(ws.receive_json()["learned"],"r0")
            for ref in [1,2,3]:
                ws.send_json(dict(action="compare",ref=ref))
                self.assertEqual(ws.receive_json().get("suggestion"),"r0" if ref==3 else None)
            self.assertEqual(len(marks.read(self.d)["items"]),1)
            self.assertEqual(transcription.status(self.d)["turns"],self.turns)
            marks.change(self.d,self.edit.id)
            ws.send_json(dict(action="sync"))
            self.assertEqual(ws.receive_json()["refs"],[])
            ws.send_text("stop")
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        self.assertNotIn(self.d,vm._active)
        self.assertFalse(s.frames or s.samples)
        self.assertEqual({p.name for p in self.d.iterdir()},{"meeting.json","parts","marks.json","speech.json"})

    def test_unusable_audio_and_short_overlap(self):
        s=vm.Session(self.d,False)
        self.assertEqual(s.run(self.learn)["reason"],"audio")
        s.append(0,bytes(32000*16))
        self.assertEqual(s.run(self.learn)["reason"],"quiet")
        self.turns[2]["at"]=6.8
        transcription.save(self.d,self.speech)
        self.assertEqual(s.run(self.learn)["reason"],"overlap")
        self.turns[2]["at"]=8
        self.turns[3]["end"]=12.7
        transcription.save(self.d,self.speech)
        edit=speakers.Edit(id="b"*32,action="assign",target="r0",refs=[4],version=1,final=False)
        speakers.apply(self.d,self.speech,edit)
        self.assertEqual(s.run(dict(action="learn",ref=4,id=edit.id))["reason"],"short")
        self.assertEqual(s.run(dict(action="compare",ref=1))["reason"],"skip")
        self.assertFalse(s.samples)

    def test_quiet_weak_and_ambiguous(self):
        self.assertIsNone(voice_model.vector(bytes(64000),1))
        data={1:("id","r1",np.array([1.,0.]))}
        self.assertIsNone(vm.winner(data,np.array([.5,.6]),3))
        data[2]=("id2","r2",np.array([.96,.28]))
        self.assertIsNone(vm.winner(data,np.array([1.,0.]),3))
        self.assertEqual(vm.winner(data,np.array([1.,0.]),2),"r1")

    def test_expiry_and_session_isolation(self):
        a,b=vm.Session(self.d,False), vm.Session(self.d.parent/"other",False)
        a.append(0,bytes(3200))
        a.append(vm.WINDOW+3200,bytes(3200))
        self.assertEqual(a.clip(0,1600),b"")
        self.assertEqual(len(a.frames),1)
        self.assertFalse(b.frames)
        with self.client.websocket_connect(self.base+"/voice-match",headers=self.origin) as ws:
            ws.send_text(self.tab)
            ws.receive_json()
            self.client.delete("/api/session")
            ws.send_json(dict(action="sync"))
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()
        self.assertNotIn(self.d,vm._active)

    def test_limit_examples_and_skip_manual_target(self):
        s=vm.Session(self.d,False)
        s.append(0,bytes(32000*16))
        with patch.object(voice_model,"vector",return_value=np.array([1.,0.])):
            s.run(self.learn)
            for ref in [1,3,4]:
                edit=speakers.Edit(id=f"{ref:032x}",action="assign",target="r0",refs=[ref],
                      version=marks.read(self.d)["version"],final=False)
                speakers.apply(self.d,self.speech,edit)
                self.assertNotIn("suggestion",s.run(dict(action="compare",ref=ref)))
                s.run(dict(action="learn",ref=ref,id=edit.id))
            self.assertEqual(list(s.samples),[1,3,4])
