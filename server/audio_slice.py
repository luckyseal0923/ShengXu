"""Decode only local audio in a bounded subprocess, without access to API keys."""
from contextlib import contextmanager
from pathlib import Path
import sys

import av


class Parts:
    """Expose a contiguous MediaRecorder prefix as a non-seekable byte stream."""

    def __init__(self, directory, count):
        self.paths = iter(directory / "parts" / f"{i}.bin" for i in range(count))
        self.current = None

    def read(self, size):
        while True:
            if self.current is None:
                path = next(self.paths, None)
                if path is None:
                    return b""
                self.current = path.open("rb")
            block = self.current.read(size)
            if block:
                return block
            self.current.close()
            self.current = None

    def close(self):
        if self.current:
            self.current.close()


@contextmanager
def source(directory, count):
    stream = Parts(directory, count) if count else (directory / "recording.original").open("rb")
    try:
        with av.open(stream, options={"protocol_whitelist": "none",
                                      "format_whitelist": "mov,matroska,mp3,wav,aac,flac,ogg"}) as media:
            yield media
    finally:
        stream.close()


RATE = 16000
MAX_SAMPLES = 8 * 3600 * RATE


def extract(directory, count, skip, output):
    # Browser blobs can split a packet. Decode from the beginning, then drop
    # already submitted samples, never a guessed multiple of five minutes.
    position = 0
    resample = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    wav = Path(output).suffix == ".wav"
    with source(directory, count) as src, av.open(str(output), "w", format="wav" if wav else "flac") as target:
        stream = target.add_stream("pcm_s16le" if wav else "flac", rate=RATE)
        stream.layout = "mono"

        def emit(frame):
            nonlocal position
            start = max(0, skip - position)
            position += frame.samples
            if position > MAX_SAMPLES:
                raise ValueError("duration")
            if start >= frame.samples:
                return
            if start:
                tail = av.AudioFrame(format="s16", layout="mono", samples=frame.samples - start)
                tail.sample_rate = RATE
                tail.planes[0].update(bytes(frame.planes[0])[2 * start:2 * frame.samples])
                frame = tail
            frame.pts = None
            target.mux(stream.encode(frame))

        try:
            for decoded in src.decode(audio=0):
                for frame in resample.resample(decoded):
                    emit(frame)
        except av.error.InvalidDataError:
            if not count:
                raise
        if not count:
            for frame in resample.resample(None):
                emit(frame)
        if position <= skip:
            raise ValueError("no new audio")
        target.mux(stream.encode(None))
    return position


if __name__ == "__main__":
    print(extract(Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]))
