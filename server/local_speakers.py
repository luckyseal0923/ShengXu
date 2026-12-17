"""Meeting-local online voice clusters. Embeddings live only for this socket."""
from collections import defaultdict
import math


def unit(values):
    if not values or not 2 <= len(values) <= 4096:
        return None
    norm = math.sqrt(sum(x * x for x in values))
    if not math.isfinite(norm) or norm < 1e-6:
        return None
    return [x / norm for x in values]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) if len(a) == len(b) else -1.


def match_span(row, spans):
    by_key = defaultdict(list)
    for a, b, key in spans:
        a, b = max(a, row['at']), min(b, row['end'])
        if b > a:
            by_key[key].append((a, b))
    scores = []
    for key, intervals in by_key.items():
        total, until = 0., -1.
        for a, b in sorted(intervals):
            total += max(0., b - max(a, until))
            until = max(until, b)
        scores.append((total, key))
    scores.sort(reverse=True)
    duration = row['end'] - row['at']
    if scores and scores[0][0] >= .7 * duration and (len(scores) == 1 or scores[0][0] - scores[1][0] >= .15 * duration):
        return scores[0][1]
    return None


class Tracker:
    def __init__(self):
        self.profiles = {}
        self.history = []
        self.pending = []
        self.resolved = []

    def score(self, key, vector):
        samples = self.profiles[key]
        ranked = sorted((cosine(sample, vector) for sample in samples), reverse=True)
        return sum(ranked[:2]) / min(2, len(ranked))

    def hint(self, vector, previous=None):
        """A display-only guess. Never enroll or train from an early hint."""
        if vector and self.profiles:
            ranked = sorted(((self.score(key, vector), key) for key in self.profiles), reverse=True)
            if ranked[0][0] >= .48 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .10):
                return ranked[0][1]
        if vector is None and previous in self.profiles:
            return previous
        return len(self.profiles) if len(self.profiles) < 32 else None

    def confirm(self, values, start, end):
        vector = unit(values)
        if vector is None or end - start < 2:
            return None
        ranked = sorted(((self.score(key, vector), key) for key in self.profiles), reverse=True)
        key = None
        if ranked and ranked[0][0] >= .64 and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .10):
            key = ranked[0][1]
        elif (not ranked or ranked[0][0] < .48) and len(self.profiles) < 32:
            key = len(self.profiles)
            self.profiles[key] = [vector]
        if key is not None:
            self.resolved.append((start, end, key))
            self.history.append((start, end, key))
        return key

    def apply(self, result, offset, boundary):
        self.resolved = []
        mapping = {}
        voices = sorted(result["voices"], key=lambda voice: voice["spans"][0][0])
        for voice in voices:
            vector = unit(voice["embedding"])
            evidence = defaultdict(float)
            for a, b in voice["spans"]:
                for lo, hi, key in self.history:
                    evidence[key] += max(0., min(offset + b, hi, boundary) - max(offset + a, lo))
            anchors = sorted(((weight, key) for key, weight in evidence.items()), reverse=True)
            ranked = sorted(((self.score(key, vector), key) for key in self.profiles), reverse=True) if vector else []
            key, score = None, -1.
            if anchors and anchors[0][0] >= .35 and anchors[0][0] >= .75 * sum(evidence.values()):
                candidate = anchors[0][1]
                similarity = self.score(candidate, vector) if vector else 1.
                if similarity >= .5:
                    key, score = candidate, similarity
            if key is None and ranked:
                score, candidate = ranked[0]
                margin = score - ranked[1][0] if len(ranked) > 1 else 2.
                if score >= (.58 if voice["seconds"] < 2 else .64) and margin >= .10:
                    key = candidate
            if key is None and vector and len(self.profiles) < 32:
                # Ambiguous similarities stay unassigned; do not invent a new
                # person on each short or noisy utterance.
                best = max((self.score(k, vector) for k in self.profiles), default=-1.)
                spans = [[max(boundary, offset + a), offset + b] for a, b in voice["spans"] if offset + b > boundary]
                record = {"vector": vector, "spans": spans, "seconds": sum(b - a for a, b in spans)}
                if best < .48 and voice["seconds"] >= 2. and spans:
                    key = len(self.profiles)
                    self.profiles[key] = [vector]
                    score = 1.
                elif record["seconds"] >= .7:
                    support = [old for old in self.pending if cosine(old["vector"], vector) >= .58]
                    intervals = sorted(span for item in support + [record] for span in item["spans"])
                    seconds, until = 0., -1.
                    for a, b in intervals:
                        seconds += max(0., b - max(a, until))
                        until = max(until, b)
                    if (best < .48 and support and seconds >= 2.5 and all(
                            cosine(a["vector"], b["vector"]) >= .5 for i, a in enumerate(support) for b in support[:i])):
                        samples = support + [record]
                        vector = unit([sum(item["vector"][i] * item["seconds"] for item in samples)
                                       for i in range(len(vector))])
                        key = len(self.profiles)
                        self.profiles[key] = [vector]
                        score = 1.
                    self.pending.append(record)
            mapping[voice["speaker"]] = key
            if key is not None:
                if vector and score >= .75 and voice["seconds"] >= 1.2:
                    samples = self.profiles[key]
                    if cosine(samples[-1], vector) < .995:
                        samples.append(vector)
                        if len(samples) > 4:
                            del samples[1]
        waiting = []
        for item in self.pending:
            ranked = sorted(((self.score(key, item["vector"]), key) for key in self.profiles), reverse=True)
            if (ranked and ranked[0][0] >= (.58 if item["seconds"] < 2 else .64) and
                    (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= .10)):
                self.resolved.extend((a, b, ranked[0][1]) for a, b in item["spans"])
            elif item["spans"][-1][1] > boundary - 120:
                waiting.append(item)
        self.pending = waiting[-64:]
        for voice in voices:
            if mapping[voice["speaker"]] is None:
                for a, b in voice["spans"]:
                    a = max(a, boundary - offset)
                    if b <= a:
                        continue
                    for lo, hi, key in self.resolved:
                        if min(offset + b, hi) - max(offset + a, lo) >= .7 * (b - a):
                            mapping[voice["speaker"]] = key
        recent = [(max(boundary, offset + a), offset + b, mapping[voice["speaker"]])
                  for voice in voices for a, b in voice["spans"]
                  if mapping[voice["speaker"]] is not None and offset + b > boundary]
        self.history = [row for row in self.history + recent if row[1] > boundary - 4]
        return [{**turn, "at": round(offset + turn["at"], 3),
                 "end": round(offset + turn["end"], 3), "speaker": mapping.get(turn["speaker"])}
                for turn in result["turns"]]

    def close(self):
        self.profiles.clear()
        self.history.clear()
        self.pending.clear()
        self.resolved.clear()


