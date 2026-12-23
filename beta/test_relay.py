import hashlib
import unittest
from unittest.mock import patch
import secrets

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import relay


class TestSite(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(relay.app)
        self.worker, self.pilot = secrets.token_hex(20), secrets.token_hex(20)
        patcher = patch.object(relay, "digests", [hashlib.sha256(t.encode()).hexdigest()
                                                 for t in (self.worker, self.pilot)])
        patcher.start()
        self.addCleanup(patcher.stop)

    def mac(self):
        return self.client.websocket_connect("/api/beta/worker",
                                             headers={"Authorization":"Bearer "+self.worker})

    def browser(self, origin=relay.origin):
        return self.client.websocket_connect("/api/beta/live", headers={"Origin":origin})

    def test_no_production_routes_or_keys(self):
        self.assertIn("2.0 BETA", self.client.get("/").text)
        for path in ("/api/meetings", "/api/login", "/worker.key", "/relay.py"):
            self.assertEqual(self.client.get(path).status_code, 404)
        with self.assertRaises(WebSocketDisconnect):
            with self.browser("https://other.invalid"):
                pass
        with self.browser() as ws:
            ws.send_text(self.worker)
            self.assertEqual(ws.receive()["code"], 4403)
        with self.browser() as ws:
            ws.send_text(self.pilot)
            self.assertEqual(ws.receive()["code"], 4503)

    @patch.object(relay,"limit",1)
    def test_capacity_and_summary(self):
        with self.mac() as mac, self.browser() as a:
            a.send_text(self.pilot)
            sid=mac.receive_json()["id"]
            with self.browser() as b:
                b.send_text(self.pilot)
                self.assertEqual(b.receive()["code"], 4429)
            a.send_bytes(bytes(3200))
            self.assertEqual(mac.receive_json()["type"], "audio")
            a.send_json({"type":"end"})
            self.assertEqual(mac.receive_json()["type"], "end")
            mac.send_json(dict(id=sid,type="done"))
            self.assertEqual(a.receive_json()["type"], "done")
            a.send_json(dict(type="summary",text="會議重點"))
            self.assertEqual(mac.receive_json()["text"],"會議重點")

    @patch.object(relay,"limit",2)
    def test_stream_isolation(self):
        with self.mac() as mac, self.browser() as a, self.browser() as b:
            a.send_text(self.pilot)
            one=mac.receive_json()["id"]
            b.send_text(self.pilot)
            two=mac.receive_json()["id"]
            self.assertNotEqual(one,two)
            for sid in (two,one):
                mac.send_json(dict(id=sid,type="partial",text=sid))
            self.assertEqual(a.receive_json()["text"],one)
            self.assertEqual(b.receive_json()["text"],two)


if __name__ == "__main__":
    unittest.main()
