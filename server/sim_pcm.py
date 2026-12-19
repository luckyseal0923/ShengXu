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


def clip(d, start, stop, out, count=0):
    """Read one bounded window of an original or a contiguous recording prefix."""
    if not 0 <= start < stop <= MAX_SAMPLES or stop-start > RATE*90:
        raise ValueError("clip")
    converter = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    with source(d, count) as audio:
        stream = audio.streams.audio[0]
        origin = float((stream.start_time or 0)*stream.time_base)
        if not count and start > 2*RATE:
            try:
                audio.seek(int((origin + start/RATE - 1.5)/stream.time_base), stream=stream)
            except av.error.FFmpegError:
                pass
        cursor = start
        for frame in audio.decode(audio=0):
            for pcm in converter.resample(frame):
                if pcm.pts is None:
                    raise ValueError("no timestamp")
                at = round((float(pcm.pts*pcm.time_base)-origin)*RATE)
                if at > cursor + RATE*.08:
                    raise ValueError("gap")
                first = max(0, cursor-at)
                last = min(pcm.samples, stop-at)
                if last > first:
                    out.write(bytes(pcm.planes[0])[2*first:2*last])
                    cursor = at+last
                if cursor >= stop:
                    return


if __name__ == "__main__":
    if len(sys.argv)==5:
        clip(Path(sys.argv[1]),int(sys.argv[2]),int(sys.argv[3]),sys.stdout.buffer,int(sys.argv[4]))
    else:
        decode(Path(sys.argv[1]),sys.stdout.buffer)
