import base64
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

import requests

from server import gemini, local_models
from server.local_runner import clip_ranges, recognize


class LocalModels(unittest.TestCase):
    def test_readiness_needs_both_ssd_files_and_installed_asr(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,
                SHENGXU_LOCAL_PYTHON=sys.executable, SHENGXU_PYANNOTE_MODEL=tmp), \
                patch.object(local_models._http, "get") as get:
            self.assertFalse(local_models._http.trust_env)
            get.return_value.json.return_value = {"models": [{"name": local_models.asr_model()},
                                                          {"name": local_models.summary_model()}]}
            self.assertFalse(local_models.settings()["configured"])
            for name in local_models.FILES:
                path = Path(tmp)/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.touch()
            self.assertTrue(local_models.settings()["configured"])
            self.assertTrue(local_models.settings()["summary"])
            self.assertEqual(get.call_args.args[0], "http://127.0.0.1:11434/api/tags")
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            get.return_value.json.return_value = {"models": [{"name": local_models.summary_model()}]}
            self.assertFalse(local_models.settings()["configured"])
            get.side_effect = requests.ConnectionError("offline")
            self.assertFalse(local_models.settings()["summary"])

    def test_summary_uses_loopback_and_checks_evidence_with_no_fallback(self):
        turns = [{"speaker":0,"at":0,"end":4,"text":"決議由教學組週五確認教室"}]
        notes = {"overview":"確認教室", "discussion":[], "decisions":[],
                 "actions":[{"text":"確認教室","owner":"教學組","due":"週五","refs":[1]}],
                 "questions":[], "followups":[]}
        with patch.object(local_models._http,"post") as post, patch.object(gemini,"summarize") as cloud:
            post.return_value.json.return_value = {"message":{"content":json.dumps(notes)}}
            self.assertEqual(local_models.summarize(turns, True)["actions"][0]["owner"], "教學組")
            self.assertEqual(post.call_args.args[0], "http://127.0.0.1:11434/api/chat")
            payload = post.call_args.kwargs["json"]
            self.assertFalse(payload["think"])
            self.assertEqual(payload["model"], "qwen3:14b")
            self.assertIn("refs", str(payload["format"]))
            post.return_value.json.return_value["done_reason"] = "length"
            with self.assertRaises(local_models.Problem):
                local_models.summarize(turns, True)
            post.side_effect = requests.ConnectionError("private diagnostic")
            with self.assertRaisesRegex(local_models.Problem,"地端摘要未完成"):
                local_models.summarize(turns, True)
            cloud.assert_not_called()

    def test_oversized_notes_fail_before_request_instead_of_truncating(self):
        with patch.object(local_models._http,"post") as post:
            with self.assertRaisesRegex(local_models.Problem,"長度上限"):
                local_models.summarize([{"at":0,"speaker":0,"text":"測試"*22000}],True)
            post.assert_not_called()

    def test_audio_worker_has_no_cloud_credentials_and_converts_to_traditional(self):
        rows = [{"at":0,"end":2,"speaker":0,"text":"这里讨论软件测试"}]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,
                SHENGXU_LOCAL_PYTHON="/model/python", SHENGXU_PYANNOTE_MODEL="/model/community-1",
                DEEPGRAM_API_KEY="must-not-reach-worker", GEMINI_API_KEY="must-not-reach-worker"), \
                patch.object(local_models,"_run",side_effect=[b"32000",json.dumps(rows).encode()]) as run:
            result = local_models.transcribe(Path(tmp))
            self.assertIn("這裡", result[0]["text"])
            for call in run.call_args_list:
                env = call.args[2]
                self.assertNotIn("GEMINI_API_KEY", env)
                self.assertNotIn("DEEPGRAM_API_KEY", env)
            self.assertEqual(run.call_args.args[2]["HF_HUB_OFFLINE"],"1")

    def test_diarization_clips_are_bounded_and_preserve_speaker_changes(self):
        ranges = list(clip_ranges([(1,12,"A"),(12.2,48,"A"),(48,49,"B"),(49,56,"A")],55))
        self.assertEqual(ranges, [(1,31,"A"),(31,48,"A"),(48,49,"B"),(49,55,"A")])
        self.assertTrue(all(0 < end-start <= 30 for start,end,_ in ranges))

    def test_asr_ollama_contract_sends_mono_wav_without_system_proxy(self):
        with patch("server.local_runner.build_opener") as opener:
            response = io.BytesIO(json.dumps({"message":{"content":"language Chinese<asr_text>測試"}}).encode())
            opener.return_value.open.return_value.__enter__.return_value = response
            self.assertEqual(recognize(b"\0\0"*16000,"test-asr"),"測試")
            self.assertEqual(opener.call_args.args[0].proxies,{})
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url,"http://127.0.0.1:11434/api/chat")
            payload = json.loads(request.data)
            with wave.open(io.BytesIO(base64.b64decode(payload["messages"][0]["images"][0]))) as audio:
                self.assertEqual((audio.getnchannels(),audio.getframerate(),audio.getsampwidth()),(1,16000,2))
            self.assertEqual(payload["model"],"test-asr")
