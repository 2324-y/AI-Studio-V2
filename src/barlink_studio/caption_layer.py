"""Isolated 1080p YUV420p captions. The caller owns the pinned font and Pillow modules."""
from functools import lru_cache
from io import BytesIO

from .word_layout import layout
from .cut_contract import fingerprint, require, sha


def schedule(body, pages, rate):
    """Validate lossless plan fragments and native timing before physical layout."""
    require(type(rate) is int and rate > 0 and 0 < body["frames"] <= 1800, "clock")
    slots = [None] * body["frames"]
    captions = body["captions"]
    require(0 < len(captions) == len(pages), "pages")
    previous = 0
    for i, (cue, page) in enumerate(zip(captions, pages, strict=True)):
        lo, hi = page["start"], page["end"]
        require(type(lo) is int and type(hi) is int and 0 <= lo < hi, "page_clock")
        a, b = ((60*s+rate)//(2*rate) for s in (lo, hi))
        text = page["text"]
        require(cue["cue"] == i and cue["target"] == [a, b]
                and previous <= a < b <= len(slots), "page_clock")
        require(type(text) is str and text.strip() and text.isprintable() and len(text) <= 24
                and cue["lines"] == [text[j:j+12] for j in range(0, len(text), 12)], "caption")
        slots[a:b] = [tuple(cue["lines"])]*(b-a)
        previous = b
    return tuple(slots)


class Layer:
    """Build separate masks in the two lanes. Apply only to the caption band."""

    def __init__(self, modules, face, expected, slots):
        image, draw, fonts = modules
        require(sha(face) == expected and len(slots) <= 1800, "font")
        self.identity = fingerprint(["caption.yuv420.words.2", expected, slots])
        self.image = image

        @lru_cache(maxsize=5)
        def font_for(size):
            return fonts.truetype(BytesIO(face), size, index=0)

        self.slots, self.sizes = layout(slots, font_for)

        @lru_cache(maxsize=3)
        def masks(lines):
            font = font_for(self.sizes[lines])
            outer = image.new("L", (1080, 240), 0)
            inner = image.new("L", outer.size, 16)
            for i, row in enumerate(lines):
                anchor = (540, 120+(2*i+1-len(lines))*54)
                for plane, outline, color in ((outer, 4, 255), (inner, 0, 235)):
                    brush = draw.Draw(plane)
                    box = brush.textbbox(anchor, row, font=font, anchor="mm", stroke_width=outline)
                    require(30 <= box[0] and box[2] <= 1050 and 0 <= box[1] and box[3] <= 240,
                            "caption_bounds")
                    brush.text(anchor, row, font=font, fill=color, anchor="mm",
                               stroke_width=outline, stroke_fill=color)
            require(outer.getbbox(), "glyph")
            chroma = outer.resize((540, 120), image.Resampling.BOX)
            return ((outer, inner), (chroma, image.new("L", chroma.size, 128)))

        self.masks = masks

    def apply(self, n, raw, size, *, verify=False):
        require(size == (1080, 1920) and type(n) is int and 0 <= n < len(self.slots)
                and type(raw) is bytes and len(raw) == 3110400, "caption_frame")
        if not self.slots[n]:
            return raw
        y, uv = self.masks(self.slots[n])
        result = bytearray(raw)
        for start, (mask, fill) in ((1080*1320, y), (2073600+540*660, uv), (2592000+540*660, uv)):
            end = start+mask.width*mask.height
            orig = self.image.frombytes("L", mask.size, raw[start:end])
            if verify:
                orig.paste(fill, (0, 0), mask)
            else:
                orig = self.image.composite(fill, orig, mask)
            result[start:end] = orig.tobytes()
        return bytes(result)
