"""Growing utterances: transport packets never determine sentence boundaries."""

RATE = 32000
PAUSE = 1.
MAX_SECONDS = 24


class Captions:
    def __init__(self):
        self.audio = bytearray()
        self.base = 0.
        self.position = 0.
        self.closed = 0.
        self.draft = None

    def snapshot(self, final):
        row = self.draft
        a = max(self.base, row['at'] - .08, self.closed)
        b = min(self.position, row['end'] + .04)
        lo, hi = round((a - self.base) * 16000) * 2, round((b - self.base) * 16000) * 2
        return {'at': row['at'], 'end': row['end'], 'speaker': row['speaker'],
                'hint': row.get('hint'), 'pcm': bytes(self.audio[lo:hi]), 'final': final}

    def finish(self):
        if not self.draft:
            return None
        result = self.snapshot(True)
        self.closed = self.draft['end']
        self.draft = None
        return result

    def append(self, pcm, spans, different):
        self.audio.extend(pcm)
        self.position += len(pcm) / RATE
        output = []
        for span in spans:
            if span['end'] <= self.closed:
                continue
            row = self.draft
            if row and span['end'] <= row['end']:
                continue
            switch = row and row['speaker'] is not None and (
                span['speaker'] is not None and row['speaker'] != span['speaker'] or
                span['speaker'] is None and different(row['speaker'], span))
            if row and (span['at'] - row['end'] >= PAUSE or switch or span['end'] - row['at'] >= MAX_SECONDS):
                if switch and row['at'] < span['at'] < row['end']:
                    row['end'] = span['at']
                output.append(self.finish())
                row = None
            if row is None:
                self.draft = {k: span[k] for k in ('at', 'end', 'speaker')}
                self.draft['hint'] = span.get('hint')
                self.draft['at'] = max(self.closed, self.base, self.draft['at'])
            else:
                row['end'] = max(row['end'], span['end'])
                if row['speaker'] is None:
                    row['speaker'] = span['speaker']
                    row['hint'] = span.get('hint')
        if self.draft:
            if self.position - self.draft['end'] >= PAUSE:
                output.append(self.finish())
            else:
                output.append(self.snapshot(False))
        keep = min(self.draft['at'] - .1 if self.draft else self.position, self.position - 8)
        trim = max(0, round((keep - self.base) * 16000)) * 2
        if trim:
            del self.audio[:trim]
            self.base += trim / RATE
        return output

    def resolve(self, spans):
        if self.draft and self.draft['speaker'] is None:
            from server.local_speakers import match_span
            self.draft['speaker'] = match_span(self.draft, spans)

    def clear(self):
        self.audio.clear()
        self.draft = None
