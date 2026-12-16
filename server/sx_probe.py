"""Synthetic Gemini probe. No supplied documents or secrets in logs."""
import os
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
from server import transcription as st
import requests


def probe():
    key = os.getenv("GEMINI_API_KEY","").strip()
    if not key:
        return {"configured":False}
    model = "gemini-3.5-flash-lite"
    url = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent"
    prompt = ("請用繁體中文摘要此虛構會議，僅一行，寫出決議、待辦、期限。"
              "時間採24小時制 HH:MM。未指定負責人寫待確認。"
              "發言者甲：教育訓練決定下週一上午九點開始。"
              "發言者乙：請在週五下午三點前確認教室和設備。")
    try:
        r = requests.post(url, headers={"x-goog-api-key":key},
                          json={"contents":[{"parts":[{"text":prompt}]}],
                                "generationConfig":{"maxOutputTokens":1024}},
                          allow_redirects=False, timeout=(8,45))
        report = {"http":r.status_code,"model":model}
        data = r.json()
        if r.status_code != 200:
            reasons = [d.get("reason","") for d in data.get("error",{}).get("details",[])]
            report["reason"] = [x for x in reasons if x in {
                "API_KEY_INVALID", "API_KEY_SERVICE_BLOCKED", "API_KEY_HTTP_REFERRER_BLOCKED",
                "API_KEY_IP_ADDRESS_BLOCKED", "SERVICE_DISABLED","BILLING_DISABLED",
                "API_KEY_EXPIRED","CONSUMER_INVALID"}]
            report["zero_quota"] = "limit: 0" in data.get("error",{}).get("message","")
            return report
        answer = "".join(part.get("text","") for part in data["candidates"][0]["content"]["parts"] if not part.get("thought"))
        report["has_answer"] = bool(answer.strip())
        report["finish"] = data["candidates"][0].get("finishReason")
        report["tokens"] = data.get("usageMetadata",{}).get("totalTokenCount")
        answer = answer.replace("星期", "週").replace("周", "週")
        report["checks"] = {k:k in answer for k in ["週一","09:00","週五","15:00","教室","設備","待確認"]}
        return report
    except Exception as exc:
        return {"error":type(exc).__name__}



def audio_probe():
    if not st.configured():
        return {"configured": False}
    try:
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            shutil.copyfile(Path(__file__).with_suffix(".ogg"), d / "recording.original")
            samples, turns = st.transcribe(d, 0, 0)
            text = "".join(t["text"] for t in turns)
            return {"http":200, "samples":samples, "characters":len(text),
                    "speakers":[t["speaker"] for t in turns], "at":[t["at"] for t in turns],
                    "checks":{word:word in text for word in (
                        "教育", "訓練", "教材", "星期五", "教室", "設備", "下週", "九點", "通知")}}
    except st.Problem as exc:
        return {"error":str(exc)}
    except Exception as exc:
        return {"error":type(exc).__name__}


def run():
    for label, check in (("Deepgram",audio_probe),("Gemini",probe)):
        start = time.monotonic()
        try:
            result = check()
        except Exception as exc:
            result = {"error":type(exc).__name__}
        print("SX_CHECK",label,round(time.monotonic()-start,2),json.dumps(result,ensure_ascii=False),flush=True)


def once(data):
    # No HTTP endpoint. This release is for a single, time-limited production check.
    if (str(data) != "/data" or time.time() > 1797411062 or
            os.environ.get("GOOGLE_DRIVE_REDIRECT_URI","").strip() != "https://shengxu.wfhai.org/api/drive/callback"):
        print("SX_CHECK skipped",flush=True)
        return
    try:
        (data / ".sx-probe-20261216-1").touch(exist_ok=False)
    except OSError:
        print("SX_CHECK already run or unavailable",flush=True)
        return
    threading.Thread(target=run,daemon=True).start()
