"""One-time synthetic verification. No meeting input or public endpoint."""
import os
import threading
import time
import json

from server import gemini


def run():
    turns = [{"speaker": i % 2, "text": t} for i, t in enumerate([
        "今天有提議改在線上上課，還沒決定。",
        "決議教育訓練下週一上午九點開始。請在週五下午三點前確認教室和設備，負責人還沒定。",
        "更正，最後決議改在下週二上午十點開始教育訓練，線上上課還沒核准。",
        "決定由教學組負責確認教室和設備，期限維持週五下午三點。"])]
    for final in (False, True):
        t = time.monotonic()
        try:
            notes = gemini.summarize(turns if final else turns[:2], final)
            decisions = str(notes["decisions"])
            report = dict(status=200, refs=True, final=final,
                          date=("週二" if final else "週一") in decisions.replace("星期","週"),
                          pending_not_decided="線上" not in decisions,
                          owner=any(a["owner"] == ("教學組" if final else "待確認") for a in notes["actions"]),
                          deadline=any("週五" in a["due"] for a in notes["actions"]))
        except Exception as exc:
            report = dict(error=str(exc) if isinstance(exc, gemini.Problem) else type(exc).__name__)
        print("SX_GEMINI_TEST", round(time.monotonic()-t,2), json.dumps(report,ensure_ascii=False),flush=True)
        if "error" in report:
            break


def once(data):
    if (str(data) != "/data" or time.time() > 1797415500 or
            os.getenv("GOOGLE_DRIVE_REDIRECT_URI","").strip() != "https://shengxu.wfhai.org/api/drive/callback"):
        return
    try:
        (data / ".sx-gemini-check-20261216-b").touch(exist_ok=False)
    except OSError:
        return
    threading.Thread(target=run,daemon=True).start()
