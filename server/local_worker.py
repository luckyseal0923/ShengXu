"""Mac pulls scoped jobs over HTTPS and calls its authenticated LocalGate."""
import argparse
import json
import os
from pathlib import Path
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

import requests

FAST_KINDS = ("live", "voices", "scan", "recognize", "warmup", "signature")


class Stopped(Exception):
    pass


def configuration(path):
    path = Path(path)
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise ValueError("工作站設定檔需限制為目前使用者可讀寫（chmod 600）。")
    config = json.loads(path.read_text("utf8"))
    url = urlsplit(config["server_url"])
    if not url.hostname or (url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1"))) \
            or url.username or url.password or url.query or url.fragment or url.path not in ("", "/"):
        raise ValueError("正式站必須使用 HTTPS 網址。")
    if len(config["token"]) < 32:
        raise ValueError("工作站專用憑證長度不足。")
    import re
    if not re.fullmatch(r"[0-9a-f]{32}", config["worker"]):
        raise ValueError("工作站識別碼無效。")
    config["server_url"] = config["server_url"].rstrip("/")
    from server import localgate
    localgate.configuration(config["localgate_url"], config["localgate_key"])
    return config


class Worker:
    def __init__(self, config):
        self.config = config
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.headers["Authorization"] = "Bearer " + config["token"]
        self.current = None
        self.fast = None
        self.last_beat = 0
        self.last_ok = time.monotonic()
        self.stopping = False
        self.work = Path(config["work_dir"])
        # Do not create an imitation mount on the internal disk if SSD is absent.
        if not self.work.parent.is_dir():
            self.http.close()
            raise ValueError("外接 SSD 尚未掛載或工作路徑無效。")
        self.work.mkdir(mode=0o700, exist_ok=True)
        import fcntl
        self._file_lock = (self.work / ".worker.lock").open("a+")
        try:
            fcntl.flock(self._file_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._file_lock.close()
            self.http.close()
            raise ValueError("這個地端工作站已在執行。") from None
        for old in self.work.glob("job-*"):
            if old.is_dir() and time.time() - old.stat().st_mtime > 86400:
                shutil.rmtree(old)
        os.environ.update(SHENGXU_LOCAL_TRANSPORT="direct", SHENGXU_LOCALGATE_URL=config["localgate_url"],
                          SHENGXU_LOCALGATE_KEY=config["localgate_key"],
                          SHENGXU_LOCAL_ASR_MODEL=config.get("asr_model", "frozenlab/qwen3-asr:1.7b"),
                          SHENGXU_LOCAL_SUMMARY_MODEL=config.get("summary_model", "qwen3:14b"))

    def request(self, method, suffix, **kwargs):
        response = self.http.request(method, self.config["server_url"] + "/api/local-worker" + suffix,
                                     timeout=(5, 30), allow_redirects=False, **kwargs)
        if response.status_code == 409:
            response.close()
            raise Stopped()
        if not 200 <= response.status_code < 300:
            response.close()
            raise requests.HTTPError("工作站連線失敗。")
        return response

    def beat(self, force=False):
        now = time.monotonic()
        if not force and now - self.last_beat < 10:
            if self.stopping:
                raise Stopped()
            return
        self.last_beat = now
        from server import local_models
        ready = local_models.settings()
        info = {"worker": self.config["worker"], "asr_ready": ready["configured"],
                "summary_ready": ready["summary"], "asr_model": ready["asr_model"],
                "summary_model": ready["summary_model"], "realtime": ready["realtime"],
                "asr_models": ready.get("asr_models", []), "diarization_ready": ready.get("diarization_ready", False),
                "streaming_ready": ready.get("streaming_ready", False),
                "stream_speakers": ready.get("stream_speakers", False)}
        info["sentence_stream"] = ready.get("sentence_stream", False)
        info["adaptive_stream"] = ready.get("streaming_ready", False)
        if self.current:
            info.update(job=self.current["id"], lease=self.current["lease"])
        try:
            with self.request("POST", "/heartbeat", json=info) as response:
                active = response.json()["active"]
            self.last_ok = time.monotonic()
            if not active or self.stopping:
                raise Stopped()
        except requests.RequestException:
            if now - self.last_ok > 45:
                raise Stopped() from None

    def download(self, job, directory):
        size = job["payload"]["size"]
        if not isinstance(size, int) or not 0 < size <= 1024 ** 3:
            raise ValueError("音檔大小無效。")
        total = 0
        with self.request("GET", "/jobs/" + job["id"] + "/audio", headers={
                "X-ShengXu-Worker": self.config["worker"], "X-ShengXu-Lease": job["lease"]}, stream=True) as response, \
                (directory / "recording.original").open("wb") as output:
            for block in response.iter_content(1024 * 1024):
                self.beat()
                total += len(block)
                if total > size:
                    raise ValueError("音檔超過預期大小。")
                output.write(block)
        if total != size:
            raise ValueError("音檔未完整傳送。")

    def execute(self, job, directory):
        (directory / "job.json").write_text(json.dumps({"kind":job["kind"],"payload":job["payload"]},
                                                     ensure_ascii=False), encoding="utf8")
        env = {key: value for key, value in os.environ.items() if key in (
            "PATH", "LANG", "SYSTEMROOT", "TEMP", "TMP", "SHENGXU_LOCALGATE_URL", "SHENGXU_LOCALGATE_KEY",
            "SHENGXU_LOCAL_ASR_MODEL", "SHENGXU_LOCAL_SUMMARY_MODEL")}
        if job["kind"] in FAST_KINDS:
            return self.execute_fast(directory, env)
        proc = subprocess.Popen([sys.executable, "-m", "server.local_worker", "--execute", str(directory)],
                                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            while proc.poll() is None:
                self.beat()
                try:
                    proc.wait(timeout=.15 if job["kind"] in ("live", "voices", "recognize", "warmup") else 1)
                except subprocess.TimeoutExpired:
                    pass
            if proc.returncode:
                raise ValueError("地端模型處理失敗。")
            return json.loads((directory / "result.json").read_text("utf8"))
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()

    def stop_fast(self):
        proc, self.fast = self.fast, None
        if proc is None:
            return
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        proc.stdin.close()
        proc.stdout.close()

    def fast_reply(self):
        import select
        deadline = time.monotonic() + 220
        while self.fast.poll() is None and time.monotonic() < deadline:
            self.beat()
            ready, _, _ = select.select([self.fast.stdout], [], [], .05)
            if ready:
                return self.fast.stdout.readline().strip()
        raise ValueError("地端即時用戶端未完成工作。")

    def execute_fast(self, directory, env):
        try:
            if self.fast is None or self.fast.poll() is not None:
                self.stop_fast()
                self.fast = subprocess.Popen([sys.executable, "-m", "server.local_worker", "--serve"],
                    env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
                if self.fast_reply() != b"ready":
                    raise ValueError("即時用戶端未啟動。")
            self.fast.stdin.write(json.dumps({"directory": str(directory)}).encode() + b"\n")
            self.fast.stdin.flush()
            if self.fast_reply() != b"done":
                raise ValueError("即時用戶端未完成工作。")
            return json.loads((directory / "result.json").read_text("utf8"))
        except BaseException:
            self.stop_fast()
            raise

    def perform(self, job):
        self.current = job
        try:
            with tempfile.TemporaryDirectory(dir=self.work, prefix="job-") as tmp:
                directory = Path(tmp)
                self.beat(force=job["kind"] not in FAST_KINDS)
                if job["kind"] in ("transcribe", "recognize", "live", "voices", "scan", "signature"):
                    self.download(job, directory)
                result = self.execute(job, directory)
                body = {"worker": self.config["worker"], "lease": job["lease"], "result": result}
                for attempt in range(5):
                    self.beat()
                    try:
                        with self.request("POST", "/jobs/" + job["id"] + "/complete", json=body):
                            print("地端工作已完成：" + job["kind"], flush=True)
                        return
                    except requests.RequestException:
                        if attempt == 4:
                            raise
                        time.sleep(2)
        except Stopped:
            print("地端工作已停止。", flush=True)
        except (requests.RequestException, ValueError, OSError):
            print("地端工作失敗；原始資料仍保留在正式站。", flush=True)
            try:
                with self.request("POST", "/jobs/" + job["id"] + "/fail", json={
                        "worker": self.config["worker"], "lease": job["lease"]}):
                    pass
            except (requests.RequestException, Stopped):
                pass
        finally:
            self.current = None

    def run(self):
        print("聲緒地端工作站啟動，正在連接正式站。", flush=True)
        while not self.stopping:
            try:
                self.beat()
                with self.request("POST", "/claim", params={"wait": 5}, json={"worker": self.config["worker"]}) as response:
                    job = response.json()["job"]
                if job:
                    self.perform(job)
                else:
                    time.sleep(.25)
            except (requests.RequestException, Stopped, ValueError, OSError):
                print("正式站暫時無法連線，稍後自動重試。", flush=True)
                time.sleep(10)


def execute(directory):
    """The child gets model paths and job input, never the worker credential."""
    from server import local_models
    job = json.loads((directory / "job.json").read_text("utf8"))
    payload = job["payload"]
    if job["kind"] == "transcribe":
        os.environ["SHENGXU_LOCAL_ASR_MODEL"] = payload["asr_model"]
        result = local_models.transcribe(directory)
    elif job["kind"] == "recognize":
        import wave
        from server.local_runner import recognize
        with wave.open(str(directory / "recording.original"), "rb") as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000) or not 0 < audio.getnframes() <= 30 * 16000:
                raise ValueError("Invalid live audio")
            result = {"text": recognize(audio.readframes(audio.getnframes()), payload["asr_model"])}
    elif job["kind"] in ("live", "voices", "scan"):
        from server.local_runner import stream
        result = stream(directory / "recording.original", payload["asr_model"], payload["prefix"],
            'head' if job['kind'] == 'scan' else job["kind"] == "live", payload.get("known"),
            payload.get('anchors'), payload.get('shown'))
    elif job["kind"] == "warmup":
        os.environ["SHENGXU_LOCAL_ASR_MODEL"] = payload["asr_model"]
        result = local_models.warmup(directory)
    elif job["kind"] == "signature":
        import wave
        from server import localgate
        with wave.open(str(directory / "recording.original"), 'rb') as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000) or not 0 < audio.getnframes() <= 8 * 16000:
                raise ValueError('Invalid voice audio')
            result = {'embedding': localgate.audio('speaker-embeddings', localgate.CAMPPLUS,
                       localgate.wav(audio.readframes(audio.getnframes())), minimum=.7).get('embedding')}
    elif job["kind"] == "summarize":
        os.environ["SHENGXU_LOCAL_SUMMARY_MODEL"] = payload["summary_model"]
        result = local_models.summarize(payload["turns"], payload["final"], payload.get("previous"))
    else:
        raise ValueError("Unknown local job")
    (directory / "result.json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config")
    parser.add_argument("--execute")
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    if args.serve:
        print("ready", flush=True)
        for line in sys.stdin:
            try:
                execute(Path(json.loads(line)["directory"]))
                print("done", flush=True)
            except Exception:
                print("failed", flush=True)
        return
    if args.execute:
        try:
            execute(Path(args.execute))
        except Exception:
            raise SystemExit(1) from None
    elif args.config:
        worker = Worker(configuration(args.config))
        def stop(*_):
            worker.stopping = True
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        bridge = None
        try:
            if worker.config.get("audio_stream_slots", 0):
                from server import stream_link
                bridge = stream_link.start(worker)
            worker.run()
        finally:
            worker.stopping = True
            if bridge:
                bridge.join(timeout=5)
            worker.stop_fast()
            worker.http.close()
            worker._file_lock.close()
    else:
        parser.error("請提供 --config。")


if __name__ == "__main__":
    main()
