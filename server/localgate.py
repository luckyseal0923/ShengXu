"""Authenticated LocalGate client. No direct model or cloud fallback."""
import io
import os
import time
from urllib.parse import urlsplit
import wave

import requests

from server import gemini

PYANNOTE = "pyannote/speaker-diarization-community-1"
CAMPPLUS = "3dspeaker/campplus-zh-cn-16k"
_http = requests.Session()
_http.trust_env = False


class AudioBusy(gemini.Problem):
    """LocalGate rejected the audio before inference began."""

    def __init__(self, retry_after):
        super().__init__("地端語音服務暫時忙碌，請稍後再試。")
        self.retry_after = retry_after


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
            if response.status_code == 429 and path in ("/v1/audio/diarizations", "/v1/audio/transcriptions"):
                retry = response.headers.get("Retry-After", "")
                # LocalGate also uses 429 for daily quota exhaustion. Never
                # replay that case or expose an upstream error body.
                if retry:
                    if retry.isascii() and retry.isdigit() and len(retry) <= 2:
                        raise AudioBusy(max(1, int(retry)))
                else:
                    body = response.json()
                    if isinstance(body, dict) and str(body.get("detail", "")).startswith("此金鑰每分鐘最多"):
                        raise AudioBusy(None)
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
    # Only retry explicit rejections. A timeout may mean the job already ran.
    # Leave room in the live queue (10 one-second packets) while waiting.
    position = data.tell() if hasattr(data, "seekable") and data.seekable() else None
    remaining = 6
    for delay in (1, 2, 3, None):
        try:
            return call("POST", "/v1/audio/" + path, params=params, data=data,
                        headers={"Content-Type": "audio/wav"}, timeout=45 if streaming else 7210 if path == "diarizations" else 190)
        except AudioBusy as exc:
            wait = exc.retry_after or delay
            if delay is None or wait > remaining or (position is None and not isinstance(data, bytes)):
                raise
            if position is not None:
                data.seek(position)
            remaining -= wait
            time.sleep(wait)


def wav(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        audio.writeframes(pcm)
    return buffer.getvalue()
