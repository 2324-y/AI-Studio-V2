"""Original-language speech facts. Only the isolated analysis adapter loads the model."""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import re
from uuid import UUID


class Uncertain(ValueError):
    """Missing observations are never evidence of silence."""


def check(condition, code):
    if not condition:
        raise Uncertain(code)


def ticks(value, rate):
    """Nearest sample, half up. Avoid rounding once per word or accumulating deltas."""
    position = Fraction(str(value)) * rate
    check(position >= 0, "speech_clock")
    return (2 * position.numerator + position.denominator) // (2 * position.denominator)


@dataclass(frozen=True)
class Source:
    version: UUID
    sha256: str
    samples: int
    rate: int

    def __post_init__(self):
        check(type(self.version) is UUID and type(self.sha256) is str
              and re.fullmatch("[0-9a-f]{64}", self.sha256), "speech_identity")
        check(type(self.samples) is int and type(self.rate) is int and 0 < self.rate <= 192000
              and 0 < self.samples <= self.rate * 60, "speech_clock")

    def length(self, rate):
        return ticks(Fraction(self.samples, self.rate), rate)


def decode(probe, path, suffix, source):
    """Caller pins the admitted object. Revalidate content and both independent sample counts."""
    check(type(source) is Source and suffix in ("mp3", "wav", "flac"), "speech_source")
    with path.open("rb") as stream:
        check(hashlib.file_digest(stream, "sha256").hexdigest() == source.sha256, "speech_identity")
    clocks = {}
    for rate in (source.rate, 16000, 48000):
        if rate in clocks:
            continue
        args = ["-nostdin", "-xerror", "-protocol_whitelist", "file", "-format_whitelist",
                suffix, "-threads", "1", "-i", str(path), "-map", "0:a:0", "-vn", "-ac", "1",
                "-ar", str(rate), "-threads", "1", "-f", "s16le", "-"]
        pcm = probe.call("ffmpeg", args, (source.length(rate)+2)*2)
        # A short native decode is never eligible. Some swresample flushes
        # stop at floor. Recover only the last in-timeline sample, and
        # require an identical prefix down to the last byte of the first decode.
        whole, remainder = divmod(source.samples * rate, source.rate)
        if source.rate in clocks and remainder and whole and len(pcm) == 2 * whole:
            end = whole + 1
            graph = f"apad=pad_len=256,aresample={rate},atrim=end_sample={end}"
            i = args.index("-ar")
            flushed = probe.call("ffmpeg", args[:i] + ["-af", graph] + args[i:], (end+2)*2)
            check(len(flushed) == end*2 and flushed.startswith(pcm), "speech_truncated")
            pcm = flushed
        check(len(pcm) % 2 == 0 and 0 <= len(pcm)//2*source.rate - source.samples*rate
              < source.rate, "speech_truncated")
        clocks[rate] = pcm
    return clocks


@dataclass(frozen=True)
class Word:
    start: int
    end: int
    text: str
    probability: float


@dataclass(frozen=True)
class Transcript:
    source: Source
    recognizer: str
    language: str
    confidence: float
    pcm16: str
    words: tuple[Word, ...]

    def pages(self):
        """Break only at observed word boundaries. Keep low-confidence and zero-duration words."""
        words = self.words

        def legal(start):
            lo = words[start].start
            text = ""
            choices = []
            for j in range(start, len(words)):
                text += words[j].text
                bare = text.strip()
                if len(bare) > 24:
                    break
                hi = words[j].end
                if not bare or hi <= lo:
                    continue
                frames = (hi*30+self.source.rate//2)//self.source.rate - (
                    lo*30+self.source.rate//2)//self.source.rate
                if frames < 18 or 30*sum(not c.isspace() for c in bare) > 22*frames:
                    continue
                end = j+1 == len(words)
                if not end and words[-1].end - words[j+1].start < self.source.rate*3//5:
                    continue
                pause = end or words[j+1].start-hi >= self.source.rate//4
                priority = (int(end), int(bare[-1] in "。！？.!?，,") + int(pause), j)
                choices.append((priority, j+1, hi, bare))
            return choices

        # Leave the original preference order intact. Only roll back a break
        # if its suffix cannot finish with the same timing and count bounds.
        pages = []
        start = 0
        needed = None
        while start < len(words):
            choices = legal(start)
            if needed is None and (not choices or len(pages) == 100):
                needed = [len(words)+1] * len(words) + [0]
                for i in range(len(words)-1, -1, -1):
                    needed[i] = min((1+needed[j] for _,j,_,_ in legal(i)), default=len(words)+1)
                check(needed[0] <= len(words), "caption_timing")
                check(needed[0] <= 100, "caption_count")
                pages.clear()
                start = 0
                continue
            if needed is not None:
                choices = [c for c in choices if needed[c[1]] <= min(len(words), 99-len(pages))]
            check(choices, "caption_timing")
            lo = words[start].start
            _, start, hi, line = max(choices)
            pages.append(dict(start=lo, end=hi, text=line))
        check(0 < len(pages) <= 100, "caption_count")
        return pages


def recognize(source, pcm, model_id, infer: Callable):
    """Consume actual word observations once for the entire admitted narration."""
    check(type(source) is Source and type(pcm) is bytes and len(pcm) % 2 == 0
          and 0 <= len(pcm)//2*source.rate - source.samples*16000 < source.rate,
          "speech_truncated")
    check(type(model_id) is str and re.fullmatch("[0-9a-f]{64}", model_id), "model_identity")
    language, confidence, rows = infer(pcm)
    check(type(language) is str and re.fullmatch("[a-z]{2,3}", language)
          and type(confidence) in (float, int) and 0 <= confidence <= 1, "language")
    words = []
    last = 0
    for begin, end, text, probability in rows:
        lo, hi = ticks(begin, source.rate), ticks(end, source.rate)
        check(last <= lo <= hi <= source.samples, "word_clock")
        check(type(text) is str and text and text.isprintable() and len(text) <= 240
              and type(probability) in (float, int) and 0 <= probability <= 1, "word")
        words.append(Word(lo, hi, text, probability))
        check(len(words) <= 4096, "word_limit")
        last = hi
    check(words and last > words[0].start, "no_speech")
    return Transcript(source, model_id, language, confidence, hashlib.sha256(pcm).hexdigest(),
                      tuple(words))


class Analysis:
    """Batch-local, single-lane cache. Only completed results can be reused."""

    def __init__(self):
        self.results = {}

    def once(self, source, model_id, pcm, infer):
        key = source.version
        if key not in self.results:
            self.results[key] = recognize(source, pcm, model_id, infer)
        result = self.results[key]
        check((result.source, result.recognizer, result.pcm16) ==
              (source, model_id, hashlib.sha256(pcm).hexdigest()), "speech_identity")
        return result
