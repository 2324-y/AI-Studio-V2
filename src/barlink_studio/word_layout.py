"""The plan carries lossless text fragments. Break lines only against the pinned face."""
from functools import lru_cache
import unicodedata

from .cut_contract import require


def compose(text, measure):
    """Two lines at most. Keep the exact string including spaces at legal boundaries."""
    require(0 < len(text) <= 24 and text.isprintable() and text.strip(), "caption_text")
    east = any(unicodedata.east_asian_width(ch) in ("W", "F") for ch in text)
    natural = [i for i in range(1, len(text))
               if text[i-1].isspace() and not text[i].isspace() and text[:i].strip()]
    inside = [i for i in range(1, len(text))
              if not unicodedata.combining(text[i]) and text[:i].strip() and text[i:].strip()]
    legacy = (text[:12], text[12:]) if len(text) > 12 else (text,)
    # An extreme unbroken token can exceed a whole row. Prefer reducing the size
    # of that cue before using an internal break. Never silently truncate a glyph.
    for size in range(80, 39, -2):
        def widths(rows):
            result = []
            for row, middle in zip(rows, (120,) if len(rows) == 1 else (66, 174), strict=True):
                l, t, r, b = measure(row, size)
                if l < -510 or r > 510 or t < -middle or b > 240-middle:
                    return None
                result.append(r-l)
            return result

        if east and widths(legacy):
            return legacy, size
        single = widths((text,))
        if single and (len(text) <= 12 or not natural):
            return (text,), size
        candidates = []
        for i in natural or (inside if not single else []):
            pair = (text[:i], text[i:])
            w = widths(pair)
            if w:
                candidates.append((abs(w[0]-w[1]), max(w), i, pair))
        if candidates:
            return min(candidates)[-1], size
        if single:
            return (text,), size
    raise ValueError("字幕超过两行安全区")


def layout(slots, font):
    @lru_cache(maxsize=128)
    def typeset(text):
        return compose(text, lambda row, n: font(n).getbbox(row, anchor="mm", stroke_width=4))

    result, sizes = [], {}
    for parts in slots:
        if not parts:
            result.append(None)
            continue
        text = "".join(parts)
        rows, size = typeset(text)
        require("".join(rows) == text and len(rows) <= 2, "caption_integrity")
        result.append(rows)
        sizes[rows] = size
    return result, sizes
