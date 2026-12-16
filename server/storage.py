"""Logical recording quota. Run one server process per data volume."""
import json
import re
import threading
import time

from fastapi import HTTPException

GB = 1024 ** 3
_locks = [threading.RLock() for _ in range(128)]


def guard(owner):
    return _locks[hash(owner) % len(_locks)]


def snapshot(root, gb, exclude_upload=None):
    used = reserved = count = backed_up = 0
    for d in root.iterdir():
        meta = d / "meeting.json"
        if not re.fullmatch("[0-9a-f]{32}", d.name) or not meta.is_file():
            continue
        m = json.loads(meta.read_text(encoding="utf-8"))
        if m.get("source") == "simulation":
            continue  # hard link to an already counted original
        audio = d / "recording.original"
        if m.get("state") == "complete" and audio.exists():
            size = audio.stat().st_size
        else:
            size = sum(p["size"] for p in m.get("parts", {}).values())
        count += int(size > 0)
        used += size
        if m.get("drive", {}).get("status") == "uploaded":
            backed_up += size

    # Match the 24-hour lifetime of resumable uploads, including after restart.
    staging = root / ".uploads"
    if staging.is_dir():
        cutoff = time.time() - 86400
        for d in staging.iterdir():
            info, audio = d / "upload.json", d / "recording.original"
            if d.name == exclude_upload or not info.is_file():
                continue
            if (audio if audio.exists() else d).stat().st_mtime >= cutoff:
                reserved += json.loads(info.read_text(encoding="utf-8"))[1]
    limit = gb * GB
    return dict(used=used, reserved=reserved, limit=limit, gb=gb, count=count,
                backed_up=backed_up, remaining=max(0, limit-used-reserved))


def require(root, gb, amount, upload=None):
    if amount > snapshot(root, gb, upload)["remaining"]:
        raise HTTPException(507, "錄音容量不足。請聯絡管理者調高額度，或等待未完成上傳的預留空間釋出後重試。")
