"""Cancellable LocalGate client; input is already decoded mono PCM16 WAV."""
import json
import sys
import wave

from server import localgate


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
    result = localgate.audio("transcriptions", model, localgate.wav(pcm))
    text = result["text"]
    if not isinstance(text, str):
        raise ValueError("Invalid ASR response")
    return text


def run(path, model):
    with open(path, "rb") as audio:
        result = localgate.audio("diarizations", localgate.PYANNOTE, audio)
    spans = [(float(s["start"]), float(s["end"]), str(s["speaker"])) for s in result["exclusive_segments"]]
    labels, turns = {}, []
    with wave.open(path, "rb") as audio:
        for start, end, speaker in clip_ranges(spans, audio.getnframes() / 16000):
            audio.setpos(round(start * 16000))
            pcm = audio.readframes(round(end * 16000) - round(start * 16000))
            text = recognize(pcm, model)
            if text:
                labels.setdefault(speaker, len(labels))
                turns.append({"at": round(start, 3), "end": round(end, 3), "speaker": labels[speaker], "text": text})
    return turns


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:]), ensure_ascii=False))
