import base64
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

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

    def test_pkce_verifier_is_preserved_for_token_exchange(self):
        url = drive.auth_url()
        query = parse_qs(urlparse(url).query)
        state = query["state"][0]
        verifier = drive.STATES[state]["code_verifier"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(query["code_challenge"], [challenge])
        creds = MagicMock(refresh_token="test-refresh")
        creds.to_json.return_value = json.dumps({"token": "test"})
        service = MagicMock()
        service.userinfo.return_value.get.return_value.execute.return_value = {"email": "test@example.com", "verified_email": True}
        seen = []

        def fetch_token(flow, **kwargs):
            seen.append(flow.code_verifier)

        with patch.object(drive, "DATA", Path(self.tmp.name)), patch.object(drive, "TOKEN_PATH", Path(self.tmp.name) / "token.json"), patch.object(drive, "EXPECTED_EMAIL", "test@example.com"), patch.object(drive, "build", return_value=service), patch.object(drive.Flow, "fetch_token", autospec=True, side_effect=fetch_token), patch.object(drive.Flow, "credentials", new_callable=lambda: property(lambda self: creds)):
            self.assertEqual(drive.finish_auth(state, "test-code"), "test@example.com")
        self.assertEqual(seen, [verifier])
        self.assertNotIn(state, drive.STATES)

    def test_state_cannot_be_reused_or_expired(self):
        drive.STATES["expired"] = {"created": time.time() - 601, "code_verifier": "test"}
        for state in ("expired", "missing"):
            with self.subTest(state=state), self.assertRaises(drive.DriveAuthError) as caught:
                drive.finish_auth(state, "test-code")
            self.assertEqual(caught.exception.stage, "state")


if __name__ == "__main__":
    unittest.main()
