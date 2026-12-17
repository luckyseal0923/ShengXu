"""Local-only simulation preparation and grounded Ollama notes. Never falls back to cloud."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

import requests

from server import gemini, worker_queue

OLLAMA = "http://127.0.0.1:11434"
_http = requests.Session()
_http.trust_env = False  # Loopback traffic must not inherit a system HTTP proxy.
FILES = ("config.yaml", "segmentation/pytorch_model.bin", "embedding/pytorch_model.bin",
         "plda/plda.npz", "plda/xvec_transform.npz")
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local-simulation")
_guard = threading.Lock()
_active = set()
_cancelled = set()
_processes = {}


class Problem(gemini.Problem):
    pass


def provider(d):
    path = d / "meeting.json"
    meta = json.loads(path.read_text("utf8")) if path.is_file() else {}
    return "local" if meta.get("model_provider") == "local" else "cloud"


def asr_model():
    return os.getenv("SHENGXU_LOCAL_ASR_MODEL", "frozenlab/qwen3-asr:1.7b")


def summary_model():
    return os.getenv("SHENGXU_LOCAL_SUMMARY_MODEL", "qwen3:14b")


def settings():
    if worker_queue.enabled():
        return worker_queue.readiness(asr_model(), summary_model())
    python = os.getenv("SHENGXU_LOCAL_PYTHON", "")
    model = os.getenv("SHENGXU_PYANNOTE_MODEL", "")
    files_ready = bool(python and model and Path(python).is_file() and os.access(python, os.X_OK)
                       and all((Path(model) / name).is_file() for name in FILES))
    try:
        response = _http.get(OLLAMA + "/api/tags", timeout=(1, 2), allow_redirects=False)
        response.raise_for_status()
        names = {m["name"] for m in response.json()["models"]}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        names = set()
    ready = files_ready and asr_model() in names
    return {"configured": ready, "summary": summary_model() in names,
            "asr_model": asr_model(), "summary_model": summary_model(),
            "message": "地端模型已就緒。" if ready else
                       "這台聲緒伺服器的地端模型尚未就緒，請聯絡管理者設定後重新讀取。"}


def _save(d, name, value):
    temp = d / (name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    temp.replace(d / name)


def preparation(d, *, include_seed=False):
    with _guard:
        path = d / "local-job.json"
        state = json.loads(path.read_text("utf8")) if path.is_file() else {"status": "idle"}
        if state["status"] == "working" and d not in _active:
            state = {"status": "failed", "message": "地端準備已中斷，請重新建立模擬。"}
        seed = d / "seed.json"
        if include_seed and state["status"] == "complete" and seed.is_file():
            state["seed"] = json.loads(seed.read_text("utf8"))
        return state


def start(d):
    with _guard:
        if d in _active:
            return
        _active.add(d)
        _save(d, "local-job.json", {"status": "working", "message": "正在以地端模型辨識完整音檔及區分講者…"})
        _pool.submit(_prepare, d)


def cancel(d):
    if worker_queue.enabled():
        worker_queue.cancel(d)
    with _guard:
        if d in _active:
            _cancelled.add(d)
            _save(d, "local-job.json", {"status":"cancelled", "message":"地端模擬已取消。"})
        proc = _processes.get(d)
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        (d / "seed.json").unlink(missing_ok=True)


def _run(d, args, env, timeout):
    with _guard:
        if d in _cancelled:
            raise Problem("地端模擬已取消。")
        proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        _processes[d] = proc
    try:
        output, _ = proc.communicate(timeout=timeout)
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, args)
        return output
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
        with _guard:
            _processes.pop(d, None)


def transcribe(d):
    if worker_queue.enabled():
        return worker_queue.dispatch(d, "transcribe", {"asr_model": asr_model()})
    # Decode in the platform's bounded decoder. Run Pyannote in its separate
    # environment, so installing local models never replaces the web runtime.
    with tempfile.TemporaryDirectory(dir=d, prefix=".local-audio-") as temp:
        audio = Path(temp) / "audio.flac"
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "LANG", "TEMP", "TMP") if k in os.environ}
        try:
            _run(d, [sys.executable, "-m", "server.audio_slice", str(d), "0", "0", str(audio)], env, 300)
            env.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", PYANNOTE_METRICS_ENABLED="0",
                       OMP_NUM_THREADS="4", MPLCONFIGDIR=str(Path(os.environ["SHENGXU_PYANNOTE_MODEL"]).parent / "mpl-cache"))
            result = _run(d, [os.environ["SHENGXU_LOCAL_PYTHON"], "-I", "-B",
                              str(Path(__file__).with_name("local_runner.py")), str(audio),
                              os.environ["SHENGXU_PYANNOTE_MODEL"], asr_model()], env, 7200)
            turns = json.loads(result)
            from opencc import OpenCC
            converter = OpenCC("s2tw")
            for turn in turns:
                turn["text"] = converter.convert(turn["text"])
            return turns
        except (OSError, KeyError, ValueError, subprocess.SubprocessError):
            raise Problem("地端辨識未完成，請確認 SSD、Pyannote 環境及 Ollama 服務後重新建立模擬；音檔已保留。") from None


def _prepare(d):
    try:
        turns = transcribe(d)
        with _guard:
            if d in _cancelled or json.loads((d / "meeting.json").read_text("utf8"))["state"] != "simulating":
                return
            _save(d, "seed.json", {"turns": turns, "names": {}})
            _save(d, "local-job.json", {"status": "complete", "message": "地端逐字稿已就緒。"})
    except Exception as exc:
        with _guard:
            cancelled = d in _cancelled
            _save(d, "local-job.json", {"status": "cancelled" if cancelled else "failed", "message":
                "地端模擬已取消。" if cancelled else str(exc) if isinstance(exc, gemini.Problem) else
                "地端準備失敗，請重新建立模擬。"})
    finally:
        with _guard:
            _active.discard(d)
            _cancelled.discard(d)


def summarize(turns, final, previous=None, *, directory=None):
    source = json.dumps(gemini.summary_source(turns, final, previous or {}), ensure_ascii=False)
    schema = gemini.Notes.model_json_schema()
    messages = [{"role": "system", "content": gemini.INSTRUCTIONS}, {"role": "user", "content": source}]
    # Conservative byte bound leaves room for schema, template and 8K output.
    # Reject rather than silently let Ollama truncate meeting evidence.
    if len(json.dumps([messages, schema], ensure_ascii=False).encode("utf8")) > 22000:
        raise Problem("這份逐字稿超過目前地端摘要的長度上限，請改用較短的測試音檔；完整逐字稿已保留。")
    if worker_queue.enabled():
        if directory is None:
            raise Problem("地端摘要缺少會議位置。")
        return worker_queue.dispatch(directory, "summarize", {"turns": turns, "final": final,
            "previous": previous or {}, "summary_model": summary_model()})
    try:
        response = _http.post(OLLAMA + "/api/chat", allow_redirects=False, timeout=(5, 600), json={
            "model": summary_model(), "messages": messages, "stream": False, "think": False,
            "format": schema, "keep_alive": 0,
            "options": {"num_ctx": 32768, "num_predict": 8192, "temperature": 0.2}})
        response.raise_for_status()
        result = response.json()
        if result.get("done_reason") == "length":
            raise Problem("地端摘要輸出未完成，請縮短測試音檔後重試。")
        return gemini.checked(result["message"]["content"], turns)
    except Problem:
        raise
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise Problem("地端摘要未完成，請確認 Ollama 及摘要模型後重試；逐字稿已保留。") from None
