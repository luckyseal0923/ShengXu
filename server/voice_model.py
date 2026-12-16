"""Pinned Chinese CAM++ weights. Download only at installation, never during meetings."""
import hashlib
import os
from pathlib import Path
import sys
import threading
import time

import requests

URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
       "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx")
SHA256 = "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"
PATH = Path(os.environ.get("SHENGXU_VOICE_MODEL", ".venv/campplus.onnx"))
_model = None
_guard = threading.Lock()


def install():
    for attempt in range(3):
        try:
            response = requests.get(URL, timeout=(12, 120))
            if response.status_code != 200 or hashlib.sha256(response.content).hexdigest() != SHA256:
                raise ValueError("model verification failed")
            PATH.parent.mkdir(parents=True, exist_ok=True)
            PATH.write_bytes(response.content)
            return
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise RuntimeError("Cannot retrieve verified CAM++ model") from None
            time.sleep(2)


def load():
    global _model
    import sherpa_onnx
    if _model is None:
        if hashlib.sha256(PATH.read_bytes()).hexdigest() != SHA256:
            raise ValueError("CAM++ model mismatch")
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(PATH), provider="cpu", num_threads=1, debug=False)
        _model = sherpa_onnx.SpeakerEmbeddingExtractor(config)
    return _model


def vector(pcm, minimum):
    """Reject short, quiet or badly clipped signals. The model sees at most 8 seconds."""
    import numpy as np
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    blocks = x[:len(x)//320*320].reshape(-1,320)
    if not len(blocks) or np.mean(np.abs(x) > .995) > .1:
        return None
    rms = np.sqrt(np.mean(blocks**2, axis=1))
    voiced = np.flatnonzero(rms > max(.003, np.percentile(rms,95)*.08))
    if len(voiced) < minimum*50:
        return None
    x = x[voiced[0]*320:(voiced[-1]+1)*320]
    with _guard:
        model = load()
        stream = model.create_stream()
        stream.accept_waveform(sample_rate=16000, waveform=x)
        stream.input_finished()
        if not model.is_ready(stream):
            return None
        v = np.asarray(model.compute(stream), dtype=np.float32)
    norm = np.linalg.norm(v)
    if not np.isfinite(norm) or norm < 1e-6:
        return None
    return v/norm


if __name__ == "__main__":
    if "--install" in sys.argv:
        install()
    import numpy
    print("CAM++ ready", load().dim)
