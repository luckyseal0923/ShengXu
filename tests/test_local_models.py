import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import wave
from unittest.mock import patch

import requests

from server import gemini, local_models, localgate
from server.local_runner import clip_ranges, recognize


class LocalModels(unittest.TestCase):
    def test_prewarm_shares_concurrent_work_caches_success_and_retries_failure(self):
        from concurrent.futures import ThreadPoolExecutor
        entered, release = threading.Event(), threading.Event()
        def warm(directory, *, model):
            self.assertIsNone(directory)
            self.assertEqual(model, local_models.asr_model())
            entered.set()
            self.assertTrue(release.wait(3))
            return {"ready": True}
        with patch.object(local_models, '_prewarming', {}), \
                patch.object(local_models, '_warm_ready_at', {}), \
                patch.object(local_models, 'warmup', side_effect=warm) as call, \
                ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(local_models.prewarm)
            self.assertTrue(entered.wait(2))
            second = pool.submit(local_models.prewarm)
            release.set()
            self.assertEqual(first.result(3), {"ready": True})
            self.assertEqual(second.result(3), {"ready": True})
            self.assertEqual(local_models.prewarm(), {"ready": True})
            call.assert_called_once_with(None, model=local_models.asr_model())
            local_models._warm_ready_at.clear()
            call.side_effect = gemini.Problem('model not ready')
            with self.assertRaises(gemini.Problem):
                local_models.prewarm()
            call.side_effect = None
            call.return_value = {"ready": True}
            self.assertEqual(local_models.prewarm(), {"ready": True})
            self.assertEqual(call.call_count, 3)

    def test_different_asr_models_do_not_share_warmup_cache(self):
        with patch.object(local_models, '_prewarming', {}), \
                patch.object(local_models, '_warm_ready_at', {}), \
                patch.object(local_models, 'warmup', return_value={'ready': True}) as warm:
            local_models.prewarm('model/one')
            local_models.prewarm('model/two')
            local_models.prewarm('model/one')
            self.assertEqual([c.kwargs['model'] for c in warm.call_args_list], ['model/one', 'model/two'])
    def test_saved_asr_applies_to_direct_chunks_warmup_and_full_transcription(self):
        selected = "MediaTek-Research/Breeze-ASR-25"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, SHENGXU_LOCAL_TRANSPORT="direct"):
            directory = Path(tmp)
            (directory/"meeting.json").write_text(json.dumps({"asr_model":selected}))
            self.assertEqual(local_models.asr_model(directory),selected)
            with patch("server.local_runner.recognize",return_value="測試") as recognize:
                self.assertEqual(local_models.live_chunk(directory,bytes(32000)),"測試")
                self.assertEqual(recognize.call_args.args[1],selected)
            with patch.object(localgate,"call",return_value={"ready":True}) as call:
                self.assertTrue(local_models.warmup(directory)["ready"])
                self.assertIn(selected,{c.kwargs["params"]["model"] for c in call.call_args_list})
            with patch.object(local_models,"_run",return_value=b'[]') as run:
                self.assertEqual(local_models._infer(directory,directory/"audio.wav"),[])
                self.assertEqual(run.call_args.args[1][-1],selected)

    def test_readiness_requires_asr_and_diarization_grants(self):
        with patch.object(localgate, "catalog") as models:
            models.return_value = {local_models.asr_model(): {}, local_models.summary_model(): {}}
            self.assertFalse(local_models.settings()["configured"])
            models.return_value[localgate.PYANNOTE] = {"capabilities": ["diarization"]}
            self.assertTrue(local_models.settings()["configured"])
            self.assertTrue(local_models.settings()["summary"])
            self.assertFalse(local_models.settings()["realtime"])
            models.return_value[localgate.CAMPPLUS] = {}
            self.assertFalse(local_models.settings()["stream_speakers"])
            models.return_value[localgate.PYANNOTE]["capabilities"].append("resident_audio")
            self.assertTrue(local_models.settings()["stream_speakers"])
            models.return_value = {}
            self.assertFalse(local_models.settings()["summary"])

    def test_summary_uses_localgate_and_checks_evidence_with_no_fallback(self):
        turns = [{"speaker":0,"at":0,"end":4,"text":"決議由教學組週五確認教室"}]
        notes = {"overview":"確認教室", "discussion":[], "decisions":[],
                 "actions":[{"text":"確認教室","owner":"教學組","due":"週五","refs":[1]}],
                 "questions":[], "followups":[]}
        with patch.object(localgate,"call") as post, patch.object(gemini,"summarize") as cloud:
            post.return_value = {"choices":[{"message":{"content":json.dumps(notes)}}]}
            self.assertEqual(local_models.summarize(turns, True)["actions"][0]["owner"], "教學組")
            self.assertEqual(post.call_args.args, ("POST", "/v1/chat/completions"))
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["max_tokens"],8192)
            self.assertEqual(payload["model"], "qwen3:14b")
            self.assertIn("refs", str(payload["response_format"]))
            post.return_value["choices"][0]["finish_reason"] = "length"
            with self.assertRaises(local_models.Problem):
                local_models.summarize(turns, True)
            post.side_effect = gemini.Problem("private diagnostic")
            with self.assertRaisesRegex(local_models.Problem,"地端摘要未完成"):
                local_models.summarize(turns, True)
            cloud.assert_not_called()

    def test_oversized_notes_fail_before_request_instead_of_truncating(self):
        with patch.object(localgate,"call") as post:
            with self.assertRaisesRegex(local_models.Problem,"長度上限"):
                local_models.summarize([{"at":0,"speaker":0,"text":"測試"*22000}],True)
            post.assert_not_called()

    def test_audio_worker_has_no_cloud_credentials_and_converts_to_traditional(self):
        rows = [{"at":0,"end":2,"speaker":0,"text":"这里讨论软件测试"}]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,
                SHENGXU_LOCALGATE_URL="http://127.0.0.1:8787", SHENGXU_LOCALGATE_KEY="lg_"+"x"*43,
                DEEPGRAM_API_KEY="must-not-reach-worker", GEMINI_API_KEY="must-not-reach-worker"), \
                patch.object(local_models,"_run",side_effect=[b"32000",json.dumps(rows).encode()]) as run:
            result = local_models.transcribe(Path(tmp))
            self.assertIn("這裡", result[0]["text"])
            for call in run.call_args_list:
                env = call.args[2]
                self.assertNotIn("GEMINI_API_KEY", env)
                self.assertNotIn("DEEPGRAM_API_KEY", env)
            self.assertNotIn("SHENGXU_LOCALGATE_KEY",run.call_args_list[0].args[2])
            self.assertIn("SHENGXU_LOCALGATE_KEY",run.call_args_list[1].args[2])

    def test_diarization_clips_are_bounded_and_preserve_speaker_changes(self):
        ranges = list(clip_ranges([(1,12,"A"),(12.2,48,"A"),(48,49,"B"),(49,56,"A")],55))
        self.assertEqual(ranges, [(1,31,"A"),(31,48,"A"),(48,49,"B"),(49,55,"A")])
        self.assertTrue(all(0 < end-start <= 30 for start,end,_ in ranges))

    def test_asr_localgate_contract_sends_mono_wav(self):
        with patch.object(localgate, "audio", return_value={"text":"測試"}) as call:
            self.assertEqual(recognize(b"\0\0"*16000,"test-asr"),"測試")
            self.assertEqual(call.call_args.args[:2], ("transcriptions", "test-asr"))
            with wave.open(io.BytesIO(call.call_args.args[2])) as audio:
                self.assertEqual((audio.getnchannels(),audio.getframerate(),audio.getsampwidth()),(1,16000,2))
