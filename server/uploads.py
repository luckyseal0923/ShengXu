"""Authenticated, ordered file imports. Only complete recordings become meetings."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from urllib.parse import unquote

from fastapi import HTTPException


CHUNK = 4 * 1024 * 1024
MAX_SIZE = 1024 ** 3
MIME = {
    ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav",
    ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".opus": "audio/ogg; codecs=opus", ".webm": "audio/webm",
}
_lock = threading.Lock()


def filename(header):
    try:
        name = unicodedata.normalize("NFC", unquote(header, errors="strict")).strip()
    except UnicodeError:
        raise HTTPException(400, "檔名編碼錯誤")
    if (not name or len(name.encode()) > 255 or re.search(r'[/\\:*?"<>|]', name)
            or any(unicodedata.category(c) in {"Cc", "Cf"} for c in name)):
        raise HTTPException(400, "請簡化檔名，移除路徑或特殊符號後重試")
    if Path(name).suffix.lower() not in MIME:
        raise HTTPException(415, "不支援此錄音格式")
    return name


async def chunk(request, key, offset, size):
    if not re.fullmatch("[0-9a-f]{32}", key) or not 0 <= offset < size or offset % CHUNK:
        raise HTTPException(400, "檔案大小或上傳位置無效")
    if size > MAX_SIZE:
        raise HTTPException(413, "單檔上限為 1 GB")
    expected = min(CHUNK, size - offset)
    data = bytearray()
    async for block in request.stream():
        if len(data) + len(block) > expected:
            raise HTTPException(413, "片段超過預期大小")
        data.extend(block)
    if len(data) != expected:
        raise HTTPException(400, "片段不完整，請重試")
    return data


def cleanup(root):
    # Only remove abandoned imports. Live recordings are outside this directory.
    if not root.is_dir():
        return
    cutoff = time.time() - 86400
    for d in root.iterdir():
        if not re.fullmatch("[0-9a-f]{32}", d.name) or d.is_symlink() or not d.is_dir():
            continue
        audio = d / "recording.original"
        if (audio if audio.exists() else d).stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def verify(audio, extension):
    # Limit parser lifetime. Do not run the decoder in the web server process.
    try:
        result = subprocess.run(
            [sys.executable, "-m", "server.check_audio", str(audio), extension],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(422, "檢查逾時，請確認音檔可播放或另存為其他格式")
    if result.returncode == 2:
        raise HTTPException(415, "找不到可播放的音訊，請檢查格式、檔名及檔案內容")
    if result.returncode:
        raise HTTPException(503, "暫時無法檢查錄音，請稍後重試")


def save(root, key, name, offset, size, data, practice=False, started_at=None, drive_label=""):
    stage = root / ".uploads" / key
    final = root / key
    extension = Path(name).suffix.lower()
    with _lock:
        identity = [name, size] + ([True] if practice else [])
        published = final.exists()
        d = final if published else stage
        audio = d / "recording.original"
        if not published and not offset:
            cleanup(stage.parent)
        if not d.exists():
            if offset:
                raise HTTPException(410, "暫存已清除，請從頭上傳")
            d.mkdir(parents=True)
            (d / "upload.json").write_text(json.dumps(identity), encoding="utf-8")
            (d / "started").write_text(str(started_at or time.time()), encoding="utf-8")
        info = d / ("meeting.json" if published else "upload.json")
        if not info.exists():
            raise HTTPException(409, "請重新選擇錄音檔")
        meta = json.loads(info.read_text(encoding="utf-8"))
        if published:
            if meta.get("source") != "upload":
                raise HTTPException(409, "此編號已使用")
            meta = [meta["filename"], meta["size"]] + ([True] if meta.get("practice") else [])
        if meta != identity:
            raise HTTPException(409, "檔案已變更，請重新選擇")
        received = audio.stat().st_size if audio.exists() else 0
        if received < offset:
            raise HTTPException(409, "請依序上傳錄音片段")
        # A lost response can cause an identical retry, even after publication.
        with audio.open("rb" if published else "a+b") as f:
            f.seek(offset)
            overlap = min(received - offset, len(data))
            if f.read(overlap) != data[:overlap]:
                raise HTTPException(409, "片段內容不符，請重新選擇錄音檔")
            if overlap < len(data):
                if published:
                    raise HTTPException(409, "錄音已完成")
                f.write(data[overlap:])
        received = audio.stat().st_size
        if published or received < size:
            return received, False
        try:
            verify(audio, extension)
        except HTTPException as err:
            if err.status_code in (415, 422):
                shutil.rmtree(stage, ignore_errors=True)
            raise
        meeting = {"id": key, "source": "upload", "filename": name, "size": size,
                   "created_at": time.time(), "state": "complete", "parts": {},
                   "expected": 0, "mime": MIME[extension], "error": ""}
        # An upload begun before consent must not become eligible on resume.
        meeting["upload_started"] = float((d/"started").read_text(encoding="utf-8")) if (d/"started").exists() else 0
        if practice:
            meeting["practice"] = True
        elif drive_label:
            # Keep the label of the original successful upload even on a lost response.
            meeting["drive_label"] = drive_label
        (d / "meeting.json").write_text(json.dumps(meeting, ensure_ascii=False), encoding="utf-8")
        os.rename(d, final)
        (final / "upload.json").unlink(missing_ok=True)
        (final / "started").unlink(missing_ok=True)
        return received, True
