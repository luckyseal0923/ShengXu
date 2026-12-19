"""Probe a single local recording in a short-lived worker. Never open external URLs."""
import sys

import av


FORMATS = {
    ".m4a": "mov", ".mp3": "mp3", ".wav": "wav", ".aac": "aac",
    ".flac": "flac", ".ogg": "ogg", ".opus": "ogg", ".webm": "matroska",
}


def valid(path, extension):
    options = {"protocol_whitelist": "none", "format_whitelist": ",".join(set(FORMATS.values()))}
    with open(path, "rb") as f, av.open(f, options=options) as media:
        if FORMATS[extension] not in media.format.name.split(",") or not media.streams.audio:
            return False
        if any(not v.disposition & av.stream.Disposition.attached_pic for v in media.streams.video):
            return False
        if extension == ".opus" and media.streams.audio[0].codec_context.name != "opus":
            return False
        return any(frame.samples > 0 for frame in media.decode(audio=0))


if __name__ == "__main__":
    try:
        ok = valid(sys.argv[1], sys.argv[2])
    except (ValueError, OSError, av.FFmpegError):
        ok = False
    sys.exit(0 if ok else 2)
