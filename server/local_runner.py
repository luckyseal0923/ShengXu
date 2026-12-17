"""Cancellable LocalGate client; input is already decoded mono PCM16 WAV."""
import json
import sys
import wave
from concurrent.futures import ThreadPoolExecutor

from server import localgate


def clip_ranges(segments, duration):
    """Merge adjacent same-speaker spans; split ASR requests at 30 seconds."""
    merged = []
    for start, end, speaker in sorted(segments):
        start, end = max(0, start), min(duration, end)
        if end <= start:
            continue
        if merged and merged[-1][2] == speaker and 0 <= start - merged[-1][1] <= 1.:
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


def stream(path, model, prefix=0., recognition=True, known=None, anchors=None, shown=None):
    """Sliding-window diarization and ASR; voice features accompany the text."""
    from server import gemini
    heads = recognition == 'head'
    recognition = recognition is True
    with wave.open(str(path), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("Invalid live audio")
        duration = audio.getnframes() / 16000
        if not 0 < duration <= 8 or not 0 <= prefix < duration:
            raise ValueError("Invalid live window")
        pcm = audio.readframes(audio.getnframes())
    try:
        result = localgate.audio("diarizations", localgate.PYANNOTE, localgate.wav(pcm), streaming=True)
        if result.get("streaming") is not True:
            raise gemini.Problem("LocalGate 需更新即時講者介面。")
    except gemini.Problem:
        if not recognition:
            return {"turns": [], "voices": [], "speaker_error": True}
        text = recognize(pcm[round(prefix * 16000) * 2:], model).strip()
        return {"turns": [{"at": prefix, "end": duration, "speaker": None, "text": text}] if text else [],
                "voices": [], "speaker_error": True}
    # A local slot can be reused after a pause. Match each speech interval
    # independently rather than assuming a slot is a whole-window identity.
    origins = {str(i): str(s["speaker"]) for i, s in enumerate(result["exclusive_segments"])}
    spans = [(max(0., float(s["start"])), min(duration, float(s["end"])), str(i))
             for i, s in enumerate(result["exclusive_segments"])]
    spans = [(a, b, key) for a, b, key in spans if b - a >= .12 and (recognition or b > prefix)]
    labels = {key: i for i, key in enumerate(dict.fromkeys(key for _, _, key in spans))}
    if len(labels) > 32:
        raise ValueError("Too many live speakers")
    anchored_slots = {str(s['speaker']) for s in result['exclusive_segments']
                      for lo, hi in (anchors or [])
                      if min(float(s['end']), hi) - max(float(s['start']), lo) >= .35}
    last_anchor = max((b for a, b in (anchors or [])), default=-10.)
    quick = [(a, b, key) for a, b, key in spans
             if b - max(a, prefix) >= .2 and (shown is None or a > shown + .65)
             and (not anchored_slots or origins[key] not in anchored_slots or a - last_anchor >= 1.)]
    quick = quick[-1:]

    def features():
        voices, failed = [], False
        for key, label in labels.items():
            intervals = [(a, b) for a, b, who in spans if who == key]
            # Exclude simultaneous voices from embedding samples. Exclusive
            # diarization alone would hide their overlap.
            clean = []
            for a, b in intervals:
                pieces = [(a, b)]
                for other in result.get("segments", []):
                    if str(other["speaker"]) == origins[key]:
                        continue
                    lo, hi = float(other["start"]), float(other["end"])
                    pieces = [(x, y) for p, q in pieces for x, y in ((p, min(q, lo)), (max(p, hi), q)) if y > x]
                clean.extend(pieces)
            # At most eight seconds, entirely from one window-local speaker.
            samples = b"".join(pcm[round(a * 16000) * 2:round(b * 16000) * 2] for a, b in clean)
            vector = None
            try:
                anchored = any(max(0., min(b, hi) - max(a, lo)) >= .35
                               for a, b in intervals for lo, hi in (known or []))
                if len(samples) >= .7 * 32000 and not anchored:
                    vector = localgate.audio("speaker-embeddings", localgate.CAMPPLUS,
                                             localgate.wav(samples[:8 * 32000]), minimum=.7).get("embedding")
            except gemini.Problem:
                failed = True
            voices.append({"speaker": label, "embedding": vector,
                           "seconds": len(samples) / 32000, "spans": [[a, b] for a, b in intervals]})
        return voices, failed

    turns = []
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-voice") as pool:
        features_job = pool.submit(features)
        for a, b, key in quick if heads else clip_ranges(spans, duration) if recognition else []:
            a = a if heads else max(a, prefix)
            if b - a < .12:
                continue
            text = recognize(pcm[round(a * 16000) * 2:round(b * 16000) * 2], model).strip()
            if text:
                turns.append({"at": round(a, 3), "end": round(b, 3), "speaker": labels[key], "text": text})
        voices, failed = features_job.result()
    return {"turns": turns, "voices": voices, "speaker_error": failed}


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
