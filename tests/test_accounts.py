from collections import deque
from contextlib import closing
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import wave

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.sessions import Sessions, password_hash


class Accounts(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        token = secrets.token_urlsafe(24)
        with patch.dict(os.environ,SHENGXU_DATA=tmp,SHENGXU_TOKEN=token):
            from server import app
        self.enterContext(patch.multiple(app, DATA=self.root, TOKEN=token,
                                         sessions=Sessions(self.root,token), _attempts=deque()))
        self.do_backup = app.queue_drive_upload
        self.queue = self.enterContext(patch.object(app,"queue_drive_upload"))
        self.app = app
        self.admin, self.a, self.b = [self.browser() for _ in range(3)]
        self.pw = secrets.token_urlsafe(18)+"012345"
        self.profile = dict(fullName="測試同仁",phone="02-12345678 分機 123",email="tester@example.org",
                            jobTitle="教師",department="教學部",organization="測試機構")
        self.admin.post("/api/login?persistent=true",json=dict(username="shengxu",password=token)).raise_for_status()

    def browser(self):
        return self.enterContext(TestClient(self.app.app,base_url="https://testserver",
                                 headers={"X-ShengXu-Session":"device"}))

    def register(self, client, name):
        profile = {**self.profile, "email":name.lower()+"@example.org"}
        response = client.post("/api/register",json=dict(password=self.pw,**profile))
        self.assertEqual(response.status_code,201)
        self.assertEqual(response.json(),{"status":"pending"})
        users = self.admin.get("/api/accounts").json()
        member = next(m for m in users if m["name"]==profile["email"])
        self.assertEqual(set(member),{"id","name","created","status","profile"})
        self.assertEqual(member["profile"],profile)
        return "/api/accounts/"+member["id"]

    def login(self,client,name):
        return client.post("/api/login?persistent=true",json=dict(username=name+"@example.org",password=self.pw))

    def approved(self,client,name):
        url = self.register(client,name)
        self.admin.post(url+"/approve").raise_for_status()
        self.login(client,name).raise_for_status()
        return url

    def test_interrupted_drive_job_does_not_stay_uploading(self):
        key=self.admin.post("/api/meetings").json()["id"]
        d=self.root/key
        m=self.app.read(d)
        m.update(state="complete",drive={"status":"uploading"})
        self.app.write(d,m)
        def status():
            return self.admin.get("/api/meetings").json()[0]["drive"]["status"]
        self.assertEqual(status(),"interrupted")
        with patch.object(self.app,"uploading",{("shengxu",key)}):
            self.assertEqual(status(),"uploading")
        self.assertEqual(self.app.read(d)["drive"]["status"],"uploading")
        self.queue.assert_not_called()

    def test_contacts_required_and_private(self):
        data = dict(password=self.pw,**self.profile)
        for key in self.profile:
            result=self.a.post("/api/register",json={**data,key:" "})
            self.assertEqual(result.status_code,400)
            self.assertNotIn(self.pw,result.text)
        for key, value in (("phone","abc"),("email","test@"),("username","../bad"),("password","x")):
            self.assertEqual(self.a.post("/api/register",json={**data,key:value}).status_code,400)
        self.assertEqual(self.a.post("/api/register",headers={"Sec-Fetch-Site":"cross-site"},json=data).status_code,403)
        self.assertEqual(self.a.post("/api/register",json={**data,"username":"ShengXu"}).status_code,400)
        self.assertEqual(self.admin.get("/api/accounts").json(),[])

    def test_member_password_requires_six_digits_anywhere(self):
        for invalid in ("12345", "long-password-12!345", "abcdef", "a"*251+"123456"):
            response = self.a.post("/api/register",json=dict(password=invalid,**self.profile))
            self.assertEqual(response.status_code,400)
            self.assertIn("6 個數字",response.text)
        for name, password in (("plain","001234"),("mixed","A1!23b4#56"),("extra","1234567")):
            self.pw = password
            self.approved(self.a,name)
            self.assertEqual(self.a.get("/api/session").json()["username"],name+"@example.org")

    def test_email_is_unique_across_members_and_administrator(self):
        data = dict(password=self.pw,**self.profile)
        self.a.post("/api/register",json={**data,"email":"  TESTER@Example.org "}).raise_for_status()
        self.assertEqual(self.b.post("/api/register",json=data).status_code,409)
        user, = self.admin.get("/api/accounts").json()
        self.assertEqual(user["name"],self.profile["email"])
        self.assertEqual(user["profile"],self.profile)
        self.admin.post("/api/accounts/"+user["id"]+"/approve").raise_for_status()
        with self.assertRaises(ValueError):
            self.app.sessions.provision_admin("TESTER@example.org",self.pw)
        self.app.sessions.provision_admin("owner@example.org",secrets.token_urlsafe(16))
        self.assertEqual(self.b.post("/api/register",json={**data,"email":"Owner@example.org"}).status_code,409)
        self.login(self.a,"TESTER").raise_for_status()
        self.assertEqual(self.a.get("/api/session").json()["owner"],user["id"])
        self.assertEqual(self.a.get("/api/accounts").status_code,403)

    def test_legacy_logins_keep_password_and_avoid_shared_email(self):
        sessions = self.app.sessions
        password = "legacy-without-digits"
        def insert_legacy(name):
            salt = secrets.token_bytes(16)
            with closing(sqlite3.connect(sessions.path)) as db, db:
                db.execute("INSERT INTO members VALUES (?,?,?,?,?,?,?)",
                           (secrets.token_hex(16),name,salt,password_hash(password,salt),1,
                            json.dumps({**self.profile,"email":"Tester@example.org"}),"active"))
        insert_legacy("oldname")
        first = sessions.authenticate("oldname",password)
        self.assertEqual(first[1],"oldname")
        self.assertEqual(sessions.authenticate("TESTER@example.org",password),first)
        self.assertFalse(sessions.register(self.pw,self.profile))
        insert_legacy("second")
        self.assertIsNone(sessions.authenticate("tester@example.org",password))
        self.assertEqual(sessions.authenticate("OLDNAME",password),first)
        self.assertNotEqual(sessions.authenticate("second",password)[0],first[0])

    def test_pending_rejected_and_revoked_on_all_devices(self):
        url = self.register(self.a,"alice")
        self.assertEqual(self.admin.get("/api/accounts/pending").json(),{"count":1})
        self.assertEqual(self.login(self.a,"alice").status_code,403)
        self.assertEqual(self.a.get("/api/meetings").status_code,401)
        self.assertEqual(self.a.post(url+"/approve").status_code,401)
        self.admin.post(url+"/approve").raise_for_status()
        self.assertEqual(self.admin.post(url+"/approve").status_code,409)
        self.assertEqual(self.a.post("/api/login",json=dict(username="alice@example.org",password="wrong")).status_code,401)
        self.login(self.a,"alice").raise_for_status()
        self.login(self.b,"ALICE").raise_for_status()
        self.assertNotIn(self.pw.encode(),self.app.sessions.path.read_bytes())
        self.assertEqual(self.a.get("/api/accounts").status_code,403)
        self.assertEqual(self.a.post(url+"/disable").status_code,403)
        self.assertEqual(self.a.get("/api/session").json()["username"],"alice@example.org")
        self.assertEqual(self.a.get("/api/meetings",headers={"X-ShengXu-Owner":"shengxu"}).status_code,401)
        self.admin.post(url+"/disable").raise_for_status()
        for client in (self.a,self.b):
            self.assertEqual(client.get("/api/meetings").status_code,401)
            self.assertEqual(self.login(client,"alice").status_code,403)
        self.admin.post(url+"/enable").raise_for_status()
        self.assertEqual(self.a.get("/api/meetings").status_code,401)
        self.login(self.a,"alice").raise_for_status()
        rejected=self.register(self.b,"rejected")
        self.admin.post(rejected+"/reject").raise_for_status()
        self.assertEqual(self.login(self.b,"rejected").status_code,403)

    def test_isolated_recordings_websockets_and_backups(self):
        original=self.admin.post("/api/meetings").json()["id"]
        self.approved(self.a,"alice")
        self.approved(self.b,"bob")
        self.assertEqual(self.a.get("/api/meetings").json(),[])
        self.a.put("/api/backup-choice",json={"enabled":True,"acknowledge_admin_access":True}).raise_for_status()
        key=self.a.post("/api/meetings",json={"topic":"私人會議"}).json()["id"]
        path="/api/meetings/"+key
        self.a.put(path+"/parts/0",content=b"private").raise_for_status()
        self.a.post(path+"/finish",json={"expected":1}).raise_for_status()
        self.assertEqual(self.a.get(path+"/audio").content,b"private")
        self.assertEqual(self.b.get("/api/meetings").json(),[])
        self.a.put(path+"/meeting-note",json={"text":"私人筆記","revision":0}).raise_for_status()
        for other in (self.b,self.admin):
            self.assertEqual(other.put(path+"/meeting-note",json={"text":"不同帳號","revision":1}).status_code,404)
        self.assertEqual(self.a.get(path+"/transcription").json()["marks"]["meeting_note"],"私人筆記")
        self.assertEqual(self.a.get("/api/meetings/"+original).status_code,404)
        self.assertEqual([m["id"] for m in self.admin.get("/api/meetings").json()],[original])
        for suffix in ("","/audio","/transcription","/turn-audio/1?start=0&end=8000"):
            for client in (self.b,self.admin):
                self.assertEqual(client.get(path+suffix).status_code,404)
        for method,suffix,body in [("PUT","/speaker-name",{"key":"v1","name":"匿名"}),
                                   ("POST","/minutes",{}),("POST","/simulate",{"mode":"replay"}),
                                   ("PUT","/speaker-plan?version=0",{"topic":"其他"})]:
            self.assertEqual(self.b.request(method,path+suffix,json=body).status_code,404)
        self.assertEqual(self.b.put(path+"/parts/0",content=b"edit").status_code,404)
        self.assertEqual(self.a.get("/api/drive/status").status_code,403)
        self.assertEqual(self.a.post("/api/drive/connect").status_code,403)
        self.assertEqual(self.b.post(path+"/drive-upload").status_code,404)
        with patch.object(self.app.voice_model,"configured",return_value=True), patch.object(self.app.transcription,"configured",return_value=True):
            for suffix in ("/live","/voice-match"):
                with self.assertRaises(WebSocketDisconnect):
                    with self.b.websocket_connect(path+suffix,headers={"Origin":"https://testserver"}) as ws:
                        ws.send_text("device")
                        ws.receive_json()
        uid=next(m["id"] for m in self.admin.get("/api/accounts").json() if m["name"]=="alice@example.org")
        self.queue.assert_called_once_with(key,uid)
        from types import SimpleNamespace
        with patch.object(self.app.drive,"status",return_value={"connected": True}), \
             patch.object(self.app.drive,"upload",return_value={"id":"hidden","webViewLink":"secret"}) as send, \
             patch.object(self.app,"backup_worker",SimpleNamespace(submit=lambda f:f())):
            self.do_backup(key,uid)
            self.do_backup(key,uid)
            send.assert_called_once_with(key,self.root/".members"/uid/key/"recording.original","",
                                         owner=uid,username=f"member-{uid[:12]}",source="live",label="",
                                         created_at=self.a.get(path).json()["created_at"])
            self.assertEqual(self.a.get(path).json()["drive"],{"status":"uploaded"})
            self.assertEqual(self.a.get("/api/storage").json()["backed_up"],7)
            self.assertEqual(self.a.post(path+"/drive-upload").status_code,200)
            self.assertEqual(self.queue.call_args.args,(key,uid))

    def test_owner_transition_preserves_legacy_recordings_and_blocks_old_sessions(self):
        email = "owner@example.org"
        initial = secrets.token_urlsafe(9) + "987654"
        replacement = "A12!3456"
        prior=self.admin.post("/api/meetings").json()["id"]
        path="/api/meetings/"+prior
        self.admin.put(path+"/parts/0",content=b"sample").raise_for_status()
        self.admin.post(path+"/finish",json={"expected":1}).raise_for_status()
        self.app.sessions.provision_admin(email,initial)
        with self.assertRaises(ValueError):
            self.app.sessions.provision_admin("other@example.org",initial)
        self.assertEqual(self.admin.get(path).status_code,401)
        self.assertEqual(self.admin.get(path,headers={"Authorization":"Bearer "+self.app.TOKEN}).status_code,401)
        legacy={"username":"shengxu","password":self.app.TOKEN}
        self.assertEqual(self.admin.post("/api/login",json=legacy).status_code,401)
        payload={"username":email.upper(),"password":initial}
        first=self.admin.post("/api/login?persistent=true", json=payload)
        self.assertEqual(first.json(),{"changeRequired": True})
        self.assertNotIn("set-cookie",first.headers)
        self.assertEqual(self.admin.get("/api/accounts").status_code,401)
        for invalid in ("short", "long-password-12345", initial):
            self.assertEqual(self.admin.post("/api/login",json={**payload,"newPassword":invalid}).status_code,401)
        r=self.admin.post("/api/login?persistent=true",json={**payload,"newPassword":replacement})
        self.assertEqual(r.json()["owner"],"shengxu")
        self.assertEqual(self.admin.get("/api/session").json()["username"],email)
        self.assertEqual(self.admin.get(path+"/audio").content,b"sample")
        self.admin.get("/api/accounts").raise_for_status()
        self.assertEqual(self.b.post("/api/login",json=payload).status_code,401)
        self.b.post("/api/login",json={**payload,"password":replacement}).raise_for_status()
        contents=self.app.sessions.path.read_bytes()
        self.assertNotIn(initial.encode(),contents)
        self.assertNotIn(replacement.encode(),contents)

    def test_admin_views_are_authenticated_and_private(self):
        self.approved(self.a, "registered")
        for path in ("/login","/register","/admin"):
            r=self.b.get(path)
            self.assertEqual(r.status_code,200)
            self.assertNotIn("registered@example.org",r.text)
        for path in ("/api/accounts","/api/storage/accounts","/api/accounts/pending"):
            self.assertEqual(self.a.get(path).status_code,403)
            self.assertEqual(self.b.get(path).status_code,401)
        owner=self.a.get("/api/session").json()["owner"]
        self.assertFalse(self.admin.get("/api/storage/accounts").json()[owner]["backup_enabled"])
        self.a.put("/api/backup-choice",json={"enabled":True,"acknowledge_admin_access":True}).raise_for_status()
        self.assertTrue(self.admin.get("/api/storage/accounts").json()[owner]["backup_enabled"])

    def test_names_are_explicit_not_inferred_from_private_topic(self):
        from urllib.parse import quote
        from server import recording_names as names
        from datetime import datetime, timezone
        at=datetime(2026,12,16,16,7,tzinfo=timezone.utc).timestamp()
        self.assertEqual(names.filename("abc123"+"1"*26,"audio/mp4;codecs=aac",created_at=at,label="例會/教學"),
                         "2026-12-17_00-07_例會 教學_即時錄音_ABC123.m4a")
        self.assertEqual(names.filename("abc123"+"1"*26,"audio/wav",created_at=at,source="upload"),
                         "2026-12-17_00-07_上傳錄音_ABC123.wav")
        private=self.admin.post("/api/meetings",json={"topic":"私人主題"}).json()
        self.assertNotIn("drive_label",private)
        headers={"X-ShengXu-Drive-Label":quote("例會 / 教學")}
        self.assertEqual(self.admin.post("/api/meetings",headers=headers).json()["drive_label"],"例會 教學")

    def test_upload_same_id_stays_separate(self):
        self.approved(self.a,"alice")
        self.approved(self.b,"bob")
        key=secrets.token_hex(16)
        for client,size in [(self.a,4000),(self.b,5000)]:
            client.put("/api/backup-choice",json={"enabled":True,"acknowledge_admin_access":True}).raise_for_status()
            buf=io.BytesIO()
            with wave.open(buf,"wb") as f:
                f.setparams((1,2,8000,0,"NONE","NONE"))
                f.writeframes(bytes(size))
            client.put("/api/uploads/"+key,params=dict(offset=0,size=len(buf.getvalue())),
                       content=buf.getvalue(),headers={"X-ShengXu-Filename":"example.wav"}).raise_for_status()
            self.assertEqual(client.get("/api/meetings/"+key+"/audio").content,buf.getvalue())
        self.assertNotEqual(self.a.get("/api/meetings/"+key+"/audio").content,self.b.get("/api/meetings/"+key+"/audio").content)
        ids={m["id"] for m in self.admin.get("/api/accounts").json()}
        self.assertEqual({call.args for call in self.queue.call_args_list},{(key,uid) for uid in ids})
        self.assertEqual(self.queue.call_count,2)

    def test_storage_limit_and_retries(self):
        uid=self.approved(self.a,"alice").split("/")[-1]
        path="/api/storage/accounts/"+uid
        self.assertEqual(self.a.get("/api/storage").json()["limit"],5*1024**3)
        self.assertEqual(self.a.put(path,json={"gb":20}).status_code,403)
        self.assertEqual(self.a.get("/api/storage/accounts").status_code,403)
        for invalid in (0,True,1.1,-3,"2"):
            self.assertEqual(self.admin.put(path,json={"gb":invalid}).status_code,422)
        self.admin.put(path,json={"gb":1}).raise_for_status()
        with patch.object(self.app.storage,"GB",7):
            mid=self.a.post("/api/meetings").json()["id"]
            base="/api/meetings/"+mid
            self.a.put(base+"/parts/0",content=b"1234567").raise_for_status()
            self.a.put(base+"/parts/0",content=b"1234567").raise_for_status()
            self.assertEqual(self.a.put(base+"/parts/1",content=b"8").status_code,507)
            self.assertEqual(self.a.post("/api/meetings").status_code,507)
            self.assertEqual(self.a.put("/api/uploads/"+secrets.token_hex(16)+"?size=1&offset=0",
                headers={"X-ShengXu-Filename":"a.wav"},content=b"1").status_code,507)
            self.admin.put(path,json={"gb":2}).raise_for_status()
            self.a.put(base+"/parts/1",content=b"8").raise_for_status()
            self.a.post(base+"/finish",json={"expected":2}).raise_for_status()
            usage=self.admin.get("/api/storage/accounts").json()
            self.assertEqual(usage[uid]["used"],8)
            self.assertEqual(usage["shengxu"]["used"],0)
            self.admin.put(path,json={"gb":1}).raise_for_status()
            self.assertEqual(self.a.get(base+"/audio").content,b"12345678")
            self.assertEqual(self.a.get("/api/storage").json()["remaining"],0)

    def test_upload_reservations_and_practice(self):
        with patch.object(self.app.storage,"GB",2),patch.object(self.app.uploads,"CHUNK",4), \
             patch.object(self.app.uploads,"verify"):
            def put(key,size,offset=0):
                return self.admin.put("/api/uploads/"+key,params=dict(offset=offset,size=size,practice=True),
                    headers={"X-ShengXu-Filename":"a.wav"},content=b"1234")
            first,second=secrets.token_hex(16),secrets.token_hex(16)
            put(first,8).raise_for_status()
            put(first,8).raise_for_status()
            self.assertEqual(self.admin.get("/api/storage").json()["reserved"],8)
            self.assertEqual(put(second,4).status_code,507)
            put(first,8,4).raise_for_status()
            self.assertEqual(self.admin.get("/api/storage").json()["reserved"],0)
            self.assertEqual(self.admin.get("/api/storage").json()["used"],8)
            self.queue.assert_not_called()

    def test_backup_requires_current_consent_and_new_recordings(self):
        uid=self.approved(self.a,"alice").split("/")[-1]
        endpoint="/api/backup-choice"
        consent={"enabled":True,"acknowledge_admin_access":True}
        self.assertFalse(self.a.get(endpoint).json()["enabled"])
        self.assertEqual(self.a.put(endpoint,json={"enabled":True}).status_code,400)
        self.assertEqual(self.admin.put(endpoint,json={"enabled":False}).status_code,403)
        def record():
            key=self.a.post("/api/meetings").json()["id"]
            prefix="/api/meetings/"+key
            self.a.put(prefix+"/parts/0",content=b"abc").raise_for_status()
            self.a.post(prefix+"/finish",json={"expected":1}).raise_for_status()
            return prefix
        prior=record()
        self.queue.assert_not_called()
        self.assertEqual(self.a.post(prior+"/drive-upload").status_code,403)
        self.a.put(endpoint,json=consent).raise_for_status()
        self.assertEqual(self.a.post(prior+"/drive-upload").status_code,403)
        after=record()
        self.queue.assert_called_once_with(after.split("/")[-1],uid)
        with patch.object(self.app.drive,"status",return_value={"connected":True}), \
             patch.object(self.app.drive,"upload") as send, patch.object(self.app,"backup_worker") as worker:
            self.do_backup(after.split("/")[-1],uid)
            self.a.put(endpoint,json={"enabled":False}).raise_for_status()
            worker.submit.call_args.args[0]()
            send.assert_not_called()
        self.assertEqual(self.a.post(after+"/drive-upload").status_code,403)
        record()
        self.assertEqual(self.queue.call_count,1)
        self.a.put(endpoint,json=consent).raise_for_status()
        self.assertEqual(self.a.post(after+"/drive-upload").status_code,403)
        self.assertFalse(any(m["backup_allowed"] for m in self.a.get("/api/meetings").json()))
