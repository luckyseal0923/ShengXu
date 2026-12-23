"""Readable Drive filenames for recorded and imported audio."""
from datetime import datetime, timezone, timedelta
import re
import unicodedata
from urllib.parse import unquote

from server.uploads import MIME

TAIWAN = timezone(timedelta(hours=8))


def clean_label(value):
    # Never derive a label from an upload path, transcript or meeting topic.
    text = unicodedata.normalize("NFC", value)
    text = "".join(c if c.isprintable() else " " for c in text)
    text = re.sub(r'[/\\:*?"<>|_]+', " ", text)
    return " ".join(text.split())[:32].strip(" .-")


def request_label(request):
    return clean_label(unquote(request.headers.get("x-shengxu-drive-label", "")))


def filename(meeting_id, mime, *, created_at=None, source="live", label=""):
    # Legacy recordings have no timestamp. Never substitute the retry date.
    stamp = (datetime.fromtimestamp(created_at, TAIWAN).strftime("%Y-%m-%d_%H-%M")
             if created_at is not None else "日期不詳")
    kind = "上傳錄音" if source == "upload" else "即時錄音"
    fields = (stamp, clean_label(label), kind, meeting_id[:6].upper())
    suffix = next((ext for ext, media in MIME.items() if media == mime), None)
    if not suffix:
        suffix = ".m4a" if "mp4" in mime else ".webm" if "webm" in mime else ".audio"
    return "_".join(filter(None, fields)) + suffix
