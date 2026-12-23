import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

from server import audio_slice, gemini, localgate, local_runner, voice_model


class LocalGateClient(unittest.TestCase):
    def audio_response(self, status, detail="", retry=None):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status_code = status
        response.headers = {} if retry is None else {"Retry-After": retry}
        response.json.return_value = {"detail": detail} if status != 200 else {"text": "恢復辨識"}
        return response

    def test_minute_limit_replays_same_audio_after_brief_pause(self):
        limited = self.audio_response(429, "此金鑰每分鐘最多 120 次請求。")
        with patch.object(localgate, "configuration", return_value=("http://localhost", {})), \
                patch.object(localgate._http, "request", side_effect=[limited] * 3 + [self.audio_response(200)]) as post, \
                patch.object(localgate.time, "sleep") as pause:
            self.assertEqual(local_runner.recognize(bytes(32000), "test"), "恢復辨識")
        self.assertEqual([c.args[0] for c in pause.call_args_list], [1, 2, 3])
        self.assertEqual(len(post.call_args_list), 4)
        for c in post.call_args_list:
            self.assertEqual(c.args, ("POST", "http://localhost/v1/audio/transcriptions"))
            self.assertEqual(c.kwargs["data"], localgate.wav(bytes(32000)))

    def test_busy_diarization_rewinds_file_and_caps_total_wait(self):
        audio = io.BytesIO(b"offset" + b"test-wav")
        audio.seek(6)
        def busy(*args, **kwargs):
            self.assertEqual(kwargs["data"].read(), b"test-wav")
            return self.audio_response(429, retry="3")
        with patch.object(localgate, "configuration", return_value=("http://localhost", {})), \
                patch.object(localgate._http, "request", side_effect=busy) as post, \
                patch.object(localgate.time, "sleep") as pause:
            with self.assertRaises(localgate.AudioBusy):
                localgate.audio("diarizations", localgate.PYANNOTE, audio)
        self.assertEqual(post.call_count, 3)
        self.assertEqual([c.args[0] for c in pause.call_args_list], [3, 3])

    def test_no_retry_for_quota_unknown_failure_or_long_backoff(self):
        for response in (self.audio_response(429, "今日額度已用完，台北時間午夜重置。"),
                         self.audio_response(429, "unknown"), self.audio_response(429, retry="60"),
                         self.audio_response(403), self.audio_response(503), localgate.requests.Timeout()):
            with patch.object(localgate, "configuration", return_value=("http://localhost", {})), \
                    patch.object(localgate._http, "request", side_effect=[response]) as post, \
                    patch.object(localgate.time, "sleep") as pause:
                with self.assertRaises(gemini.Problem):
                    localgate.audio("transcriptions", "test", b"audio")
                post.assert_called_once()
                pause.assert_not_called()

    def test_scan_returns_new_voice_text_with_features_in_one_worker_round_trip(self):
        calls = []
        def audio(route, model, data, **params):
            calls.append(route)
            if route == 'diarizations':
                return {'streaming': True, 'exclusive_segments': [
                    {'start': 0., 'end': 1., 'speaker': 'A'}, {'start': 1.1, 'end': 2., 'speaker': 'B'}]}
            if route == 'speaker-embeddings':
                return {'embedding': [0., 1.]}
            with wave.open(io.BytesIO(data)) as wav:
                self.assertAlmostEqual(wav.getnframes()/16000, .9)
            return {'text': '乙先出字'}
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'audio.wav'
            p.write_bytes(localgate.wav(bytes(2*32000)))
            with patch.object(localgate, 'audio', side_effect=audio):
                result = local_runner.stream(p, 'test', 1., 'head', [], [[0., 1.]], 0.)
        self.assertEqual(result['turns'][0]['text'], '乙先出字')
        self.assertEqual(calls.count('transcriptions'), 1)
        self.assertEqual(calls.count('speaker-embeddings'), 1)

    def test_scan_reuses_known_overlap_without_repeating_asr_or_voice_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'audio.wav'
            p.write_bytes(localgate.wav(bytes(2*32000)))
            with patch.object(localgate, 'audio', return_value={'streaming': True, 'exclusive_segments': [
                    {'start': 0., 'end': 2., 'speaker': 'A'}]}) as call:
                result = local_runner.stream(p, 'test', 1., 'head', [[0., 1.]], [[0., 1.]], 0.)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result['turns'], [])
        self.assertIsNone(result['voices'][0]['embedding'])
    def test_live_window_emits_only_new_audio_and_excludes_overlap_from_voice_samples(self):
        def audio(route, model, data, **params):
            if route == "diarizations":
                return {"streaming": True, "exclusive_segments": [{"start": 0., "end": 4., "speaker": "A"},
                                                {"start": 4., "end": 8., "speaker": "B"}],
                        "segments": [{"start": 0., "end": 4., "speaker": "A"},
                                     {"start": 3.5, "end": 8., "speaker": "B"}]}
            with wave.open(io.BytesIO(data)) as wav:
                seconds = wav.getnframes() / 16000
            if route == "speaker-embeddings":
                self.assertIn(seconds, (3.5, 4.))
                return {"embedding": [1., 0.]}
            self.assertIn(seconds, (2., 4.))
            return {"text": "同步文字"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.wav"
            path.write_bytes(localgate.wav(bytes(8 * 32000)))
            with patch.object(localgate, "audio", side_effect=audio):
                result = local_runner.stream(path, "test-asr", 2.)
        self.assertEqual([(t["at"], t["end"], t["speaker"]) for t in result["turns"]], [(2., 4., 0), (4., 8., 1)])
        self.assertEqual([v["seconds"] for v in result["voices"]], [3.5, 4.])
        self.assertFalse(result["speaker_error"])

    def test_live_diarizer_failure_retains_text_without_guessing_a_speaker(self):
        def audio(route, model, data, **params):
            if route == "diarizations":
                raise gemini.Problem("unavailable")
            return {"text": "原文字保留"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.wav"
            path.write_bytes(localgate.wav(bytes(32000)))
            with patch.object(localgate, "audio", side_effect=audio):
                result = local_runner.stream(path, "test-asr")
        self.assertEqual(result["turns"][0]["speaker"], None)
        self.assertEqual(result["turns"][0]["text"], "原文字保留")
        self.assertTrue(result["speaker_error"])
        self.assertFalse(result["voices"])

    def test_old_gateway_is_not_mistaken_for_online_speaker_segmentation(self):
        def audio(route, model, data, **params):
            if route == "diarizations":
                return {"exclusive_segments": [{"start": 0., "end": 2., "speaker": "SAME_BATCH_ID"},
                                                {"start": 3., "end": 6., "speaker": "SAME_BATCH_ID"}]}
            if route == "speaker-embeddings":
                with wave.open(io.BytesIO(data)) as wav:
                    return {"embedding": [1., 0.] if wav.getnframes() == 32000 else [0., 1.]}
            return {"text": "分開核對"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.wav"
            path.write_bytes(localgate.wav(bytes(6 * 32000)))
            with patch.object(localgate, "audio", side_effect=audio):
                result = local_runner.stream(path, "test-asr")
        self.assertTrue(result["speaker_error"])
        self.assertTrue(all(t["speaker"] is None for t in result["turns"]))

    def test_authenticated_https_without_proxy_redirect_or_provider_error_leak(self):
        with patch.dict(os.environ, SHENGXU_LOCALGATE_URL="https://llm.example.org", SHENGXU_LOCALGATE_KEY="lg_"+"x"*43), \
                patch.object(localgate._http, "request") as call:
            response = call.return_value.__enter__.return_value
            response.status_code = 200
            response.json.return_value = {"data":[{"id":localgate.PYANNOTE}]}
            self.assertEqual(localgate.models(),{localgate.PYANNOTE})
            self.assertFalse(localgate._http.trust_env)
            self.assertEqual(call.call_args.args,("GET","https://llm.example.org/v1/models"))
            self.assertFalse(call.call_args.kwargs["allow_redirects"])
            self.assertTrue(call.call_args.kwargs["headers"]["Authorization"].startswith("Bearer lg_"))
            response.status_code = 302
            with self.assertRaisesRegex(gemini.Problem,"LocalGate 呼叫失敗"):
                localgate.audio("transcriptions","asr",b"audio")
            self.assertEqual(localgate.models(),set())
        for base in ("http://public.example.org","https://user:secret@example.org","https://example.org/api"):
            with self.assertRaises(gemini.Problem):
                localgate.configuration(base,"lg_"+"x"*43)

    def test_runner_uses_exclusive_diarization_and_bounded_asr_without_inference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"input.wav"
            path.write_bytes(localgate.wav(bytes(55*16000*2)))
            def audio(route, model, data):
                if route=="diarizations":
                    self.assertEqual(model,localgate.PYANNOTE)
                    self.assertTrue(data.read(4)==b"RIFF")
                    return {"exclusive_segments":[{"start":1,"end":48,"speaker":"A"},{"start":48,"end":55,"speaker":"B"}]}
                with wave.open(io.BytesIO(data)) as wav:
                    self.assertLessEqual(wav.getnframes(),30*16000)
                return {"text":"測試"}
            with patch.object(localgate,"audio",side_effect=audio) as call:
                turns=local_runner.run(str(path),"test-asr")
            self.assertEqual([(t["at"],t["end"],t["speaker"]) for t in turns],[(1,31,0),(31,48,0),(48,55,1)])
            self.assertEqual(call.call_count,4)

    def test_decoder_outputs_gateway_wav_and_voice_embedding_uses_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)
            directory.joinpath("recording.original").write_bytes(localgate.wav(bytes(32000)))
            path=directory/"audio.wav"
            self.assertEqual(audio_slice.extract(directory,0,0,path),16000)
            with wave.open(str(path)) as audio:
                self.assertEqual((audio.getnchannels(),audio.getsampwidth(),audio.getframerate()),(1,2,16000))
        import numpy as np
        pcm=(np.sin(np.arange(32000)*.04)*10000).astype('<i2').tobytes()
        with patch.object(localgate,"audio",return_value={"embedding":[3.,4.]}) as call:
            np.testing.assert_allclose(voice_model.vector(pcm,1),[.6,.8])
            self.assertEqual(call.call_args.args[:2],("speaker-embeddings",localgate.CAMPPLUS))
