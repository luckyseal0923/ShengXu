import json
import os
import signal
from pathlib import Path
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch, MagicMock

from fastapi.testclient import TestClient

from server import local_models, minutes, transcription, worker_queue, gemini
from server.local_worker import configuration, Worker, Stopped


class RemoteWorker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token, self.worker_token = "platform-test-123456789", "scoped-worker-test-" + "a"*40
        self.use(patch.dict(os.environ, SHENGXU_TOKEN=self.token, SHENGXU_DATA=tmp.name,
                            SHENGXU_LOCAL_TRANSPORT="worker", SHENGXU_WORKER_TOKEN=self.worker_token,
                            DEEPGRAM_API_KEY="", GEMINI_API_KEY=""))
        from server import app
        self.app = app
        self.use(patch.multiple(app, DATA=self.root, TOKEN=self.token, sessions=app.Sessions(self.root,self.token)))
        self.cloud_asr = self.use(patch.object(transcription,"transcribe",side_effect=AssertionError("cloud ASR")))
        self.cloud_notes = self.use(patch.object(gemini,"summarize",side_effect=AssertionError("cloud notes")))
        self.client = TestClient(app.app,headers={"Authorization":"Bearer "+self.token})
        self.addCleanup(self.client.close)
        self.worker = TestClient(app.app,headers={"Authorization":"Bearer "+self.worker_token})
        self.addCleanup(self.worker.close)
        self.identity = uuid.uuid4().hex
        self.info = dict(worker=self.identity,asr_ready=True,summary_ready=True,
                         asr_model=local_models.asr_model(),summary_model=local_models.summary_model())
        key = uuid.uuid4().hex
        self.source = self.root/key
        self.source.mkdir()
        (self.source/"recording.original").write_bytes(b"private test audio")
        app.write(self.source,dict(id=key,source="upload",state="complete",mime="audio/wav",size=18,
                                  filename="private.wav",parts={},created_at=1))
        self.runs = []
        self.addCleanup(self.drain)
        self.rows = [{"at":.1,"end":2.0,"speaker":0,"text":"決議週五由教學組確認教室。"}]

    def use(self, ctx):
        result=ctx.start()
        self.addCleanup(ctx.stop)
        return result

    def drain(self):
        for directory in self.runs:
            meta=self.app.read(directory)
            meta["state"]="stopped"
            self.app.write(directory,meta)
            worker_queue.cancel(directory)
        for pool in (local_models._pool,minutes._pool,minutes._local_pool):
            pool.submit(lambda:None).result(8)

    def beat(self, job=None):
        body = self.info if not job else {**self.info,"job":job["id"],"lease":job["lease"]}
        response=self.worker.post("/api/local-worker/heartbeat",json=body)
        response.raise_for_status()
        return response.json()

    def start(self,summarize=False):
        self.beat()
        response=self.client.post("/api/meetings/"+self.source.name+"/simulate",
                                  json=dict(mode="local",provider="local",summarize=summarize))
        self.assertEqual(response.status_code,201,response.text)
        meeting=response.json()["meeting"]
        self.directory=self.root/meeting["id"]
        self.runs.append(self.directory)
        self.base="/api/meetings/"+meeting["id"]
        return meeting

    def claim(self):
        until=time.monotonic()+3
        while time.monotonic()<until:
            response=self.worker.post("/api/local-worker/claim",json={"worker":self.identity})
            response.raise_for_status()
            if response.json()["job"]:
                return response.json()["job"]
            time.sleep(.01)
        self.fail("Local job was not queued")

    def complete(self,job,result):
        return self.worker.post("/api/local-worker/jobs/"+job["id"]+"/complete",
                                json=dict(worker=self.identity,lease=job["lease"],result=result))

    def finish_asr(self):
        job=self.claim()
        self.complete(job,self.rows).raise_for_status()
        local_models._pool.submit(lambda:None).result(4)
        return job

    def test_presence_is_live_and_worker_credential_cannot_read_meeting_apis(self):
        self.assertFalse(self.client.get("/api/transcription").json()["local"]["configured"])
        self.beat()
        state=self.client.get("/api/transcription").json()["local"]
        self.assertTrue(state["configured"])
        self.assertTrue(state["summary"])
        self.assertEqual(state["transport"],"worker")
        self.assertEqual(self.client.post("/api/local-worker/heartbeat",json=self.info).status_code,401)
        with TestClient(self.app.app) as anon:
            self.assertEqual(anon.post("/api/local-worker/heartbeat",json=self.info).status_code,401)
        self.assertEqual(self.worker.get("/api/meetings").status_code,401)
        with patch.object(worker_queue.time,"time",return_value=time.time()+60):
            self.assertFalse(local_models.settings()["configured"])

    def test_selected_asr_is_saved_and_carried_to_the_worker_without_changing_default(self):
        selected = "MediaTek-Research/Breeze-ASR-26"
        self.info.update(asr_models=[{"id": self.info["asr_model"], "label": "Qwen3-ASR"},
            {"id": selected, "label": "Breeze-ASR-26", "description": "國台語混合"}],
            diarization_ready=True, streaming_ready=True, adaptive_stream=True)
        self.beat()
        state = self.client.get("/api/transcription").json()["local"]
        self.assertEqual(len(state["asr_models"]), 2)
        self.assertNotEqual(state["asr_model"], selected)
        response = self.client.post("/api/meetings/"+self.source.name+"/simulate",
            json={"mode":"local", "provider":"local", "asr_model":selected})
        self.assertEqual(response.status_code,201,response.text)
        meeting = response.json()["meeting"]
        directory = self.root / meeting["id"]
        self.runs.append(directory)
        self.assertEqual(meeting["asr_model"],selected)
        self.assertEqual(local_models.asr_model(directory),selected)
        job = self.claim()
        self.assertEqual(job["payload"]["asr_model"],selected)
        self.complete(job,self.rows).raise_for_status()
        local_models._pool.submit(lambda:None).result(4)
        self.info["asr_models"] = self.info["asr_models"][:1]
        self.beat()
        denied = self.client.post("/api/meetings/"+self.source.name+"/simulate",
            json={"mode":"local", "provider":"local", "asr_model":selected})
        self.assertEqual(denied.status_code,503)

    def test_local_recording_keeps_its_selected_model_and_rejects_unadvertised_models(self):
        selected = "adi-gov-tw/Taiwan-Tongues-ASR-CE-v1.0"
        self.info.update(asr_models=[{"id":selected,"label":"Taiwan Tongues ASR CE"}],
                         diarization_ready=True,streaming_ready=True,adaptive_stream=True)
        self.beat()
        response = self.client.post("/api/meetings",params={"provider":"local","transcribe":"true",
            "stream":"true","asr_model":selected})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["asr_model"],selected)
        refused = self.client.post("/api/meetings",params={"provider":"local","transcribe":"true",
            "asr_model":"unauthorized/model"})
        self.assertEqual(refused.status_code,503)
        empty = self.client.post("/api/meetings",params={"provider":"local","transcribe":"true","asr_model":""})
        self.assertEqual(empty.status_code,422)
        self.cloud_asr.assert_not_called()

    def test_selected_model_warmup_checks_grants_and_adaptive_worker(self):
        selected = 'test/other-asr'
        self.info.update(asr_models=[{'id': selected}], diarization_ready=True,
                         streaming_ready=True, adaptive_stream=False)
        self.beat()
        with patch.object(local_models, 'prewarm', return_value={'ready': True}) as warm:
            self.assertEqual(self.client.post('/api/local-models/warmup',
                params={'asr_model': selected}).status_code, 503)
            warm.assert_not_called()
            self.info['adaptive_stream'] = True
            self.beat()
            self.client.post('/api/local-models/warmup', params={'asr_model': selected}).raise_for_status()
            warm.assert_called_once_with(selected)
            self.assertEqual(self.client.post('/api/local-models/warmup',
                params={'asr_model': 'unauthorized/model'}).status_code, 503)
            warm.assert_called_once_with(selected)

    def test_remote_audio_turns_and_notes_return_to_the_original_account(self):
        self.start(summarize=True)
        job=self.claim()
        self.assertEqual(job["kind"],"transcribe")
        self.assertNotIn("directory",job)
        url="/api/local-worker/jobs/"+job["id"]+"/audio"
        headers={"X-ShengXu-Worker":self.identity,"X-ShengXu-Lease":job["lease"]}
        self.assertEqual(self.worker.get(url,headers=headers).content,b"private test audio")
        self.assertEqual(self.worker.get(url).status_code,409)
        self.assertEqual(self.worker.get("/api/local-worker/jobs/"+self.source.name+"/audio",headers=headers).status_code,404)
        bad=[{**self.rows[0],"at":3.0}]
        self.assertEqual(self.complete(job,bad).status_code,422)
        self.complete(job,self.rows).raise_for_status()
        local_models._pool.submit(lambda:None).result(4)
        seed=self.client.get(self.base+"/simulate/preparation").json()["seed"]
        self.assertEqual(seed["turns"],self.rows)
        self.assertFalse((self.source/"speech.json").exists())
        self.client.post(self.base+"/simulate/progress",json={"position":3,"action":"finish"}).raise_for_status()
        job=self.claim()
        self.assertEqual(job["kind"],"summarize")
        self.assertEqual(job["payload"]["turns"][0]["text"],self.rows[0]["text"])
        notes=dict(overview="確認教室",discussion=[],decisions=[dict(text="確認教室",refs=[1])],
                   actions=[],questions=[],followups=[])
        self.complete(job,notes).raise_for_status()
        minutes._local_pool.submit(lambda:None).result(4)
        result=self.client.get(self.base+"/transcription").json()
        self.assertTrue(result["final"])
        self.assertEqual(result["minutes"]["provider"],"local")
        self.assertEqual(result["minutes"]["status"],"complete")
        self.assertFalse((self.directory/"seed.json").exists())
        for folder in worker_queue.root().glob("*/"):
            self.assertFalse((folder/"input.json").exists())
            self.assertFalse((folder/"result.json").exists())
        self.cloud_asr.assert_not_called()
        self.cloud_notes.assert_not_called()

    def test_stop_revokes_audio_and_results_and_notifies_the_mac(self):
        self.start()
        job=self.claim()
        response=self.client.post(self.base+"/simulate/progress",json={"position":0,"action":"stop"})
        self.assertEqual(response.json()["state"],"stopped")
        self.assertFalse(self.beat(job)["active"])
        self.assertEqual(self.complete(job,self.rows).status_code,409)
        local_models._pool.submit(lambda:None).result(4)
        self.assertNotIn("seed",self.client.get(self.base+"/simulate/preparation").json())
        self.assertTrue((self.source/"recording.original").exists())
        self.cloud_asr.assert_not_called()

    def test_worker_failure_and_expired_lease_do_not_switch_to_cloud(self):
        for expired in (False,True):
            self.start()
            job=self.claim()
            if expired:
                path,meta=worker_queue._job(job["id"])
                meta["until"]=0
                worker_queue._write(path/"job.json",meta)
                self.assertFalse(self.beat(job)["active"])
            else:
                self.worker.post("/api/local-worker/jobs/"+job["id"]+"/fail",json={
                    "worker":self.identity,"lease":job["lease"]}).raise_for_status()
            local_models._pool.submit(lambda:None).result(4)
            self.assertEqual(self.client.get(self.base+"/simulate/preparation").json()["status"],"failed")
        self.cloud_asr.assert_not_called()
        self.cloud_notes.assert_not_called()

    def test_other_station_and_cloud_source_cannot_enter_worker_jobs(self):
        self.beat()
        self.assertEqual(self.worker.post("/api/local-worker/heartbeat",json={**self.info,"worker":uuid.uuid4().hex}).status_code,409)
        with self.assertRaises(gemini.Problem):
            worker_queue.dispatch(self.source,"transcribe",{})

    def test_waiting_for_mac_does_not_block_cloud_summary_queue(self):
        directory=self.root/uuid.uuid4().hex
        directory.mkdir()
        self.app.write(directory,dict(id=directory.name,model_provider="local",state="complete"))
        self.runs.append(directory)
        entered,release=threading.Event(),threading.Event()
        self.addCleanup(release.set)
        notes={"overview":"完成","discussion":[],"decisions":[],"actions":[],"questions":[]}
        def blocked(*args,**kwargs):
            entered.set()
            release.wait(4)
            return notes
        speech={"turns":self.rows,"final":True}
        self.cloud_notes.side_effect=None
        self.cloud_notes.return_value=notes
        with patch.object(local_models,"summarize",side_effect=blocked):
            minutes.enqueue(directory,speech)
            self.assertTrue(entered.wait(2))
            minutes.enqueue(self.source,speech)
            minutes._pool.submit(lambda:None).result(2)
            self.assertEqual(minutes.status(self.source,speech)["status"],"complete")
            self.assertEqual(minutes.status(directory,speech)["status"],"working")
            release.set()
            minutes._local_pool.submit(lambda:None).result(2)

    def test_live_audio_is_immutable_scoped_and_text_has_queue_priority(self):
        self.app.write(self.source, {**self.app.read(self.source), "model_provider": "local"})
        self.addCleanup(worker_queue.cancel, self.source)
        pcm = self.root / "window.wav"
        pcm.write_bytes(b"bounded audio window")
        results, errors = {}, []

        def submit(kind, priority):
            try:
                results[kind] = worker_queue.dispatch(self.source, kind, {"asr_model": local_models.asr_model()},
                    audio=pcm, priority=priority)
            except Exception as exc:
                errors.append(exc)

        jobs = [threading.Thread(target=submit, args=("transcribe", 20)),
                threading.Thread(target=submit, args=("recognize", 0))]
        for job in jobs:
            job.start()
        until = time.monotonic() + 3
        while len(list(worker_queue.root().glob("*/job.json"))) < 2 and time.monotonic() < until:
            time.sleep(.01)
        pcm.write_bytes(b"changed after submission")
        self.beat()
        text = self.claim()
        self.assertEqual(text["kind"], "recognize")
        headers = {"X-ShengXu-Worker": self.identity, "X-ShengXu-Lease": text["lease"]}
        response = self.worker.get("/api/local-worker/jobs/" + text["id"] + "/audio", headers=headers)
        self.assertEqual(response.content, b"bounded audio window")
        bad = self.complete(text, {"text": 42})
        self.assertEqual(bad.status_code, 422)
        self.complete(text, {"text": "先出文字"}).raise_for_status()
        full = self.claim()
        self.assertEqual(full["kind"], "transcribe")
        self.complete(full, self.rows).raise_for_status()
        for job in jobs:
            job.join(3)
            self.assertFalse(job.is_alive())
        self.assertFalse(errors, errors)
        self.assertEqual(results["recognize"], {"text": "先出文字"})
        self.assertFalse((worker_queue.root() / text["id"] / "audio.original").exists())

    def test_live_voice_results_are_bounded_validated_and_removed_after_delivery(self):
        self.app.write(self.source, {**self.app.read(self.source), "model_provider": "local"})
        result = {}
        def submit():
            result.update(worker_queue.dispatch(self.source, "live", {"prefix": 0.},
                audio=self.source / "recording.original", priority=0))
        thread = threading.Thread(target=submit)
        thread.start()
        self.beat()
        job = self.claim()
        body = {"turns": self.rows, "voices": [{"speaker": 0, "embedding": [1., 0.],
                "seconds": 2., "spans": [[.1, 2.]]}], "speaker_error": False}
        bad = {**body, "voices": [{**body["voices"][0], "spans": [[0., 9.]]}]}
        self.assertEqual(self.complete(job, bad).status_code, 422)
        bad = {**body, "voices": [{**body["voices"][0], "embedding": [float('inf'), 0.]}]}
        with self.assertRaises(Exception):
            worker_queue.validate_live(bad)
        self.complete(job, body).raise_for_status()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, body)
        path = worker_queue.root() / job["id"]
        self.assertFalse((path / "audio.original").exists())
        self.assertFalse((path / "result.json").exists())
        self.assertFalse(path.exists())
        archived = worker_queue.archive_root() / job['id']
        self.assertEqual({p.name for p in archived.iterdir()}, {'job.json'})
        self.assertEqual(self.complete(job, body).status_code, 409)
        self.assertIsNone(worker_queue.claim(self.identity))

    def test_model_only_warmup_has_no_meeting_or_audio(self):
        self.beat()
        result = []
        before = {p.name for p in self.root.iterdir()}
        thread = threading.Thread(target=lambda: result.append(worker_queue.dispatch(
            None, 'warmup', {'asr_model': local_models.asr_model()}, priority=-10)))
        thread.start()
        job = self.claim()
        self.assertEqual(job['kind'], 'warmup')
        self.assertNotIn('size', job['payload'])
        headers = {'X-ShengXu-Worker': self.identity, 'X-ShengXu-Lease': job['lease']}
        response = self.worker.get('/api/local-worker/jobs/' + job['id'] + '/audio', headers=headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.complete(job, {'ready': False}).status_code, 422)
        self.complete(job, {'ready': True}).raise_for_status()
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [{'ready': True}])
        self.assertEqual({p.name for p in self.root.iterdir()}, before)
        with self.assertRaises(gemini.Problem):
            worker_queue.dispatch(None, 'scan', {})
        with self.assertRaises(gemini.Problem):
            worker_queue.dispatch(None, 'warmup', {}, audio=self.source / 'recording.original')

    def test_long_poll_wakes_on_new_live_work(self):
        self.app.write(self.source, {**self.app.read(self.source), "model_provider": "local"})
        self.beat()
        delivered, job = threading.Event(), {}
        def wait():
            job.update(worker_queue.claim(self.identity, 5))
            delivered.set()
        waiter = threading.Thread(target=wait)
        waiter.start()
        result = []
        submit = threading.Thread(target=lambda: result.append(worker_queue.dispatch(self.source, "recognize", {})))
        submit.start()
        self.assertTrue(delivered.wait(2))
        self.complete(job, {"text": "即時工作"}).raise_for_status()
        waiter.join(1)
        submit.join(2)
        self.assertEqual(result, [{"text": "即時工作"}])

    def test_closed_live_stream_cancels_only_its_own_job(self):
        self.app.write(self.source, {**self.app.read(self.source), "model_provider": "local"})
        stop = threading.Event()
        done = threading.Event()
        errors = []
        def submit():
            try:
                worker_queue.dispatch(self.source, "recognize", {}, cancelled=stop.is_set)
            except gemini.Problem:
                errors.append("cancelled")
            finally:
                done.set()
        thread = threading.Thread(target=submit)
        thread.start()
        self.beat()
        job = self.claim()
        stop.set()
        self.assertTrue(done.wait(3))
        thread.join(1)
        self.assertEqual(errors, ["cancelled"])
        self.assertFalse(self.beat(job)["active"])
        self.assertEqual(self.complete(job, {"text": "late"}).status_code, 409)

    def test_worker_config_requires_private_file_and_https(self):
        path=self.root/"config.json"
        base=dict(worker=self.identity,token=self.worker_token,server_url="https://example.org",localgate_url="http://127.0.0.1:8787",localgate_key="lg_"+"x"*43)
        path.write_text(json.dumps(base))
        path.chmod(0o600)
        self.assertEqual(configuration(path)["server_url"],"https://example.org")
        for url in ("http://example.org","https://name:secret@example.org","https://example.org?token=secret"):
            path.write_text(json.dumps({**base,"server_url":url}))
            with self.assertRaises(ValueError):
                configuration(path)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            configuration(path)


