import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from server.sessions import COOKIE, COOKIE_SECONDS, LEGACY_DEVICE_SECONDS, PERMANENT, Sessions


WEB = {"X-ShengXu-Session": "device"}


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.password = secrets.token_urlsafe(24)
        self.auth = {"Authorization": "Bearer " + self.password}
        with patch.dict(os.environ, SHENGXU_DATA=tmp.name, SHENGXU_TOKEN=self.password):
            from server import app
        self.server = app
        self.sessions = Sessions(self.data, self.password)
        for ctx in (patch.multiple(app, TOKEN=self.password, DATA=self.data, sessions=self.sessions),
                    patch.object(app.drive, "TOKEN_PATH", self.data / "drive-token.json")):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.client = TestClient(app.app, base_url="https://testserver")
        self.addCleanup(self.client.close)

    def login(self, remember=True):
        r = self.client.post("/api/session", params={"remember": remember}, headers={**WEB, **self.auth})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertNotIn(self.password, r.text)
        return r

    def test_remember_restore_and_logout(self):
        r = self.login()
        cookie = r.headers["set-cookie"].lower()
        for part in ("httponly", "secure", "samesite=strict", "path=/", "max-age=2592000"):
            self.assertIn(part, cookie)
        self.assertNotIn("domain=", cookie)
        self.assertIsNone(r.json()["tab"])
        key = self.client.cookies.get(COOKIE)
        self.assertNotIn(key, r.text)
        database = self.sessions.path.read_bytes()
        self.assertNotIn(self.password.encode(), database)
        self.assertNotIn(key.encode(), database)
        with patch.object(self.server, "sessions", Sessions(self.data, self.password)):
            self.assertTrue(self.client.get("/api/session", headers=WEB).json()["remembered"])
            self.assertEqual(self.client.get("/api/meetings", headers=WEB).status_code, 200)
        self.assertEqual(self.client.delete("/api/session", headers=WEB).status_code, 200)
        self.assertIsNone(self.client.cookies.get(COOKIE))
        self.assertIsNone(self.sessions.lookup(key, True))
        self.assertEqual(self.client.get("/api/drive/status", headers=WEB).status_code, 401)

    def test_default_is_per_tab_and_expires(self):
        result = self.client.post("/api/session", headers={**WEB, **self.auth}).json()
        self.assertFalse(result["remembered"])
        self.assertIsNone(self.client.cookies.get(COOKIE))
        tab = {"X-ShengXu-Session": result["tab"]}
        self.assertTrue(self.client.get("/api/session", headers=tab).json()["connected"])
        self.assertFalse(self.client.get("/api/session", headers=WEB).json()["connected"])
        self.assertIsNone(self.sessions.lookup(result["tab"], True))
        with patch("server.sessions.time.time", return_value=result["expires"]):
            self.assertIsNone(self.sessions.lookup(result["tab"], False))

    def test_fixed_expiry_rotation_and_replacement(self):
        r = self.login()
        first = self.client.cookies.get(COOKIE)
        self.assertIsNone(Sessions(self.data, "a different passphrase").lookup(first, True))
        self.login()
        key = self.client.cookies.get(COOKIE)
        self.assertIsNone(self.sessions.lookup(first, True))
        self.assertNotEqual(first, key)
        self.assertIsNone(self.sessions.lookup(key, False))
        self.assertEqual(LEGACY_DEVICE_SECONDS, 30 * 86400)
        legacy = self.client.get("/api/session", headers=WEB)
        self.assertFalse(legacy.json()["persistent"])
        self.assertNotIn("set-cookie", legacy.headers)
        expires = self.sessions.lookup(key, True)
        self.assertGreaterEqual(expires, r.json()["expires"])
        with patch("server.sessions.time.time", return_value=expires - 1):
            self.assertEqual(self.sessions.lookup(key, True), expires)
        with patch("server.sessions.time.time", return_value=expires):
            self.assertIsNone(self.sessions.lookup(key, True))

    def keep(self, headers=None):
        r = self.client.post("/api/session?persistent=true", headers=headers or {**WEB, **self.auth})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"connected": True, "remembered": True,
                                    "persistent": True, "expires": None, "tab": None})
        self.assertNotIn(self.password, r.text)
        key = self.client.cookies.get(COOKIE)
        self.assertNotIn(key, r.text)
        self.assertNotIn(key.encode(), self.sessions.path.read_bytes())
        return key

    def test_permanent_device_restores_renews_and_revokes(self):
        key = self.keep()
        self.assertEqual(COOKIE_SECONDS, 400 * 86400)
        self.assertIsNone(self.sessions.lookup(key, False))
        self.assertIsNone(Sessions(self.data, "a different passphrase").lookup(key, True))
        with patch.object(self.server, "sessions", Sessions(self.data, self.password)):
            r = self.client.get("/api/session", headers=WEB)
            self.assertTrue(r.json()["persistent"])
            self.assertTrue(r.json()["connected"])
            self.assertIsNone(r.json()["expires"])
            self.assertEqual(r.headers["cache-control"], "no-store")
            for part in ("max-age=34560000", "secure", "httponly", "samesite=strict", "path=/"):
                self.assertIn(part, r.headers["set-cookie"].lower())
            self.assertNotIn("domain=", r.headers["set-cookie"].lower())
            self.assertEqual(self.client.get("/api/meetings", headers=WEB).status_code, 200)
            self.assertEqual(self.client.get("/api/drive/status", headers=WEB).status_code, 200)
            self.assertEqual(self.client.delete("/api/session", headers=WEB).status_code, 200)
        self.assertIsNone(self.client.cookies.get(COOKIE))
        self.assertIsNone(self.sessions.lookup(key, True))
        r = self.client.get("/api/session", headers={**WEB, "Cookie": COOKIE + "=" + key})
        self.assertFalse(r.json()["connected"])
        self.assertNotIn("set-cookie", r.headers)

    def test_permanent_no_server_deadline_and_cleanups(self):
        key = self.keep()
        temporary, _ = self.sessions.issue(False)
        legacy, expiry = self.sessions.issue(True)
        with patch("server.sessions.time.time", return_value=expiry + 10 * 365 * 86400):
            restarted = Sessions(self.data, self.password)
            restarted.issue(False)
            self.assertEqual(restarted.lookup(key, True), PERMANENT)
            self.assertIsNone(restarted.lookup(temporary, False))
            self.assertIsNone(restarted.lookup(legacy, True))
        with self.assertRaises(ValueError):
            self.sessions.issue(False, persistent=True)

    def test_existing_session_requires_explicit_password_to_upgrade(self):
        self.login()
        previous = self.client.cookies.get(COOKIE)
        for headers, code in ((WEB, 401), ({**WEB, "Authorization": "Bearer incorrect"}, 401),
                              ({**WEB, **self.auth, "Sec-Fetch-Site": "cross-site"}, 403)):
            r = self.client.post("/api/session?persistent=true", headers=headers)
            self.assertEqual(r.status_code, code)
            self.assertNotIn("set-cookie", r.headers)
        self.assertGreater(self.sessions.lookup(previous, True), 0)
        self.assertNotEqual(self.keep(), previous)
        self.assertIsNone(self.sessions.lookup(previous, True))

    def test_tab_upgrade_and_isolated_device_logout(self):
        tab = self.login(False).json()["tab"]
        other, _ = self.sessions.issue(True, persistent=True)
        device = self.keep({"X-ShengXu-Session": tab, **self.auth})
        self.assertIsNone(self.sessions.lookup(tab, False))
        self.assertEqual(self.client.delete("/api/session", headers=WEB).status_code, 200)
        self.assertIsNone(self.sessions.lookup(device, True))
        self.assertEqual(self.sessions.lookup(other, True), PERMANENT)

    def test_closed_to_anonymous_and_cross_origin(self):
        bad = {**WEB, "Authorization": "Bearer incorrect"}
        self.assertEqual(self.client.post("/api/session", headers=bad).status_code, 401)
        self.assertIsNone(self.client.cookies.get(COOKIE))
        self.assertEqual(self.client.get("/api/meetings").status_code, 401)
        self.assertEqual(self.client.get("/api/meetings", headers=self.auth).status_code, 200)
        self.login()
        self.assertEqual(self.client.get("/api/meetings", headers=bad).status_code, 401)
        self.assertEqual(self.client.post("/api/meetings").status_code, 401)
        self.assertEqual(self.client.delete("/api/session").status_code, 403)
        for origin in ("same-site", "cross-site"):
            headers = {**WEB, "Sec-Fetch-Site": origin}
            self.assertEqual(self.client.post("/api/drive/connect", headers=headers).status_code, 403)
            self.assertEqual(self.client.delete("/api/session", headers=headers).status_code, 403)
        self.assertTrue(self.client.get("/api/session", headers=WEB).json()["connected"])

    def test_automatic_drive_status_and_recording(self):
        self.keep()
        with patch.object(self.server.drive, "auth_url", side_effect=AssertionError("unrequested OAuth")):
            self.server.drive.TOKEN_PATH.write_text('{"account_email":"example@example.com"}')
            self.assertTrue(self.client.get("/api/drive/status", headers=WEB).json()["connected"])
            self.client.delete("/api/session", headers=WEB)
            self.assertTrue(self.server.drive.TOKEN_PATH.exists())
            self.keep()
        with patch.object(self.server, "queue_drive_upload") as queue:
            post = self.client.post("/api/meetings", headers=WEB).json()
            path = "/api/meetings/" + post["id"]
            for i in range(2):
                self.assertEqual(self.client.put(f"{path}/parts/{i}", content=b"sample", headers=WEB).status_code, 200)
            finish = self.client.post(path + "/finish", json={"expected": 2}, headers=WEB)
            self.assertEqual(finish.json()["state"], "complete")
            queue.assert_called_once_with(post["id"],"shengxu")
            self.assertEqual(self.client.get(path + "/audio", headers=WEB).content, b"samplesample")
            self.assertEqual(self.client.get(path + "/audio").status_code, 401)
