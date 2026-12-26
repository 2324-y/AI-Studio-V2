"""Render-process port: caller supplies its pinned Pillow modules, never a default font."""
from functools import lru_cache
from io import BytesIO
from struct import unpack_from
import unicodedata

from .adornment import MEASURE
from .cut_contract import InvalidCut, require

DARK = "#0d1a25"
LIGHT = "#fffefa"
YELLOW = "#ffda48"


def cmap(data):
    """Windows BMP coverage for the two pinned Latin sfnt faces. Reject other layouts."""
    def u32(i):
        return unpack_from(">I", data, i)[0]

    def u16(i):
        return unpack_from(">H", data, i)[0]

    t = next(u32(i+8) for i in range(12, 12+16*u16(4), 16) if data[i:i+4] == b"cmap")
    p = next(t+u32(i+4) for i in range(t+4, t+4+8*u16(t+2), 8)
             if u16(i) == 3 and u16(t+u32(i+4)) == 4)
    m, e = u16(p+6), p+14

    def covered(char):
        x = ord(char)
        for i in range(e, e+m, 2):
            if x <= u16(i):
                a, off = u16(i+m+2), i+3*m+2
                if x < a:
                    return False
                shift = u16(off)
                glyph = u16(off+shift+2*(x-a)) if shift else x
                return glyph > 0 and (glyph+u16(i+2*m+2)) % 65536 != 0
        return False
    return covered


