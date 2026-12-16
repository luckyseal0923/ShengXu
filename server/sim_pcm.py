"""Decode a practice file in a bounded child process with no provider credentials."""
from pathlib import Path
import sys

import av
from server.audio_slice import source, RATE, MAX_SAMPLES


def decode(d, out):
    converter = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    total = 0

    def write(frame):
        nonlocal total
        total += frame.samples
        if total > MAX_SAMPLES:
            raise ValueError("duration")
        out.write(bytes(frame.planes[0])[:frame.samples * 2])

    with source(d, 0) as audio:
        for frame in audio.decode(audio=0):
            for pcm in converter.resample(frame):
                write(pcm)
        for pcm in converter.resample(None):
            write(pcm)
    if not total:
        raise ValueError("empty")


if __name__ == "__main__":
    decode(Path(sys.argv[1]),sys.stdout.buffer)
