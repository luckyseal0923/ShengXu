import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from server import audio_slice, gemini, localgate, local_runner, voice_model


class LocalGateClient(unittest.TestCase):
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