class Painter:
    def __init__(self, assets, modules):
        self.images, self.draw, self.fonts, self.filters = modules
        self.assets = assets
        self.faces = [assets.read(k, "typeface") for k in ("F01", "F02")]
        self.support = [cmap(v) for v in self.faces]
        self.font = lru_cache(32)(self._font)
        self.badge = lru_cache(12)(self._badge)
        self.caption = lru_cache(6)(self._caption)
        self.effects = {i: assets.read(i, "effect_pcm") for i in ("P046", "P051", "P059")}
        require(all(0 < len(b) <= 96000 and len(b) % 2 == 0 for b in self.effects.values()))

    def _font(self, size, weight):
        face = self.fonts.truetype(BytesIO(self.faces[0 if weight else 1]), size)
        if weight:
            face.set_variation_by_axes([18, weight])
        return face

    def clear(self, w, h):
        return self.images.new("RGBA", (w, h))

    def _row(self, style, text, begin, end, index, mark, scale):
        sz, wt, stroke = {"S00": (80, 490, 4), "S01": (78, 875, 8),
                          "S02": (76, 835, 7), "S03": (71, 725, 0),
                          "S04": (72, 630, 4), "S05": (102, 0, 3),
                          "S06": (80, 860, 6)}[style]
        if style == "S05" and index:
            sz, wt = 55, 540
        parts = [(text[begin:end], False)]
        if mark and begin <= mark[0] < mark[1] <= end:
            a, b, _ = mark
            parts = [(text[begin:a], False), (text[a:b], True), (text[b:end], False)]
        commands, sizes = [], []
        x = 28
        for word, hot in parts:
            if not word:
                continue
            panel = hot and style == "S06"
            big = hot and style == "S04"
            size, weight = (106, 0) if big else (sz, wt)
            size = max(52, size*scale//100)
            require(all(self.support[0 if weight else 1](c) for c in word), "glyph")
            f = self.font(size, weight)
            sw = 0 if panel else 6 if big else stroke
            l, top, r, low = f.getbbox(word, anchor="ls", stroke_width=sw)
            x += 16 if panel else 0
            if x+r > 920 or top < -133 or low > 75:
                return None
            ink = DARK if panel else "#a8ffe1" if big else YELLOW if (
                hot or style == "S05" and index) else LIGHT
            commands.append((word, panel, f, sw, ink, x, l, top, r, low))
            sizes.append(size)
            x += round(f.getlength(word)) + (16 if panel else 0)
        tile = self.clear(970, 245)
        d = self.draw.Draw(tile)
        for word, panel, f, sw, ink, x, l, top, r, low in commands:
            if panel:
                d.rounded_rectangle((x+l-15, 147+top-11, x+r+15, 147+low+11), 15, YELLOW)
            d.text((x, 147), word, font=f, fill=ink, anchor="ls",
                   stroke_width=sw, stroke_fill=DARK)
        box = tile.getbbox()
        if not box or min(box[:2]) <= 0 or box[2] >= tile.width or box[3] >= tile.height:
            return None
        return tile.crop(box), sizes

    def _caption(self, style, text, mark):
        require(text and text.isprintable() and not unicodedata.combining(text[0]), "text")
        avoid = [m.span() for m in MEASURE.finditer(text)]
        if mark:
            avoid.append(mark[:2])
        cuts = [i for i, c in enumerate(text) if c.isspace() and text[:i].strip()
                and text[i+1:].strip() and not any(a <= i < b for a, b in avoid)
                and not unicodedata.combining(text[i+1])]
        cuts.sort(key=lambda i: abs(len(text)-2*i))
        splits = [[(0, i), (i+1, len(text))] for i in cuts[:5]]
        if len(text) <= 18 or not splits:
            splits.insert(0, [(0, len(text))])
        else:
            splits.append([(0, len(text))])
        for scale in (100, 92, 84, 76, 68, 60, 50):
            for segments in splits:
                parts = [self._row(style, text, a, b, n, mark, scale)
                         for n, (a, b) in enumerate(segments)]
                if not all(parts):
                    continue
                w = max(image.width for image, _ in parts)
                h = sum(image.height for image, _ in parts)+15*(len(parts)-1)
                if w > (770 if style in ("S03", "S05") else 820) or h > 238:
                    continue
                canvas = self.clear(w+104, h+110)
                d = self.draw.Draw(canvas)
                if style == "S03":
                    d.rounded_rectangle((24, 26, w+80, h+74), 24, (9, 20, 31, 225))
                if style == "S05":
                    d.rectangle((52, 25, 175, 34), YELLOW)
                    d.rectangle((29, 25, 36, 50+h), LIGHT)
                if style == "S04":
                    d.rounded_rectangle((w//2, h+64, w//2+104, h+71), 4, "#a8ffe1")
                y = 50
                for image, _ in parts:
                    x = 52 if style == "S05" else 52+(w-image.width)//2
                    canvas.alpha_composite(image, (x, y))
                    y += image.height+15
                if style != "S00":
                    edge = self.clear(*canvas.size)
                    alpha = canvas.getchannel("A").filter(self.filters.GaussianBlur(4))
                    edge.paste((8, 14, 21), (0, 6, canvas.width, canvas.height+6),
                               alpha.point(lambda a: a*.62))
                    edge.alpha_composite(canvas)
                    canvas = edge
                return canvas.crop(canvas.getbbox()), dict(
                    lines=[[a, b] for a, b in segments], sizes=[z for _, ss in parts for z in ss])
        raise InvalidCut("unreadable")

    def _badge(self, kind, icon):
        # No additional copy, no implicit claims about the product.
        if kind == "focus":
            return self.focus_rail()
        if kind == "sparkle":
            with self.images.open(BytesIO(self.assets.read("E01", "sparkle"))) as file:
                require(file.format == "PNG" and max(file.size) <= 1024)
                return file.convert("RGBA").resize((178, 178), 1)
        out = self.clear(254, 196)
        d = self.draw.Draw(out)
        if kind == "cart":
            d.rounded_rectangle((13, 24, 241, 183), 78, DARK)
            d.rounded_rectangle((13, 14, 241, 173), 78, YELLOW)
        else:
            d.ellipse((42, 10, 212, 180), DARK, LIGHT, 4)
        if kind in ("ring", "pulse"):
            d.arc((12, 4, 243, 190), 185, 508, DARK, 13)
            d.arc((16, 8, 239, 186), 180, 507, YELLOW, 7)
            d.line((33, 151, 195, 188), YELLOW, 7)
        with self.images.open(BytesIO(self.assets.read(icon, "icon_mask"))) as img:
            require(img.format == "PNG" and img.mode == "L" and max(img.size) <= 320)
            mask = img.resize(tuple(round(108*v/max(img.size)) for v in img.size), 1)
        layer = self.images.new("RGBA", mask.size, DARK if kind == "cart" else YELLOW)
        layer.putalpha(mask)
        out.alpha_composite(layer, (127-mask.width//2, 94-mask.height//2))
        return out.crop(out.getbbox())

    def focus_rail(self):
        rail = self.clear(260, 31)
        d = self.draw.Draw(rail)
        for stroke, color in [(12, DARK), (6, YELLOW)]:
            d.line([(6, 29), (6, 6), (253, 6), (253, 29)], color, stroke)
        return rail
