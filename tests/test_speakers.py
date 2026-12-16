import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from server import speakers, transcription, marks, gemini, minutes


class Speakers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        token = "local-speakers-only"
        self.use(patch.dict(os.environ, SHENGXU_TOKEN=token, SHENGXU_DATA=temp.name,
                            GEMINI_API_KEY="mock-gemini", DEEPGRAM_API_KEY="mock-speech"))
        from server import app
        self.use(patch.multiple(app, DATA=Path(temp.name), TOKEN=token))
        self.post = self.use(patch.object(gemini.requests,"post"))
        self.client = TestClient(app.app,headers={"Authorization":"Bearer "+token})
        self.addCleanup(self.client.close)
        self.plan = dict(attendees=6,roles=["教學組","主持人","旁聽者"])
        created = self.client.post("/api/meetings",json=self.plan).json()
        self.base = "/api/meetings/"+created["id"]
        self.d = Path(temp.name)/created["id"]
        self.turns = [dict(at=i*3,end=i*3+2,text=text,speaker=s) for i,(s,text) in enumerate(
            [(0,"我是主持人。"),(1,"我是教學組。"),(0,"你同意嗎？同意。"),(2,"請追蹤。")])]
        self.speech = dict(status="preview",turns=self.turns,final=False,names={"0":"人名保密"})
        transcription.save(self.d,self.speech)

    def use(self,ctx):
        self.addCleanup(ctx.stop)
        return ctx.start()

    def data(self):
        return self.client.get(self.base+"/transcription").json()

    def edit(self,refs,target,**kw):
        v=marks.read(self.d)["version"]
        body = dict(id=f"{v:032x}",version=v,refs=refs,target=target,action="assign",final=False)
        return self.client.post(self.base+"/speaker-edits", json={**body,**kw})

    def test_six_attending_three_speaking(self):
        data=self.data()
        self.assertIsNone(data["marks"]["plan"]["expected"])
        self.assertEqual(len(set(t["speaker"] for t in data["turns"])),3)
        self.assertFalse(data["voices"])
        self.assertEqual(self.client.put(self.base+"/speaker-plan?version=1",json=dict(attendees=6,expected=7)).status_code,422)
        self.assertEqual(self.client.put(self.base+"/speaker-plan?version=1",json=dict(attendees=6,expected=3)).status_code,200)
        self.assertEqual(self.data()["turns"],self.turns)
        self.post.assert_not_called()

    def test_multiple_roles_version_guard_and_undo(self):
        response=self.edit([1,3],"r1").json()
        self.assertEqual(set(response["voices"]),{"0","2"})
        self.assertEqual(self.edit([2],"r0",version=1).status_code,409)
        self.assertEqual(self.client.put(self.base+"/speaker-plan?version=2",json=dict(roles=["B","A"])).status_code,409)
        self.client.delete(self.base+"/marks/"+response["marks"]["items"][0]["id"]).raise_for_status()
        self.assertEqual(self.data()["voices"],{})
        self.assertEqual(self.data()["turns"],self.turns)

    def test_attendance_change_does_not_rebill_summary(self):
        with patch.object(gemini,"summarize",return_value={"overview":"摘要"}) as fake:
            minutes.enqueue(self.d,self.speech)
            minutes._pool.submit(lambda:None).result(5)
            self.client.put(self.base+"/speaker-plan?version=1",json=dict(attendees=8)).raise_for_status()
            minutes.enqueue(self.d,self.speech)
            minutes._pool.submit(lambda:None).result(5)
            fake.assert_called_once()
            self.assertFalse(self.data()["minutes"]["stale"])

    def test_split_merge_and_anonymous_summary(self):
        self.edit([3],"v0",action="split",other="r0",cut=5).raise_for_status()
        parts=self.data()["voices"]["2"]
        self.assertEqual([p["text"] for p in parts],["你同意嗎？","同意。"])
        with patch.object(gemini,"summarize",return_value={"overview":"測試摘要"}) as fake:
            minutes.enqueue(self.d,self.speech)
            minutes._pool.submit(lambda:None).result(5)
            sent=fake.call_args.args[0]
            self.assertEqual(sent[2]["speaker"],[[0,"你同意嗎？"],["r0","同意。"]])
            self.assertNotIn("旁聽者",str(fake.call_args))
            self.assertNotIn("人名保密",str(fake.call_args))
        self.edit([],"r0",action="merge",other="v0").raise_for_status()
        result=self.data()
        self.assertEqual(result["voices"]["2"],[{"who":"r0","text":self.turns[2]["text"]}])
        self.assertEqual(result["voices"]["0"][0]["who"],"r0")
        self.assertTrue(result["minutes"]["stale"])

    def test_realign_by_time_not_live_id(self):
        self.edit([2],"v0").raise_for_status()
        self.edit([4],"r1").raise_for_status()
        self.turns[1]["at"]+=.08
        self.turns[0]["speaker"]=5
        self.speech.update(final=True,status="complete")
        transcription.save(self.d,self.speech)
        data=self.data()
        self.assertEqual(data["voices"]["1"][0]["who"],"d5")
        self.assertEqual(data["voices"]["3"][0]["who"],"r1")
        self.assertEqual(data["review"],[])
        self.assertEqual(self.edit([1],"r0").status_code,409)

    def test_review_new_boundaries_and_changed_text(self):
        self.edit([3],"v0",other="r1",action="split",cut=5).raise_for_status()
        self.edit([1],"r0").raise_for_status()
        self.turns[2]["text"]="整段文字變動"
        self.turns[0]["end"]=6
        self.speech.update(final=True,status="complete")
        transcription.save(self.d,self.speech)
        data=self.data()
        self.assertEqual(len(data["review"]),2)
        self.assertEqual(data["voices"],{})

    def test_suggestions_need_review_and_evidence(self):
        suggestion=dict(ref=2,target="r0",evidence="我是教學組",reason="自我介紹")
        candidates=[dict(suggestion,ref=8),dict(suggestion,target="r100"),dict(suggestion,evidence="錯誤"),
                    dict(suggestion,ref=1,evidence="主持人"),suggestion,suggestion]
        response=self.post.return_value.__enter__.return_value
        response.status_code=200
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[
            {"text":json.dumps({"suggestions":candidates})}]}}]}
        url=self.base+"/speaker-suggestions"
        r=self.client.post(url,json=dict(version=1,final=False,refs=[2]))
        self.assertEqual(r.json(),[suggestion])
        sent=self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertNotIn("人名保密",sent)
        self.assertNotIn("attendees",sent)
        self.assertFalse(self.data()["voices"])
        self.edit([2],"r0").raise_for_status()
        self.assertEqual(self.client.post(url,json=dict(version=2,final=False,refs=[2])).status_code,409)
        self.post.assert_called_once()

    def test_invalid_target_split_and_auth(self):
        self.assertEqual(self.edit([1],"r99").status_code,409)
        self.assertEqual(self.edit([2,3],"v0",action="split",other="r1",cut=1).status_code,409)
        self.assertEqual(self.edit([3],"v0",action="split",other="r1",cut=999).status_code,409)
        with TestClient(self.client.app) as anon:
            for path,body in [("speaker-plan?version=0",self.plan),
                              ("speaker-edits",dict(id="a"*32,version=1,final=False,target="r1",action="assign",refs=[1])),
                              ("speaker-suggestions",dict(version=1,final=False))]:
                method="PUT" if path.startswith("speaker-plan") else "POST"
                self.assertEqual(anon.request(method,self.base+"/"+path,json=body).status_code,401)
        self.post.assert_not_called()

    def test_replay_plan_and_correction_survive_completion(self):
        from server import app
        record = app.read(self.d)
        record.update(state="complete",mime="audio/wav")
        app.write(self.d,record)
        (self.d/"recording.original").write_bytes(b"fixture")
        transcription.save(self.d,{**self.speech,"final":True,"status":"complete"})
        original=self.d
        result=self.client.post(self.base+"/simulate",json={"mode":"replay","plan":self.plan})
        result.raise_for_status()
        meeting=result.json()["meeting"]
        self.base="/api/meetings/"+meeting["id"]
        self.d=self.d.parent/meeting["id"]
        self.client.post(self.base+"/simulate/progress",json={"position":5}).raise_for_status()
        self.assertEqual(len(self.data()["turns"]),2)
        self.edit([2],"r0").raise_for_status()
        self.client.post(self.base+"/simulate/progress",json={"position":11,"action":"finish"}).raise_for_status()
        data=self.data()
        self.assertTrue(data["final"])
        self.assertEqual(data["voices"]["1"][0]["who"],"r0")
        self.assertEqual(data["marks"]["plan"]["attendees"],6)
        self.assertEqual(marks.read(original)["items"],[])
        self.post.assert_not_called()
