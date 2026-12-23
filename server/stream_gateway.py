"""Optional LocalGate extension. Load inside LocalGate, not the public ShengXu process."""
import asyncio
import base64
import io
import json
import os
import time
import wave
from types import SimpleNamespace

import httpx
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from server.stream_engine import SECOND, StreamEngine

PATH = "/v1/audio/stream"


class Input:
    """Use LocalGate's own WAV checks, private spool and cleanup."""
    headers = {"content-type": "audio/wav"}

    def __init__(self, pcm, endpoint):
        self.url = SimpleNamespace(path="/v1/audio/" + endpoint)
        self.pcm = pcm

    async def stream(self):
        with io.BytesIO() as buf:
            with wave.open(buf, "wb") as f:
                f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
                f.writeframes(self.pcm)
            yield buf.getvalue()

    async def is_disconnected(self):
        # Inference is bounded by the session task timeout and cancelled with it.
        return False


def install(gate):
    sessions = set()

    @gate.app.websocket(PATH)
    async def stream(ws: WebSocket):
        # Only the Mac process on loopback may use this opt-in interface.
        if (ws.client is None or ws.client.host not in ("127.0.0.1", "::1") or
                "origin" in ws.headers or "x-forwarded-for" in ws.headers or "cf-connecting-ip" in ws.headers):
            await ws.close(code=1008)
            return
        request_id = engine = None
        session = object()
        status, code, sent = "interrupted", 500, 0
        tokens, known, measured = 0, True, False
        created = time.time()
        try:
            user = gate.api_user(ws)
            if str(user["key_id"]) not in os.getenv("LOCALGATE_STREAM_KEY_IDS", "").split(","):
                raise HTTPException(403)
            if sessions:
                raise HTTPException(429)
            sessions.add(session)
            await ws.accept()
            hello = json.loads(await asyncio.wait_for(ws.receive_text(), 8))
            model = hello["asr"]
            if hello.get("protocol") != 1 or not isinstance(model, str) or not 1 <= len(model) <= 160:
                raise HTTPException(400)
            needed = {model: "transcription", gate.speech.PYANNOTE: "diarization",
                      gate.speech.CAMPPLUS: "speaker_embedding"}
            def check():
                if gate.api_user(ws)["key_id"] != user["key_id"]:
                    raise HTTPException(403)
                with gate.db() as db:
                    if not all(gate.policy_allows(db, user["key_id"], name) for name in needed):
                        raise HTTPException(403)
            check()
            available = {m["name"]: m for m in await gate.installed_models() if m["eligible"]}
            if len(needed) != 3 or any(available.get(k, {}).get("kind") != v for k, v in needed.items()):
                raise HTTPException(503)
            check()
            # A single metered live session, with the same account quota and rate checks.
            request_id = gate.reserve(user, 0, model)
            start = time.monotonic()
            async with httpx.AsyncClient(timeout=30, trust_env=False) as http:
                async def infer(kind, pcm):
                    nonlocal tokens, known, measured
                    slot, endpoint, limit = {
                        "segmentation": (gate.diarization_slots, "diarizations", 8),
                        "speaker_embedding": (gate.embedding_slots, "speaker-embeddings", 8),
                        "transcription": (gate.slots, "transcriptions", 30),
                    }[kind]
                    request = Input(pcm, endpoint)
                    async with slot, gate.speech.audio_input(request, limit) as (path, _, _):
                        if kind != "transcription":
                            return await gate.speech.native(request, kind, path, .7)
                        if available[model].get("backend", "ollama") != "ollama":
                            return await gate.asr_runtime.run(request, model, path)
                        audio = base64.b64encode(path.read_bytes()).decode()
                        response = await http.post(gate.OLLAMA + "/api/chat", json={
                            "model": model, "stream": False, "keep_alive": "5m",
                            "messages": [{"role": "user", "content": "", "images": [audio]}]})
                        response.raise_for_status()
                        result = response.json()
                        amount = gate.token_usage(result).get("total_tokens")
                        if amount is None:
                            known = False
                        else:
                            tokens += amount
                            measured = True
                        text = result["message"]["content"]
                        if "<asr_text>" not in text or result.get("done_reason") == "length":
                            raise ValueError("invalid ASR result")
                        return {"text": text.split("<asr_text>", 1)[1].strip()}

                engine = StreamEngine(infer)
                await ws.send_json({"protocol": 1, "ready": True})
                while True:
                    msg = await asyncio.wait_for(ws.receive(), 45)
                    if msg["type"] == "websocket.disconnect":
                        code = 499
                        break
                    check()
                    elapsed = time.monotonic() - start
                    # Allow 0.5x playback. The engine independently caps audio at eight hours.
                    if elapsed > 18*3600:
                        raise HTTPException(408)
                    if msg.get("text") == "ping":
                        await ws.send_text('{"pong":true}')
                        continue
                    pcm = msg.get("bytes")
                    if pcm is None and msg.get("text") != "finish":
                        raise HTTPException(400)
                    if pcm and engine.received + len(pcm) > SECOND*(elapsed*2.1+14):
                        raise HTTPException(429)
                    result = await asyncio.wait_for(engine.feed(pcm), timeout=32)
                    check()
                    reply = json.dumps(result, ensure_ascii=False, allow_nan=False)
                    sent += len(reply.encode())
                    await ws.send_text(reply)
                    if result["done"]:
                        code, status = 200, "completed"
                        break
        except HTTPException as exc:
            code = exc.status_code
        except asyncio.CancelledError:
            code = 499
            raise
        except (WebSocketDisconnect, OSError):
            code = 499
        except Exception:
            code = 502
        finally:
            sessions.discard(session)
            size = engine.received if engine else 0
            if engine:
                engine.clear()
            try:
                if request_id is not None:
                    usage = {"total_tokens": tokens} if known and measured else {}
                    gate.finish(request_id, status, usage, output_bytes=sent)
                with gate.db() as db:
                    if request_id is not None:
                        db.execute("UPDATE requests SET input_bytes=? WHERE id=?", (size, request_id))
                    db.execute("INSERT INTO traffic(key_id,request_id,created,path,http_status) VALUES(?,?,?,?,?)",
                               (getattr(ws.state, "key_id", None), request_id, created, PATH, code))
            finally:
                try:
                    await ws.close(code=1000 if code == 200 else 1013 if code == 429 else 1008)
                except (RuntimeError, OSError, WebSocketDisconnect):
                    pass