class WorkerClient(unittest.TestCase):
    def test_fast_jobs_reuse_a_credential_scoped_client_process(self):
        worker = self.worker()
        proc = MagicMock(pid=32123)
        proc.poll.return_value = None
        (self.root / 'result.json').write_text(json.dumps({'text': '快速暫稿'}))
        with patch('server.local_worker.subprocess.Popen', return_value=proc) as start, \
                patch.object(worker, 'fast_reply', side_effect=[b'ready', b'done', b'done']):
            for _ in range(2):
                self.assertEqual(worker.execute({'kind': 'recognize', 'payload': {'asr_model': 'test'}}, self.root), {'text': '快速暫稿'})
            self.assertEqual(start.call_count, 1)
            env = start.call_args.kwargs['env']
            self.assertNotIn('SHENGXU_WORKER_TOKEN', env)
            self.assertNotIn('GEMINI_API_KEY', env)
            self.assertIn('SHENGXU_LOCALGATE_KEY', env)
            proc.poll.return_value = 0
            worker.stop_fast()

    def test_fast_client_cancellation_terminates_its_own_process(self):
        worker = self.worker()
        proc = MagicMock(pid=32123)
        proc.poll.return_value = None
        with patch('server.local_worker.subprocess.Popen', return_value=proc), \
                patch.object(worker, 'fast_reply', side_effect=Stopped), \
                patch('server.local_worker.os.killpg') as kill:
            with self.assertRaises(Stopped):
                worker.execute({'kind': 'voices', 'payload': {}}, self.root)
            kill.assert_called_once_with(32123, signal.SIGTERM)
            self.assertIsNone(worker.fast)

    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        env=patch.dict(os.environ,GEMINI_API_KEY="not-for-child",SHENGXU_WORKER_TOKEN="not-for-child")
        env.start()
        self.addCleanup(env.stop)
        self.config=dict(token="x"*48,worker=uuid.uuid4().hex,server_url="https://example.org",
                         work_dir=str(self.root/"jobs"),localgate_url="http://127.0.0.1:8787",localgate_key="lg_"+"x"*43)

    def worker(self):
        worker=Worker(self.config)
        self.addCleanup(worker.http.close)
        self.addCleanup(worker._file_lock.close)
        return worker

    def test_cancel_stops_only_owned_process_group_and_child_has_no_credential(self):
        worker=self.worker()
        proc=MagicMock(pid=32123)
        proc.poll.return_value=None
        with patch("server.local_worker.subprocess.Popen",return_value=proc) as start, \
                patch("server.local_worker.os.killpg") as kill, patch.object(worker,"beat",side_effect=Stopped):
            with self.assertRaises(Stopped):
                worker.execute({"kind":"transcribe","lease":"private-lease","payload":{"asr_model":"test"}},self.root)
            kill.assert_called_once_with(32123,signal.SIGTERM)
            env=start.call_args.kwargs["env"]
            self.assertNotIn("SHENGXU_WORKER_TOKEN",env)
            self.assertNotIn("GEMINI_API_KEY",env)
            self.assertIn("SHENGXU_LOCALGATE_KEY",env)
            self.assertTrue(start.call_args.kwargs["start_new_session"])
            self.assertNotIn("lease",json.loads((self.root/"job.json").read_text()))

    def test_missing_ssd_parent_does_not_create_an_internal_disk_replacement(self):
        self.config["work_dir"]=str(self.root/"unmounted"/"jobs")
        with self.assertRaises(ValueError):
            Worker(self.config)
        self.assertFalse((self.root/"unmounted").exists())

    def test_one_worker_owns_the_work_directory(self):
        self.worker()
        with self.assertRaises(ValueError):
            Worker(self.config)
