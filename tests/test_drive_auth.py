import base64
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import HttpMockSequence
from requests import Response

from server import drive


class DriveAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        drive.STATES.clear()
        self.addCleanup(drive.STATES.clear)
        client = {"web": {"client_id": "test", "client_secret": "test",
                          "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                          "token_uri": "https://oauth2.googleapis.com/token",
                          "redirect_uris": ["https://example.com/callback"]}}
        self.config = patch.object(drive, "config", return_value=(client, "https://example.com/callback"))
        self.config.start()
        self.addCleanup(self.config.stop)

        self.path = Path(self.tmp.name) / "token.json"
        settings = patch.multiple(drive, DATA=self.path.parent, TOKEN_PATH=self.path,
                                  EXPECTED_EMAIL="test@example.com")
        settings.start()
        self.addCleanup(settings.stop)

    def exchange(self, scope, email="test@example.com", verified=True, refresh="test-refresh"):
        query = parse_qs(urlparse(drive.auth_url()).query)
        state = query["state"][0]
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["access_type"], ["offline"])

        def respond(session, request, **kwargs):
            # Exercise real request construction, PKCE and oauthlib's scope parser.
            data = parse_qs(request.body)
            self.assertEqual(data["code"], ["test-code"])
            verifier = data["code_verifier"][0]
            digest = hashlib.sha256(verifier.encode()).digest()
            challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            self.assertEqual(query["code_challenge"], [challenge])
            response = Response()
            response.status_code = 200
            response.request = request
            response._content = json.dumps({
                "token_type": "Bearer", "access_token": "test", "expires_in": 3600,
                "refresh_token": refresh, "scope": scope,
            }).encode()
            return response

        with patch("requests.sessions.Session.send", respond), patch.object(drive, "build") as api:
            api.return_value.userinfo.return_value.get.return_value.execute.return_value = {
                "email": email, "verified_email": verified,
            }
            self.assertEqual(drive.finish_auth(state, "test-code"), "test@example.com")
        self.assertNotIn(state, drive.STATES)
        with self.assertRaises(drive.DriveAuthError) as replay:
            drive.finish_auth(state, "test-code")
        self.assertEqual(replay.exception.stage, "state")

    def test_email_aliases_pkce_and_credential_reload(self):
        for email_scope in ("email", drive.EMAIL_SCOPE, "email " + drive.EMAIL_SCOPE):
            with self.subTest(scope=email_scope):
                self.exchange(f"{drive.DRIVE_SCOPE} openid {email_scope}")
                self.assertTrue(drive.credentials().valid)
                self.assertEqual(drive.status()["account"], "test@example.com")

    def test_missing_or_unexpected_scopes_are_rejected(self):
        for scope in ("openid email", "openid " + drive.DRIVE_SCOPE, None,
                      " ".join(drive.SCOPES) + " https://www.googleapis.com/auth/drive"):
            with self.subTest(scope=scope), self.assertRaises(drive.DriveAuthError) as failure:
                self.exchange(scope)
            self.assertEqual(failure.exception.stage, "scope")
            self.assertFalse(self.path.exists())

    def test_invalid_account_or_no_offline_grant(self):
        for options, stage in (({"email": "other@example.com"}, "account"),
                               ({"verified": False}, "account"), ({"refresh": None}, "refresh_token")):
            with self.subTest(options=options), self.assertRaises(drive.DriveAuthError) as failure:
                self.exchange(" ".join(drive.SCOPES), **options)
            self.assertEqual(failure.exception.stage, stage)
            self.assertFalse(self.path.exists())

    def test_backup_finds_existing_file_using_drive_v3(self):
        http = HttpMockSequence([
            ({"status": "200"}, b'{"files":[{"id":"folder","ownedByMe":true,"shared":false}]}'),
            ({"status": "200"}, b'{"files":[{"id":"user","ownedByMe":true,"shared":false}]}'),
            ({"status": "200"}, b'{"files":[{"id":"existing"}]}'),
        ])
        service = build("drive", "v3", http=http, cache_discovery=False)
        with patch.object(drive, "credentials", return_value=Credentials("dummy")), \
                patch.object(drive, "build", return_value=service):
            self.assertEqual(drive.upload("a" * 32, self.path, "audio/webm", owner="shengxu", username="shengxu")["id"], "existing")

    def test_readable_backup_name_preserves_private_owner_and_meeting_keys(self):
        from unittest.mock import MagicMock
        service = MagicMock()
        create = service.files.return_value.create
        create.return_value.next_chunk.return_value = (None, {"id":"test"})
        owner, meeting = "b"*32, "a"*32
        with patch.object(drive, "credentials"), patch.object(drive, "build", return_value=service), \
                patch.object(drive, "MediaFileUpload"), \
                patch.object(drive, "private_folder", side_effect=["root","account"]) as folders, \
                patch.object(drive, "_find", return_value=[]) as find:
            drive.upload(meeting, self.path, "audio/wav", owner=owner, username="alice",
                         created_at=0, source="upload", label="教學小組")
        folders.assert_called_with(service, "shengxuOwner", owner, "alice", "root")
        for key in (owner, meeting, "'account' in parents"):
            self.assertIn(key, find.call_args.args[1])
        self.assertEqual(create.call_args.kwargs["body"], {
            "name": "1970-01-01_08-00_教學小組_上傳錄音_AAAAAA.wav",
            "parents": ["account"],
            "appProperties":{"shengxuOwner":owner, "shengxuMeeting":meeting},
        })

    def test_private_subfolder(self):
        from unittest.mock import MagicMock
        service = MagicMock()
        create = service.files.return_value.create
        create.return_value.execute.return_value = {"id":"new","ownedByMe":True,"shared":False}
        with patch.object(drive, "_find", return_value=[]) as find:
            self.assertEqual(drive.private_folder(service, "shengxuOwner", "a"*32, "alice", "root"), "new")
            self.assertIn("'root' in parents",find.call_args.args[1])
            self.assertEqual(create.call_args.kwargs["body"]["parents"], ["root"])
            self.assertEqual(create.call_args.kwargs["body"]["name"], "alice")
        for unsafe in [{"shared":True, "ownedByMe":True}, {"shared":False, "ownedByMe":False}, {}]:
            with patch.object(drive, "_find", return_value=[unsafe]), self.assertRaises(PermissionError):
                drive.private_folder(service, "shengxuOwner", "b"*32, "bob", "root")

    def test_state_cannot_be_reused_or_expired(self):
        drive.STATES["expired"] = {"created": time.time() - 601, "code_verifier": "test"}
        for state in ("expired", "missing"):
            with self.subTest(state=state), self.assertRaises(drive.DriveAuthError) as caught:
                drive.finish_auth(state, "test-code")
            self.assertEqual(caught.exception.stage, "state")


if __name__ == "__main__":
    unittest.main()