def reconcile(preview, final):
    """Keep confidently corresponding live numbers after the full-file pass."""
    live = [row for row in preview if row.get("speaker") is not None and not row.get("part")]
    if not live:
        return final
    weights, live_totals, final_totals = defaultdict(float), defaultdict(float), defaultdict(float)
    first = 0
    for row in final:
        if row.get("speaker") is None:
            continue
        while first < len(live) and live[first]["end"] <= row["at"]:
            first += 1
        index = first
        while index < len(live) and live[index]["at"] < row["end"]:
            old = live[index]
            overlap = max(0., min(row["end"], old["end"]) - max(row["at"], old["at"]))
            weights[row["speaker"], old["speaker"]] += overlap
            live_totals[old["speaker"]] += overlap
            final_totals[row["speaker"]] += overlap
            index += 1
    mapping, used = {}, set()
    for (new, old), weight in sorted(weights.items(), key=lambda pair: pair[1], reverse=True):
        if (weight >= .5 and weight >= .60 * final_totals[new] and weight >= .60 * live_totals[old]
                and new not in mapping and old not in used):
            mapping[new] = old
            used.add(old)
    next_id = max(row["speaker"] for row in live) + 1
    for row in final:
        key = row.get("speaker")
        if key is not None and key not in mapping:
            mapping[key] = next_id
            next_id += 1
    return [{**row, "speaker": mapping.get(row.get("speaker"))} for row in final]
