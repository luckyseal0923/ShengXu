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
        self.use(patch.multiple(app, DATA=Path(temp.name), TOKEN=token, sessions=app.Sessions(Path(temp.name),token)))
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

    def rename(self, key, name, **kwargs):
        return self.client.put(self.base+"/speaker-name", json=dict(key=key,name=name,**kwargs))

    def test_preview_names_and_role_do_not_change_transcript_or_feedback(self):
        role = self.edit([2],"new").json()["marks"]["plan"]["roles"][-1]
        raw = (self.d/"speech.json").read_bytes()
        feedback = marks.read(self.d)
        self.rename("v0","  王老師  ").raise_for_status()
        self.rename("r3","陳主任",role=role).raise_for_status()
        data = self.data()
        self.assertEqual(data["aliases"], {"v0":"王老師","r3":"陳主任"})
        self.assertEqual(data["aliasRevision"],2)
        self.assertEqual((self.d/"speech.json").read_bytes(),raw)
        self.assertEqual(data["marks"],feedback)
        self.assertNotIn("王老師",str(speakers.for_minutes(data,feedback)))
        self.assertNotIn("陳主任",str(speakers.for_minutes(data,feedback)))
        self.post.assert_not_called()
        self.turns[0]["speaker"] = self.turns[2]["speaker"] = 9
        self.speech.update(final=True,names={},status="complete")
        transcription.save(self.d,self.speech)
        self.assertEqual(self.data()["aliases"],{"d9":"王老師","r3":"陳主任"})
        self.rename("d9","").raise_for_status()
        self.assertEqual(self.data()["aliases"]["d9"],"")

    def test_changed_or_ambiguous_speaker_is_not_named_by_number(self):
        self.rename("v0","林老師").raise_for_status()
        self.turns[2]["speaker"]=1
        self.speech.update(final=True,names={},status="complete")
        transcription.save(self.d,self.speech)
        self.assertEqual(self.data()["unmappedNames"],["林老師"])
        self.assertEqual(self.data()["aliases"],{})
        self.assertEqual(self.rename("v0","李老師").status_code,409)

    def test_validate_name_and_clear_replay_alias(self):
        self.assertEqual(self.rename("v9","甲").status_code,409)
        self.assertEqual(self.rename("r1","乙",role="不同角色").status_code,409)
        self.assertEqual(self.rename("v0","乙\n丙").status_code,409)
        self.assertEqual(self.rename("v0","名"*41).status_code,422)
        self.rename("v0","").raise_for_status()
        self.speech.update(final=True,status="complete")
        transcription.save(self.d,self.speech)
        self.assertEqual(self.data()["aliases"]["d0"],"")
        self.client.headers.clear()
        self.assertEqual(self.rename("d0","乙").status_code,401)

    def test_ignore_supports_old_and_new_labels(self):
        entry = dict(id="a"*32,tag="略過",spans=[dict(start=0,end=2)])
        self.assertEqual(marks.Mark(**entry).tag,"忽略")
        state=marks.read(self.d)
        state["items"].append(entry)
        (self.d/"marks.json").write_text(json.dumps(state),encoding="utf8")
        self.assertEqual(self.data()["marks"]["items"][0]["tag"],"忽略")
        self.client.delete(self.base+"/marks/"+entry["id"]).raise_for_status()
        self.client.post(self.base+"/marks",json={**entry,"tag":"忽略","id":"b"*32}).raise_for_status()
        self.assertEqual([m["tag"] for m in self.data()["marks"]["items"]],["忽略"])

    def test_meeting_background_is_optional_and_keeps_manual_speakers(self):
        role = self.edit([2],"new").json()["marks"]["plan"]["roles"][-1]
        details = dict(topic=" 教學會議 ",attendees=6,agenda="預算\n次期規劃",previous_minutes="未結案事項")
        response = self.client.put(self.base+"/speaker-plan?version=2",json=details)
        response.raise_for_status()
        plan = self.data()["marks"]["plan"]
        self.assertEqual(plan["topic"],"教學會議")
        self.assertEqual(plan["roles"][-1],role)
        self.assertEqual(self.data()["voices"]["1"][0]["who"],"r3")
        self.edit([4],"new").raise_for_status()
        self.assertEqual(self.data()["marks"]["plan"]["agenda"],details["agenda"])
        listing = self.client.get("/api/meetings").json()
        self.assertEqual(listing[0]["speech"]["topic"],"教學會議")
        self.assertNotIn("未結案事項",str(listing))
        self.assertNotIn("次期規劃",str(listing))
        self.assertEqual(self.client.post("/api/meetings",json={"agenda":"甲"*8001}).status_code,422)
        self.assertEqual(self.client.post("/api/meetings",json={"topic":"甲"*121}).status_code,422)
        self.assertEqual(self.client.post("/api/meetings",json={}).status_code,200)
        self.post.assert_not_called()

    def test_reference_material_is_separate_from_evidence_and_refreshes_summary(self):
        details = dict(attendees=735,topic="教學工作會議",agenda="場地",previous_minutes="上次決議由秘書於下週五處理")
        self.client.put(self.base+"/speaker-plan?version=1",json=details).raise_for_status()
        response = self.post.return_value.__enter__.return_value
        response.status_code = 200
        notes = dict(overview="測試",discussion=[],decisions=[],questions=[],
                     actions=[dict(text="待追蹤",owner="秘書",due="下週五",refs=[4])])
        response.json.return_value={"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":json.dumps(notes)}]}}]}
        for final in (False,True):
            self.speech.update(final=final)
            transcription.save(self.d,self.speech)
            minutes.enqueue(self.d,self.speech)
            minutes._pool.submit(lambda:None).result(5)
            raw=self.post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
            source=json.loads(raw)
            context=source.pop("會前參考")
            self.assertEqual(context,{"會議主題":details["topic"],"本次議程":"場地","上次會議紀錄":details["previous_minutes"]})
            self.assertNotIn("上次決議",str(source))
            for private in ["人名保密","旁聽者","735"]:
                self.assertNotIn(private,raw)
            action=self.data()["minutes"]["notes"]["actions"][0]
            self.assertEqual((action["owner"],action["due"]),("待確認","待確認"))
        self.client.put(self.base+"/speaker-plan?version=2",json={"attendees":7}).raise_for_status()
        self.assertFalse(self.data()["minutes"]["stale"])
        self.client.put(self.base+"/speaker-plan?version=3",json={"agenda":""}).raise_for_status()
        self.assertTrue(self.data()["minutes"]["stale"])
        self.assertEqual(self.post.call_count,2)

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
        result=self.client.post(self.base+"/simulate",json={"mode":"replay","plan":{**self.plan,"topic":"模擬會議","agenda":"教學試辦"}})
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
        self.assertEqual(data["marks"]["plan"]["agenda"],"教學試辦")
        self.assertFalse(marks.read(original)["plan"]["topic"])
        self.assertEqual(marks.read(original)["items"],[])
        self.post.assert_not_called()

    def test_add_and_reuse_manual_speaker_without_changing_other_turns(self):
        self.turns[3]["speaker"]=0
        transcription.save(self.d,self.speech)
        first=self.edit([3],"new").json()
        self.assertEqual(first["marks"]["version"],2)
        self.assertEqual(first["marks"]["plan"]["roles"][-1],"發言者 C")
        self.assertEqual(first["voices"],{"2":[{"who":"r3","text":self.turns[2]["text"]}]})
        repeated=self.edit([3],"new",id=f"{1:032x}",version=1)
        self.assertEqual(repeated.json(),first)
        self.edit([4],"r3").raise_for_status()
        updated=self.data()
        self.assertEqual(set(updated["voices"]),{"2","3"})
        self.assertEqual(updated["turns"],self.turns)
        self.assertEqual(updated["marks"]["plan"]["attendees"],6)
        self.assertNotIn("發言者 C",str(speakers.for_minutes(self.speech,marks.read(self.d))))
        self.post.assert_not_called()

    def test_provider_after_manual_and_accepted_match_do_not_collide(self):
        for t in self.turns:
            t["speaker"]=7
        transcription.save(self.d,{**self.speech,"turns":self.turns[:2]})
        first=self.edit([2],"new").json()
        self.assertEqual(first["marks"]["plan"]["roles"][-1],"發言者 B")
        self.turns[2]["speaker"]=1
        self.turns[3]["speaker"]=9
        transcription.save(self.d,self.speech)
        accepted=self.edit([3],"r3",accepted_match=True).json()
        self.assertTrue(accepted["voices"]["2"][0]["acceptedMatch"])
        self.assertEqual(self.data()["voices"],accepted["voices"])
        # Original 7 keeps A, confirmed 1 uses B, distinct 9 gets C.
        self.assertEqual(self.edit([4],"new").json()["marks"]["plan"]["roles"][-1],"發言者 D")
        self.assertEqual(self.data()["turns"],self.turns)
        self.post.assert_not_called()

    def test_legacy_codes_and_sparse_or_restarted_provider_ids(self):
        self.turns[0].update(speaker=7,part=1)
        self.turns[1].update(speaker=7,part=2)
        speech={**self.speech,"turns":self.turns[:2]}
        rows=speakers.all_rows(speech,{"items":[]})
        self.assertEqual(speakers.next_label(speech,["手動 B","旁聽"],rows),"發言者 D")
        rows[1]=[{"who":"r0","autoId":"id"}]
        self.assertEqual(speakers.next_label(speech,["手動 B","旁聽"],rows),"發言者 C")
        self.assertEqual(speakers.next_label(speech,list("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),rows),"發言者 28")

    def test_quick_speaker_is_atomic_and_keeps_split(self):
        self.assertEqual(self.edit([1,2],"new").status_code,409)
        self.assertEqual(self.edit([3],"new",version=0).status_code,409)
        self.assertEqual(self.edit([3],"new",action="split",other="v0",cut=99).status_code,409)
        self.assertEqual(self.data()["marks"]["version"],1)
        self.edit([3],"v0",action="split",other="new",cut=5).raise_for_status()
        self.assertEqual([p["who"] for p in self.data()["voices"]["2"]],["v0","r3"])
        self.edit([3],"new",action="split",other="r3",cut=5).raise_for_status()
        self.assertEqual([p["who"] for p in self.data()["voices"]["2"]],["r4","r3"])
        self.assertEqual(self.data()["marks"]["plan"]["roles"][-2:],["發言者 D","發言者 E"])
        self.post.assert_not_called()

    def test_quick_tags_and_speaker_edits_are_independent(self):
        span=speakers.span(self.turns[0])
        for i,tag in enumerate(["重點","待決議","下次追蹤"]):
            self.client.post(self.base+"/marks",json=dict(tag=tag,id=f"{100+i:032x}",spans=[span])).raise_for_status()
        self.edit([1],"v1").raise_for_status()
        self.client.delete(self.base+"/marks/"+f"{101:032x}").raise_for_status()
        data=self.data()
        self.assertEqual([m["tag"] for m in data["marks"]["items"]],["重點","下次追蹤","指定講者"])
        self.assertEqual(data["voices"]["0"][0]["who"],"v1")
        self.assertEqual(len(data["voices"]),1)
