import hashlib, json, os, re, shutil, subprocess, threading, uuid
from pathlib import Path
from urllib.request import Request, urlopen
from fastapi import FastAPI, Header, HTTPException, Request as Incoming
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("SHENGXU_DATA", str(ROOT / "data"))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
TOKEN = os.environ.get("SHENGXU_TOKEN", "")
if len(TOKEN) < 16:
    raise RuntimeError("請設定至少 16 字元的 SHENGXU_TOKEN")
app = FastAPI(title="聲緒")
app.mount("/static", StaticFiles(directory=ROOT / "web"), name="static")
lock = threading.Lock()

def auth(value):
    import hmac
    if not hmac.compare_digest(value or "", "Bearer " + TOKEN):
        raise HTTPException(401, "驗證失敗")

def folder(meeting):
    if not re.fullmatch(r"[0-9a-f]{32}", meeting): raise HTTPException(400, "無效編號")
    d = DATA / meeting
    if not d.is_dir(): raise HTTPException(404, "找不到錄音")
    return d

def read(d): return json.loads((d / "meeting.json").read_text(encoding="utf-8"))
def write(d, v):
    tmp = d / "meeting.tmp"
    tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "meeting.json")

@app.get("/")
def home(): return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control":"no-store"})

@app.post("/api/meetings")
def create(authorization: str = Header(default="")):
    auth(authorization)
    d = DATA / uuid.uuid4().hex
    d.mkdir(); (d / "parts").mkdir()
    m = {"id": d.name, "state": "recording", "parts": {}, "expected": None, "mime": "", "error": ""}
    write(d, m); return m

@app.get("/api/meetings")
def listing(authorization: str = Header(default="")):
    auth(authorization)
    return [read(d) for d in sorted(DATA.iterdir(), reverse=True) if d.is_dir() and (d / "meeting.json").exists()]

@app.get("/api/meetings/{meeting}")
def status(meeting: str, authorization: str = Header(default="")):
    auth(authorization); return read(folder(meeting))

@app.put("/api/meetings/{meeting}/parts/{index}")
async def part(meeting: str, index: int, request: Incoming, authorization: str = Header(default="")):
    auth(authorization)
    if index < 0 or index > 10000: raise HTTPException(400, "無效片段")
    d = folder(meeting); raw = await request.body()
    if not raw or len(raw) > 100 * 1024 * 1024: raise HTTPException(400, "音檔過大或空白")
    digest = hashlib.sha256(raw).hexdigest()
    with lock:
        m = read(d); key = str(index)
        if key in m["parts"]:
            if m["parts"][key]["sha256"] != digest: raise HTTPException(409, "相同片段編號的內容不一致")
            return {"ok": True, "sha256": digest}
        if m["state"] != "recording": raise HTTPException(409, "錄音已結束")
        temp = d / "parts" / (key + ".tmp"); temp.write_bytes(raw)
        os.replace(temp, d / "parts" / (key + ".bin"))
        m["parts"][key] = {"sha256": digest, "size": len(raw)}; write(d, m)
    return {"ok": True, "sha256": digest}

class Finish(BaseModel):
    expected: int
    mime: str = ""

@app.post("/api/meetings/{meeting}/finish")
def finish(meeting: str, body: Finish, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting)
    if body.expected < 1 or body.expected > 10001: raise HTTPException(400, "片段數量無效")
    with lock:
        m = read(d)
        missing = [i for i in range(body.expected) if str(i) not in m["parts"]]
        if missing: raise HTTPException(409, {"missing": missing})
        if len(m["parts"]) != body.expected: raise HTTPException(409, "片段數量不一致")
        if m["state"] == "complete": return m
        # MediaRecorder timeslice fragments form one stream; join bytes before remuxing.
        combined = d / "recording.original"
        with combined.open("wb") as out:
            for i in range(body.expected):
                with (d / "parts" / f"{i}.bin").open("rb") as src: shutil.copyfileobj(src, out)
        m.update(expected=body.expected, mime=body.mime, state="complete", error="")
        write(d, m)
    return m

@app.get("/api/meetings/{meeting}/audio")
def audio(meeting: str, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting); m = read(d)
    if m["state"] != "complete": raise HTTPException(409, "尚未完成")
    return FileResponse(d / "recording.original", media_type=m["mime"] or "application/octet-stream", filename="recording")

class Summary(BaseModel):
    transcript: str
    model: str = ""

@app.post("/api/meetings/{meeting}/summary")
def summarize(meeting: str, body: Summary, authorization: str = Header(default="")):
    auth(authorization); d = folder(meeting)
    if not body.transcript.strip() or len(body.transcript) > 200000: raise HTTPException(400, "逐字稿空白或過長")
    # This endpoint is deliberately restricted to a local Ollama service.
    model = body.model.strip() or os.environ.get("SHENGXU_OLLAMA_MODEL", "qwen3.5:9b")
    prompt = "請根據以下逐字稿以臺灣繁體中文整理：重點、明確決議、待辦（負責人與期限）、待確認事項。不確定請標示待確認，不得編造。\n\n" + body.transcript
    payload = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    try:
        req = Request("http://127.0.0.1:11434/api/generate", data=payload, headers={"Content-Type":"application/json"})
        with urlopen(req, timeout=300) as res: result = json.load(res).get("response", "")
    except Exception as exc: raise HTTPException(502, "無法連接本機 Ollama，請確認服務與模型已啟動：" + str(exc))
    (d / "transcript.txt").write_text(body.transcript, encoding="utf-8")
    (d / "summary.txt").write_text(result, encoding="utf-8")
    return {"summary": result}
