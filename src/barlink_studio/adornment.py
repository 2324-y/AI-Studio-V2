"""Immutable wire inputs to the isolated FineCut finishing pass, in display frames."""
from dataclasses import asdict
import re

from .cut_contract import fingerprint, require, number, shape, token, unpack

DESIGNS = tuple(f"{group}{i:02}" for group, start, stop in
                 (("S", 0, 7), ("I", 1, 19), ("T", 1, 5), ("M", 1, 4))
                 for i in range(start, stop))
# Not an NLP recognizer. A whole supported expression must also have a trusted span.
MEASURE = re.compile(r"(?<![\w.,])(?:[$€£]\s?\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
                     r"\s?(?:cm|mm|kg|g|km|ml|m|GB|MP|Hz|USD|EUR|€|%|s))(?!\w)")


def inside(box, outer=(20, 20, 1060, 1900)):
    l, t, r, b = box
    return outer[0] <= l < r <= outer[2] and outer[1] <= t < b <= outer[3]


def hits(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def project(box, transform):
    """Rotate coded edges as DisplayClock does, then crop, reflect and scale outwards."""
    w, h, turn, crop, mirror = transform
    number(w, 1, 65536)
    number(h, 1, 65536)
    require(type(mirror) is bool and number(turn) in (0, 90, 180, 270))
    require(all(type(x) is int for x in [*box, *crop]) and inside(box, (0, 0, w, h)))
    x, y, r, b = box
    for _ in range(turn // 90):
        x, y, r, b = y, w-r, b, w-x
        w, h = h, w
    require(inside(crop, (0, 0, w, h)), "crop")
    if not hits([x, y, r, b], crop):
        return None
    l, t, u, v = crop
    w, h = u-l, v-t
    x, y, r, b = max(0, x-l), max(0, y-t), min(w, r-l), min(h, b-t)
    if mirror:
        x, r = w-r, w-x
    return [1080*x//w, 1920*y//h, (1080*r+w-1)//w, (1920*b+h-1)//h]


def obstacles(facts, sources):
    """Both sides of a transition and every frame of each animation are mandatory."""
    result = []
    for key, index in sources:
        track = facts["tracks"].get(key)
        require(track is not None and 0 < len(track["ranges"]) <= 1800, "unobserved")
        spans = [z for z in track["ranges"] if z[0] <= index < z[1]]
        require(len(spans) == 1, "missing_mask")
        for box in spans[0][2]:
            xy = project(box, track["map"])
            if xy:
                result.append(xy)
    return result


def binding(sheet, body, facts, assets):
    p = unpack(body)
    require(facts is not None and facts.get("pages"), "captions_unavailable")
    shape(facts, "origin revision cut layout language variant mode tracks pages")
    require(facts["origin"] == ("synthetic.1" if p["origin"] == "fixed-observations.1"
                                else "controlled.1"), "fixture_source")
    require(facts["cut"] == sheet.permit.plan_digest == fingerprint(p)
            and facts["language"] == p["audio"]["language"]
            and facts["language"] in ("en", "de", "es"), "language_or_scope")
    require(facts["mode"] in ("auto", "plain") and token(facts["revision"])
            and token(facts["variant"]) and facts["layout"] == "display.1", "revision")
    require(sheet.narration[1] == 48000 and len(sheet.frames) == p["frames"], "clock")
    cues = p["audio"]["transcript"]
    require(len(facts["pages"]) == len(cues), "pages")
    for item, cue in zip(facts["pages"], cues, strict=True):
        shape(item, "text span kind claim focus intent keyword measure busy")
        text, span = item["text"], item["span"]
        require(text == cue["text"] and span == [(cue[k]+800)//1600 for k in ("start", "end")]
                and all(type(x) is int for x in span), "page_binding")
        require(span[1]-span[0] >= 18, "short_page")
        require(30*sum(not c.isspace() for c in text) <= 22*(span[1]-span[0]), "reading_speed")
        require(type(item["busy"]) is bool and item["kind"] in
                ("talk", "hook", "chapter", "accent", "emotion", "detail", "quote",
                 "milestone", "promote", "confirm", "countdown", "clock", "alert",
                 "reminder", "point", "zoom"), "semantics")
        require(type(item["claim"]) is bool, "claim")
        if facts["origin"] == "controlled.1":
            # Until there is an authenticated semantic producer, real footage only
            # supports a controlled caption and conservative occupancy rectangles.
            require(item["kind"] == "talk" and not item["claim"] and
                    all(item[k] is None for k in ("focus", "keyword", "measure", "intent")),
                    "unverified_semantics")
        for name in ("keyword", "measure"):
            mark = item[name]
            if mark is not None:
                a, b, phrase = mark
                require(number(a, 0, len(text)-1) < number(b, 1, len(text))
                        and text[a:b] == phrase and phrase.strip(), "word_range")
                if name == "measure":
                    require(any(m.span() == (a, b) for m in MEASURE.finditer(text)), "unit")
    require(set(facts["tracks"]) == {s["version"] for s in p["shots"]}, "track_scope")
    for s in p["shots"]:
        tr = facts["tracks"][s["version"]]
        require(tr["digest"] == s["source"] and tr["mapping"] == s["mapping"], "track")
    return dict(schema="finecut.artwork.1", context=p["context"], permit=asdict(sheet.permit),
                inputs=fingerprint(facts), assets=token(assets, True), production=False,
                timeline=fingerprint(sheet.frames), samples=sheet.narration[2])


def gesture(page, start, end):
    """A positive claim alone never qualifies an on-screen cart."""
    intent = page["intent"]
    if type(intent) is not dict or page["kind"] != "promote" or page["claim"] is not True:
        return False
    shape(intent, "object spoken gesture target state polarity pointing owner zone")
    for field, size in (("spoken", 2), ("gesture", 2), ("zone", 4), ("target", 4)):
        values = intent[field]
        if type(values) is not list or len(values) != size or not all(type(v) is int for v in values):
            return False
    a, b = intent["spoken"]
    c, d = intent["gesture"]
    return (intent["state"] == "confirmed" and intent["polarity"] == "buy"
            and intent["pointing"] == "point" and intent["object"] == intent["owner"]
            and type(intent["owner"]) is str and bool(intent["owner"].strip())
            and start <= min(a, c) and max(b, d) <= end and max(a, c) < min(b, d)
            and intent["zone"] is not None and inside(intent["zone"])
            and inside(intent["target"], intent["zone"]) and end-max(a, c) >= 18)


def position(rect, effect, age):
    x, y, r, b = rect
    shift = round((18 if effect == "S06" else 24)*max(0, 6-age)**3/216) if effect else 0
    return [x, y+shift, r, b+shift]


def sound_id(kind):
    return {"focus": "P051", "pulse": "P051", "cart": "P046"}.get(kind, "P059")


def mark_for(style, page):
    mark = page["measure"] if style == "S04" else page["keyword"] if style in ("S02", "S06") else None
    return tuple(mark) if mark else None


def icon_for(kind, family):
    if kind in ("reminder", "clock"):
        return {"reminder": "I16", "clock": "I14"}[kind]
    if kind in ("cart",):
        return ("I07", "I08", "I09")[family]
    if kind in ("alert", "countdown"):
        return ("I18" if family == 2 else "I17") if kind == "alert" else (
            "I15" if family == 2 else "I13")
    if kind in ("sparkle", "focus"):
        return None
    base = 1 if kind == "point" else 4 if kind in ("ring", "zoom", "pulse") else 10
    return f"I{base+family:02}"


def graphic(kind):
    return {"focus": "T01", "ring": "T02", "pulse": "T02",
            "cart": "T03", "sparkle": "T04"}.get(kind)


def target(page):
    focus = page["focus"]
    if (type(focus) is dict and focus.get("reliable") is True and focus.get("object")
            and type(focus.get("box")) is list and len(focus["box"]) == 4
            and all(type(v) is int for v in focus["box"]) and inside(focus["box"])):
        return focus["box"]
    return None


def boxes_at(row, frame):
    boxes = [position(row["rect"], row["style"] == "S06" and "S06",
                      frame-row["span"][0])]
    fx = row["fx"]
    if fx and fx["at"] <= frame < fx["until"]:
        boxes.extend(position(r, fx["kind"] != "focus", frame-fx["at"]) for r in fx["rects"])
    return boxes
