"""Authenticated LocalGate client. No direct model or cloud fallback."""
import io
import os
from urllib.parse import urlsplit
import wave

import requests

from server import gemini

PYANNOTE = "pyannote/speaker-diarization-community-1"
CAMPPLUS = "3dspeaker/campplus-zh-cn-16k"
_http = requests.Session()
_http.trust_env = False


def configuration(base=None, key=None):
    base = (base if base is not None else os.getenv("SHENGXU_LOCALGATE_URL", "http://127.0.0.1:8787")).rstrip("/")
    url = urlsplit(base)
    if (not url.hostname or url.username or url.password or url.query or url.fragment
            or url.path not in ("", "/") or (url.scheme != "https" and not (
                url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")))):
        raise gemini.Problem("LocalGate 必須使用 HTTPS 或本機迴路網址。")
    key = key if key is not None else os.getenv("SHENGXU_LOCALGATE_KEY", "")
    if not key.startswith("lg_") or len(key) < 32:
        raise gemini.Problem("尚未設定聲緒專用的 LocalGate 金鑰。")
    return base, {"Authorization": "Bearer " + key}


def call(method, path, *, timeout=180, **kwargs):
    base, headers = configuration()
    headers.update(kwargs.pop("headers", {}))
    try:
        with _http.request(method, base + path, headers=headers, timeout=(5, timeout),
                           allow_redirects=False, **kwargs) as response:
            if not 200 <= response.status_code < 300:
                raise requests.HTTPError()
            return response.json()
    except (requests.RequestException, ValueError):
        raise gemini.Problem("LocalGate 呼叫失敗，請確認模型開放、金鑰權限、額度及 Mac 連線。") from None


def catalog():
    try:
        return {m["id"]: m for m in call("GET", "/v1/models", timeout=8)["data"]}
    except (gemini.Problem, KeyError, TypeError):
        return {}


def models():
    return set(catalog())


def audio(path, model, data, *, minimum=None, streaming=False):
    params = {"model": model}
    if minimum is not None:
        params["minimum"] = minimum
    if streaming:
        params["streaming"] = "true"
    return call("POST", "/v1/audio/" + path, params=params, data=data,
                headers={"Content-Type": "audio/wav"}, timeout=45 if streaming else 7210 if path == "diarizations" else 190)


def wav(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        audio.writeframes(pcm)
    return buffer.getvalue()
