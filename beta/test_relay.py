import hashlib
import unittest
from unittest.mock import patch
import secrets
from contextlib import ExitStack
import os

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import relay


class TestSite(unittest.TestCase):
    def setUp(self):
        # All sockets should share a single event loop just like the live relay.
        self.client = self.enterContext(TestClient(relay.app))
        self.worker, self.pilot = secrets.token_hex(20), secrets.token_hex(20)
        self.pilots = [self.pilot] + [secrets.token_hex(20) for _ in range(5)]
        patcher = patch.object(relay, "digests", [hashlib.sha256(t.encode()).hexdigest()
                                                 for t in [self.worker, *self.pilots]])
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
            b.send_text(self.pilots[1])
            two=mac.receive_json()["id"]
            self.assertNotEqual(one,two)
            for sid in (two,one):
                mac.send_json(dict(id=sid,type="partial",text=sid))
            self.assertEqual(a.receive_json()["text"],one)
            self.assertEqual(b.receive_json()["text"],two)

    def test_resource_limits(self):
        for raw, expected in (("0",1), ("5",5), ("10",5), ("bad",1)):
            with patch.dict(os.environ, BETA_STREAMS=raw):
                self.assertEqual(relay.stream_limit(),expected)

    @patch.object(relay,"limit",5)
    def test_five_people_and_release_after_final(self):
        with self.mac() as mac, ExitStack() as clients:
            streams=[]
            for code in self.pilots[:5]:
                ws=clients.enter_context(self.browser())
                ws.send_text(code)
                streams.append((ws,mac.receive_json()["id"]))
                if len(streams)==1:
                    with self.browser() as duplicate:
                        duplicate.send_text(code)
                        self.assertEqual(duplicate.receive()["code"],4409)
            self.assertEqual(len(set(sid for _,sid in streams)),5)
            with self.browser() as full:
                full.send_text(self.pilots[5])
                self.assertEqual(full.receive()["code"],4429)
            first,sid=streams[0]
            first.send_json(dict(type="end"))
            self.assertEqual(mac.receive_json()["type"],"end")
            mac.send_json(dict(id=sid,type="done"))
            self.assertEqual(first.receive_json()["type"],"done")
            first.send_json(dict(type="summary",text="測試"))
            self.assertEqual(mac.receive_json()["type"],"summary")
            with self.browser() as sixth:
                sixth.send_text(self.pilots[5])
                self.assertEqual(mac.receive_json()["type"],"start")

    def test_chunk_boundaries(self):
        for text in ("中"*4000,"中"*4001,"中"*8000,"中"*3000+"。"+"文"*3999,
                     "中"*2500+"\n"+"英"*3500+"\n"+"文"*1000):
            parts=relay.summary_chunks(text)
            self.assertEqual("".join(parts),text)
            self.assertTrue(all(0<len(part)<=4000 for part in parts))

    def test_long_summary_and_retry(self):
        with self.mac() as mac, self.browser() as ws:
            ws.send_text(self.pilot)
            sid=mac.receive_json()["id"]
            ws.send_json(dict(type="end"))
            self.assertEqual(mac.receive_json()["type"],"end")
            mac.send_json(dict(id=sid,type="done"))
            self.assertEqual(ws.receive_json()["type"],"done")
            text="開會內容"*850+"\n"+"散會事項"*800
            for attempt in range(2):
                ws.send_json(dict(type="summary",text=text))
                chunks=[]
                for part in (1,2):
                    request=mac.receive_json()
                    self.assertEqual(request["id"],sid)
                    chunks.append(request["text"])
                    for kind in ("queued","running"):
                        mac.send_json(dict(id=sid,type=kind))
                        self.assertEqual(ws.receive_json(),dict(type=kind,part=part,total=2))
                    fail=part==2 and attempt==0
                    mac.send_json(dict(id=sid,type="failed" if fail else "completed",
                                       text=f"第{attempt}次的第{part}段"))
                self.assertEqual("".join(chunks),text)
                result=ws.receive_json()
                if attempt==0:
                    self.assertEqual(result["type"],"failed")
                else:
                    self.assertEqual(result["type"],"completed")
                    self.assertIn("第1次的第1段",result["text"])
                    self.assertIn("第1次的第2段",result["text"])
                    self.assertNotIn("第0次",result["text"])

    def test_disconnect_closes_caption_socket(self):
        with self.browser() as ws:
            with self.mac() as mac:
                ws.send_text(self.pilot)
                self.assertEqual(mac.receive_json()["type"],"start")
            self.assertEqual(ws.receive()["type"],"websocket.close")

    def test_replay_same_pilot_after_link_loss(self):
        with self.mac() as mac:
            with self.browser() as a:
                a.send_text(self.pilot)
                sid=mac.receive_json()["id"]
                a.send_bytes(bytes(3200))
                self.assertEqual(mac.receive_json()["type"],"audio")
            self.assertEqual(mac.receive_json(),dict(id=sid,type="cancel"))
            with self.browser() as b:
                b.send_text(self.pilot)
                new=mac.receive_json()["id"]
                self.assertNotEqual(new,sid)
                b.send_json(dict(type="catchup"))
                b.send_bytes(bytes(6400))
                self.assertEqual(mac.receive_json()["id"],new)
                mac.send_json(dict(id=sid,type="final",text="前一條連線"))
                mac.send_json(dict(id=new,type="final",text="新稿"))
                self.assertEqual(b.receive_json()["text"],"新稿")
                b.send_json(dict(type="end"))
                self.assertEqual(mac.receive_json()["type"],"end")
                mac.send_json(dict(id=new,type="done"))
                self.assertEqual(b.receive_json()["type"],"done")

    def test_replay_cannot_switch_modes_mid_stream(self):
        with self.mac() as mac, self.browser() as ws:
            ws.send_text(self.pilot)
            self.assertEqual(mac.receive_json()["type"],"start")
            ws.send_bytes(bytes(3200))
            self.assertEqual(mac.receive_json()["type"],"audio")
            ws.send_json(dict(type="catchup"))
            self.assertEqual(ws.receive()["type"],"websocket.close")


if __name__ == "__main__":
    unittest.main()
