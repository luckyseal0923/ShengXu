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
        self.enterContext(patch.object(voice_model,"configured",return_value=True))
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

    def trained(self):
        # Simulate three different utterances arriving before a fourth one.
        s=vm.Session(self.d,False)
        s.append(0,bytes(32000*16))
        self.enterContext(patch.object(voice_model,"vector",return_value=np.array([1.,0.])))
        transcription.save(self.d,{**self.speech,"turns":self.turns[:3]})
        self.assertEqual(s.run(self.learn)["counts"],{"r0":1})
        for ref in (1,3):
            edit=speakers.Edit(id=f"{ref:032x}",action="assign",target="r0",refs=[ref],
                   version=marks.read(self.d)["version"],final=False)
            speakers.apply(self.d,self.speech,edit)
            result=s.run(dict(action="learn",ref=ref,id=edit.id))
            self.assertEqual(result["counts"],{"r0":2 if ref==1 else 3})
        transcription.save(self.d,self.speech)
        return s

    def test_high_match_auto_undo_and_manual_only_minutes(self):
        s=self.trained()
        self.assertTrue(s.run(dict(action="compare",ref=4,quiet=True))["eligible"])
        result=s.run(dict(action="apply",ref=4))
        self.assertEqual(result["applied"],"r0")
        data=marks.read(self.d)
        self.assertFalse(data["voice_checks"])
        item=data["items"][-1]
        self.assertTrue(item["automatic"])
        self.assertEqual(data["summary_version"],3)
        projected=speakers.project(self.speech,data)["voices"][3][0]
        self.assertEqual(projected["who"],"r0")
        self.assertEqual(projected["autoId"],item["id"])
        self.assertEqual(speakers.for_minutes(self.speech,data)[3]["speaker"],0)
        self.assertEqual(s.run(dict(action="learn",ref=4,id=item["id"]))["reason"],"invalid")
        self.assertEqual(len(s.samples),3)
        marks.change(self.d,item["id"])
        self.assertEqual(s.run(dict(action="sync"))["reset"],["r0"])
        self.assertFalse(s.samples)
        self.assertNotIn(3,speakers.project(self.speech,marks.read(self.d))["voices"])

    def test_quiet_suggestion_persists_without_audio_or_summary_edit(self):
        s=self.trained()
        self.turns[3].update(speaker=1,end=13.7)
        transcription.save(self.d,self.speech)
        result=s.run(dict(action="compare",ref=4,quiet=True))
        self.assertNotIn("eligible",result)
        check=result["check"]
        self.assertEqual(check["reason"],"short")
        self.assertEqual(s.run(dict(action="compare",ref=4,quiet=True))["check"],check)
        s.close()
        data=marks.read(self.d)
        self.assertEqual(data["version"],3)
        self.assertEqual(set(data["voice_checks"][check["id"]]),{"id","span","who","anchors","reason"})
        self.assertEqual(speakers.for_minutes(self.speech,data)[3]["speaker"],1)
        self.speech.update(final=True,status="complete")
        transcription.save(self.d,self.speech)
        self.assertEqual(self.client.get(self.base+"/transcription").json()["checks"],[check])
        self.client.delete(self.base+"/marks/"+check["id"]).raise_for_status()
        self.assertFalse(self.client.get(self.base+"/transcription").json()["checks"])
        self.assertEqual(marks.read(self.d)["summary_version"],3)

    def test_quiet_resegmentation_and_manual_confirmation(self):
        s=self.trained()
        s.after["r0"]=4
        self.assertNotIn("check",s.run(dict(action="compare",ref=4)))
        result=s.run(dict(action="compare",ref=4,quiet=True))
        self.assertEqual(result["check"]["reason"],"earlier")
        changed={**self.speech,"turns":self.turns[:3],"final":True}
        self.assertIsNone(speakers.project(changed,marks.read(self.d))["checks"][0]["ref"])
        edit=speakers.Edit(id="d"*32,action="assign",target="r0",refs=[4],version=3,final=False,accepted_match=True)
        speakers.apply(self.d,self.speech,edit)
        self.assertFalse(marks.read(self.d)["voice_checks"])
        self.assertEqual(speakers.for_minutes(self.speech,marks.read(self.d))[3]["speaker"],"r0")

    def test_manual_edit_wins_and_no_forged_or_stale_apply(self):
        s=self.trained()
        self.assertEqual(s.run(dict(action="apply",ref=4))["reason"],"invalid")
        s.run(dict(action="compare",ref=4))
        self.assertEqual(s.run(dict(action="apply",ref=1))["reason"],"invalid")
        s.run(dict(action="compare",ref=4))
        edit=speakers.Edit(id="c"*32,action="assign",target="new",refs=[4],version=3,final=False)
        speakers.apply(self.d,self.speech,edit)
        self.assertEqual(s.run(dict(action="apply",ref=4))["reason"],"invalid")
        self.assertEqual(s.run(dict(action="compare",ref=4))["reason"],"skip")
        self.assertEqual(marks.read(self.d)["items"][-1]["id"],edit.id)

    def test_no_backfill_short_or_missing_confirmation(self):
        s=self.trained()
        s.after["r0"]=4
        self.assertEqual(s.run(dict(action="compare",ref=4))["reviewReason"],"earlier")
        s.after["r0"]=3
        self.turns[3]["end"]=13.7
        transcription.save(self.d,self.speech)
        self.assertEqual(s.run(dict(action="compare",ref=4))["reviewReason"],"short")
        self.turns[3]["end"]=15
        transcription.save(self.d,self.speech)
        marks.change(self.d,self.edit.id)
        result=s.run(dict(action="compare",ref=4))
        self.assertEqual(result["suggestion"],"r0")
        self.assertNotIn("eligible",result)
        self.assertEqual(result["counts"],{"r0":2})
        self.assertEqual(result["reviewReason"],"examples")

    def test_strict_threshold_margin_and_sample_consistency(self):
        query=np.array([1.,0.])
        samples={i:("id","r0",query) for i in [1,2,3]}
        self.assertEqual(vm.classify(samples,query,8),("r0",True))
        self.assertEqual(vm.classify(samples,query,3),("r0",False))
        self.assertEqual(vm.classify(samples,np.array([.83,.55]),8),("r0",False))
        samples[4]=("other","r1",np.array([.88,.475]))
        self.assertEqual(vm.classify(samples,query,8),("r0",False))
        del samples[4]
        samples[2]=("id","r0",np.array([.84,.543]))
        samples[3]=("id","r0",np.array([.84,-.543]))
        self.assertEqual(vm.classify(samples,query,8),("r0",False))

    def test_turn_audio_auth_and_boundaries_for_parts_and_archived_audio(self):
        import io,wave
        buf=io.BytesIO()
        with wave.open(buf,"wb") as out:
            out.setparams((1,2,16000,0,"NONE","NONE"))
            out.writeframes(np.repeat(np.array([31,62,93,124],dtype="<i2"),64000).tobytes())
        wav=buf.getvalue()
        url=self.base+"/turn-audio/2?start=64000&end=112000"
        with TestClient(self.app.app,base_url="https://testserver") as guest:
            self.assertEqual(guest.get(url).status_code,401)
        self.assertEqual(self.client.get(url).status_code,409)
        m=self.app.read(self.d)
        for i,part in enumerate([wav[:170001],wav[170001:]]):
            (self.d/"parts"/f"{i}.bin").write_bytes(part)
            m["parts"][str(i)]={"size":len(part)}
        self.app.write(self.d,m)
        res=self.client.get(url)
        self.assertEqual(res.content,b"\x3e\x00"*48000)
        self.assertEqual(res.headers["cache-control"],"no-store")
        (self.d/"recording.original").write_bytes(wav)
        self.app.write(self.d,{**m,"state":"complete"})
        self.assertEqual(self.client.get(url).content,res.content)
        self.assertEqual(self.client.get(url.replace("112000","128000")).status_code,409)
        self.assertEqual(self.client.get(url.replace("/2?","/0?")).status_code,409)
