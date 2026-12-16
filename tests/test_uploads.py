import io
import os
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote
import wave

from fastapi.testclient import TestClient

from server import uploads
from server.sessions import Sessions


def wav(length=4000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as f:
        f.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        f.writeframes(bytes(length))
    return buffer.getvalue()


class UploadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        token = secrets.token_urlsafe(24)
        self.auth = {"Authorization": "Bearer " + token}
        with patch.dict(os.environ, SHENGXU_DATA=tmp.name, SHENGXU_TOKEN=token):
            from server import app
        self.server = app
        ctx = patch.multiple(app, DATA=self.data, TOKEN=token, sessions=Sessions(self.data, token))
        ctx.start()
        self.addCleanup(ctx.stop)
        self.queue = self.enter_patch(patch.object(app, "queue_drive_upload"))
        self.client = TestClient(app.app, base_url="https://testserver")
        self.addCleanup(self.client.close)
        self.key = secrets.token_hex(16)

    def enter_patch(self, ctx):
        value = ctx.start()
        self.addCleanup(ctx.stop)
        return value

    def send(self, raw, name="測試 會議.WAV", offset=0, size=None, headers=None):
        return self.client.put("/api/uploads/" + self.key, content=raw,
                               headers={**(self.auth if headers is None else headers),
                                        "X-ShengXu-Filename": quote(name, safe="")},
                               params={"size": len(raw) if size is None else size, "offset": offset})

    def meetings(self):
        return self.client.get("/api/meetings", headers=self.auth).json()

    def test_requires_login_and_blocks_cross_site(self):
        self.assertEqual(self.send(wav(), headers={}).status_code, 401)
        marker = {"X-ShengXu-Session": "device"}
        self.client.post("/api/session?persistent=true", headers={**self.auth, **marker})
        self.assertEqual(self.send(wav(), headers={**marker, "Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertFalse((self.data / ".uploads").exists())
        self.assertEqual(self.send(wav(), headers=marker).status_code, 200)
        self.assertEqual(self.meetings()[0]["source"], "upload")
        self.queue.assert_called_once_with(self.key, "shengxu")

    def test_replay_and_retry_preserve_bytes_and_only_queue_once(self):
        raw = wav(uploads.CHUNK)
        block, tail = raw[:uploads.CHUNK], raw[uploads.CHUNK:]
        total = len(raw)
        self.assertEqual(self.send(tail, offset=uploads.CHUNK, size=total).status_code, 410)
        for _ in range(2):
            result = self.send(block, size=total)
            self.assertEqual(result.json(), {"received": uploads.CHUNK, "id": self.key, "complete": False})
        self.assertEqual(self.meetings(), [])
        self.queue.assert_not_called()
        self.assertEqual(self.send(block, "其他.wav", size=total).status_code, 409)
        self.assertEqual(self.send(bytes(len(block)), size=total).status_code, 409)
        self.assertEqual(self.send(block, size=total + 1).status_code, 409)
        for _ in range(2):
            r = self.send(tail, offset=uploads.CHUNK, size=total)
            self.assertEqual(r.json(), {"id": self.key, "received": total, "complete": True})
        self.assertEqual(self.send(b"x" * len(tail), offset=uploads.CHUNK, size=total).status_code, 409)
        self.queue.assert_called_once_with(self.key, "shengxu")
        m, = self.meetings()
        self.assertEqual((m["source"], m["filename"], m["size"]), ("upload", "測試 會議.WAV", total))
        url = "/api/meetings/" + self.key + "/audio"
        self.assertEqual(self.client.get(url).status_code, 401)
        r = self.client.get(url, headers=self.auth)
        self.assertEqual(r.content, raw)
        self.assertEqual(r.headers["content-type"], "audio/wav")
        self.assertIn(quote("測試 會議.WAV"), r.headers["content-disposition"])
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_reject_bad_file_and_unsafe_name(self):
        for name, status in [("x.pdf", 415), ("測試.mp3", 415), ("../x.wav", 400),
                             ("a\\b.wav", 400), ("a\r\n.wav", 400), ("a\u202e.wav", 400)]:
            with self.subTest(name=name):
                self.assertEqual(self.send(wav(), name).status_code, status)
        for raw in (b"bad file", b"RIFF1234WAVE", wav(0)):
            self.assertEqual(self.send(raw).status_code, 415)
        self.assertEqual(self.meetings(), [])
        self.assertFalse((self.data / ".uploads" / self.key).exists())
        self.queue.assert_not_called()

    def test_invalid_offset_and_limits(self):
        self.assertEqual(self.send(b"").status_code, 400)
        self.assertEqual(self.send(b"x", size=uploads.MAX_SIZE + 1).status_code, 413)
        self.assertEqual(self.send(b"xy", size=1).status_code, 413)
        self.assertEqual(self.send(b"x", size=2).status_code, 400)
        self.assertEqual(self.send(b"xy", size=3, offset=1).status_code, 400)
        self.key = "X" * 32
        self.assertEqual(self.send(wav()).status_code, 400)
        self.assertFalse((self.data / ".uploads").exists())
        self.queue.assert_not_called()

    def test_expired_partial_removed_without_touching_live_meeting(self):
        live = self.client.post("/api/meetings", headers=self.auth).json()
        self.key = live["id"]
        self.assertEqual(self.send(wav()).status_code, 409)
        self.key = secrets.token_hex(16)
        old = self.data / ".uploads" / self.key
        self.send(bytes(uploads.CHUNK), size=uploads.CHUNK + 42)
        then = time.time() - 90000
        os.utime(old / "recording.original", (then, then))
        self.key = secrets.token_hex(16)
        self.assertEqual(self.send(wav()).status_code, 200)
        self.assertFalse(old.exists())
        imported, kept = self.meetings()
        self.assertEqual(kept, live)
        self.assertEqual(imported["id"], self.key)
        self.queue.assert_called_once_with(self.key, "shengxu")

    def test_drive_keeps_suffix_and_excludes_private_filename(self):
        drive = self.server.drive
        media = self.enter_patch(patch.object(drive, "MediaFileUpload"))
        self.enter_patch(patch.object(drive, "credentials"))
        self.enter_patch(patch.object(drive, "_find", side_effect=[[{"id": name, "shared": False, "ownedByMe": True}] for name in ("root","sub")] + [[]]))
        service = self.enter_patch(patch.object(drive, "build")).return_value
        create = service.files.return_value.create
        create.return_value.next_chunk.return_value = (None, {"id": "example"})
        result = drive.upload(self.key, self.data / "私密檔名.mp3", "audio/mpeg", owner="a"*32, username="alice")
        self.assertEqual(create.call_args.kwargs["body"]["parents"],["sub"])
        self.assertEqual(create.call_args.kwargs["body"]["appProperties"]["shengxuOwner"],"a"*32)
        self.assertEqual(result["id"], "example")
        self.assertEqual(create.call_args.kwargs["body"]["name"], "日期不詳_即時錄音_" + self.key[:6].upper() + ".mp3")
        self.assertEqual(media.call_args.kwargs["mimetype"], "audio/mpeg")
