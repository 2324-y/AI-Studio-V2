"""Independent replay of the original contributions against actual decoder output."""

from functools import lru_cache
from io import BytesIO

from .word_layout import layout
from .cut_contract import fingerprint, require, sha


class Readback:
    """Rebuild caption geometry from true source sample ranges using the font mask API."""

    def __init__(self, image, fonts, face, digest, pages, rate, count):
        require(sha(face) == digest and type(rate) is int and rate > 0
                and type(count) is int and 0 < count <= 1800, "font_or_clock")
        self.image = image
        self.face = lru_cache(maxsize=5)(lambda n: fonts.truetype(BytesIO(face), n, index=0))
        self.slots = [None]*count
        previous = 0
        for page in pages:
            text = page["text"]
            edges = []
            for sample in (page["start"], page["end"]):
                require(type(sample) is int and sample >= 0, "cue")
                frame, part = divmod(sample*30, rate)
                edges.append(frame + int(part*2 >= rate))
            start, end = edges
            require(previous <= start < end <= count and 0 < len(text) <= 24
                    and text.strip() and text.isprintable(), "cue")
            lines = (text[:12], text[12:]) if len(text) > 12 else (text,)
            self.slots[start:end] = [lines]*(end-start)
            previous = end
        self.identity = fingerprint(["caption.yuv420.words.2", digest, self.slots])
        self.slots, self.sizes = layout(self.slots, self.face)
        self.masks = lru_cache(maxsize=4)(self._masks)

    def _masks(self, lines):
        image = self.image
        outline = image.new("L", (1080, 240))
        letters = image.new("L", outline.size, 16)
        for row, middle in zip(lines, (120,) if len(lines) == 1 else (66, 174), strict=True):
            for dest, level, radius in ((outline, 255, 4), (letters, 235, 0)):
                raw, offset = self.face(self.sizes[lines]).getmask2(row, "L", anchor="mm", stroke_width=radius, stroke_filled=True)
                left, top = 540 + offset[0], middle + offset[1]
                width, height = raw.size
                require(30 <= left <= 1050-width and 0 <= top <= 240-height, "subtitle_bounds")
                mask = image.frombytes("L", raw.size, bytes(raw))
                dest.paste(level, (left, top, left+width, top+height), mask)
        small = outline.resize((540, 120), image.Resampling.BOX)
        require(outline.getbbox() and letters.getextrema()[1] > 16, "empty_caption")
        return ((outline, letters), (small, 128))

    def rebuild(self, n, raw, size):
        require(size == (1080, 1920) and type(raw) is bytes and len(raw) == 3110400, "raster")
        if self.slots[n] is None:
            return raw
        y, uv = self.masks(self.slots[n])
        plane = bytearray(raw)
        for start, (alpha, paint) in ((1425600, y), (2430000, uv), (2948400, uv)):
            end = start + alpha.width*alpha.height
            part = self.image.frombytes("L", alpha.size, raw[start:end])
            part.paste(paint, (0, 0, alpha.width, alpha.height), alpha)
            plane[start:end] = part.tobytes()
        return bytes(plane)


def replay(row, read):
    """Read by measured index. A borrowed frame participates even at weight one."""
    require(len(row) in (1, 2) and sum(p.weight for p in row) == 7
            and all(type(p.weight) is int and p.weight > 0 for p in row), "blend")
    data = [read(p) for p in row]
    if len(row) == 1:
        return data[0]
    a, b = data
    return bytes(round((x*row[0].weight + y*row[1].weight)/7)
                 for x, y in zip(a, b, strict=True))
