"""Isolated Pyannote + Ollama Qwen3-ASR worker. Input is already decoded audio."""
import base64
from contextlib import redirect_stdout
import io
import json
import sys
from urllib.request import Request, ProxyHandler, build_opener
import wave


def clip_ranges(segments, duration):
    """Merge adjacent same-speaker spans; split ASR requests at 30 seconds."""
    merged = []
    for start, end, speaker in sorted(segments):
        start, end = max(0, start), min(duration, end)
        if end <= start:
            continue
        if merged and merged[-1][2] == speaker and 0 <= start - merged[-1][1] <= .6:
            merged[-1][1] = end
        else:
            merged.append([start, end, speaker])
    for start, end, speaker in merged:
        while start < end:
            stop = min(end, start + 30)
            yield start, stop, speaker
            start = stop


def recognize(pcm, model):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        audio.writeframes(pcm)
    payload = {"model": model, "stream": False, "keep_alive": "1m", "messages": [
        {"role": "user", "content": "", "images": [base64.b64encode(buffer.getvalue()).decode()]}]}
    request = Request("http://127.0.0.1:11434/api/chat", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(request, timeout=180) as response:
        result = json.load(response)
    if result.get("done_reason") == "length":
        raise ValueError("incomplete ASR")
    text = result["message"]["content"]
    if "<asr_text>" not in text:
        raise ValueError("unexpected ASR response")
    return text.split("<asr_text>", 1)[1].strip()


def run(path, model_path, model):
    with redirect_stdout(sys.stderr):
        import torch
        from torchcodec.decoders import AudioDecoder
        from pyannote.audio import Pipeline
        torch.set_num_threads(4)
        waveform = AudioDecoder(path, sample_rate=16000, num_channels=1).get_all_samples().data
        pipeline = Pipeline.from_pretrained(model_path)
        result = pipeline({"waveform": waveform, "sample_rate": 16000})
        # Exclusive diarization gives one label per timestamp; overlapping
        # voices remain mixed in the source and still require human checking.
        spans = [(turn.start, turn.end, speaker) for turn, _, speaker in
                 result.exclusive_speaker_diarization.itertracks(yield_label=True)]
        del pipeline, result
    labels, turns = {}, []
    for start, end, speaker in clip_ranges(spans, waveform.shape[1] / 16000):
        pcm = (waveform[0, round(start * 16000):round(end * 16000)].clamp(-1, 1) * 32767).to(torch.int16)
        text = recognize(pcm.numpy().tobytes(), model)
        if text:
            labels.setdefault(speaker, len(labels))
            turns.append({"at": round(start, 3), "end": round(end, 3), "speaker": labels[speaker], "text": text})
    return turns


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:]), ensure_ascii=False))
