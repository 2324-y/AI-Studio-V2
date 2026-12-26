"""FineCut finishing pass. No changes to shot ranking, clocks or coverage."""
from .adornment import (binding, boxes_at, gesture, graphic, hits, icon_for, inside,
                         mark_for, obstacles, sound_id, target)
from .cut_contract import InvalidCut, fingerprint, pack, require


def _fit(row, sheet, facts):
    for t in range(*row["span"]):
        taken = obstacles(facts, sheet.frames[t])
        for b in boxes_at(row, t):
            if not inside(b) or any(hits(b, r) for r in taken):
                return False
            taken.append(b)
    return True


def _prefer(page, previous):
    if page["busy"]:
        return "S03", "low_contrast"
    if page["measure"]:
        return "S04", "intact_measure"
    if page["kind"] in ("hook", "chapter") and len(page["text"]) <= 24 and previous != "S05":
        return "S05", "short_heading"
    if page["kind"] == "emotion" and page["keyword"]:
        return "S06", "emphasis"
    if page["keyword"]:
        return "S02", "bound_phrase"
    return "S01", "narration"


def _effect(p):
    k = p["kind"]
    if k == "promote":
        return "cart" if gesture(p, *p["span"]) else None
    if p["busy"]:
        return None
    if k in ("detail", "accent", "point", "zoom"):
        if not target(p):
            return None
        return {"detail": "focus", "accent": "pulse"}.get(k, k)
    if k in ("quote", "milestone", "emotion"):
        return {"quote": "ring", "milestone": "confirm", "emotion": "sparkle"}[k]
    if k in ("countdown", "clock", "reminder", "alert", "confirm"):
        return k
    return None


def _place(row, p, kind, painter, family, sheet, facts):
    start, end = p["span"]
    icon = icon_for(kind, family)
    w, h = painter.badge(kind, icon).size
    left = 494-w//2
    loc = target(p)
    if kind == "focus":
        l, t, r, b = loc
        candidates = [[(l+r-w)//2, t-12-h, b+12]]
    elif kind == "point":
        candidates = [[loc[0]-w-12, (loc[1]+loc[3]-h)//2]]
    elif kind == "cart":
        hint = p["intent"]
        start = max(hint["gesture"][0], hint["spoken"][0])
        l, t, r, b = hint["target"]
        candidates = [[(l+r-w)//2, (t+b-h)//2]]
    else:
        candidates = [[left, 202], [68, 206], [720-w//2, 242]]
    for x, y, *other in candidates:
        rects = [[x, a, x+w, a+h] for a in [y, *other]]
        if kind == "cart" and not all(inside(rects[0], hint["zone"]) and
                inside([x, y, x+w, y+h+24], hint["zone"]) for x, y, _, _ in rects):
            continue
        row["fx"] = dict(at=start, until=end, kind=kind, design=graphic(kind),
                         icon=icon, rects=rects)
        if _fit(row, sheet, facts):
            return True
    row["fx"] = None
    return False


def arrange(sheet, body, facts, painter):
    bound = binding(sheet, body, facts, painter.assets.digest)
    pages = facts["pages"]
    ordinary = facts["mode"] == "plain"
    family = 2 if any(p["kind"] == "promote" and p["claim"] is True for p in pages) else (
        1 if any(p["measure"] for p in pages) else 0)
    profile = dict(family=family, color="ink-gold", main="F01",
                   strength=["quiet", "detail", "accent"][family])
    rows, events = [], []
    last = None
    for i, p in enumerate(pages):
        a, b = p["span"]
        wanted, reason = ("S01", "control") if ordinary else _prefer(p, rows[-1]["style"] if rows else None)
        reasons = [reason]
        ideal = wanted
        if wanted == "S06" and b-a < 30:
            ideal = "S02"
            reasons.append("short_static")
        style_order = [ideal, "S01", "S03"]
        y_order = list(dict.fromkeys(([rows[-1]["center"]] if rows else [])+[1490, 330, 1230]))
        chosen = None
        for style in dict.fromkeys(style_order):
            mark = mark_for(style, p)
            try:
                ink, metrics = painter.caption(style, p["text"], mark)
            except InvalidCut as error:
                if str(error) not in ("unreadable", "glyph"):
                    raise
                reasons.append(str(error))
                continue
            for y in y_order:
                x, top = 490-ink.width//2, y-ink.height//2
                row = dict(span=[a, b], index=i, center=y, text=p["text"], metrics=metrics,
                           mark=list(mark) if mark else None, desired=wanted, style=style,
                           rect=[x, top, x+ink.width, top+ink.height], fx=None, reasons=reasons)
                if _fit(row, sheet, facts):
                    chosen = row
                    break
                reasons.append("blocked_position")
            if chosen:
                break
        if not chosen:
            raise InvalidCut("caption_pending:" + ",".join(reasons))
        row = chosen
        kind = None if ordinary else _effect(p)
        row["mix"] = "M03" if not ordinary and p["kind"] == "promote" and p["claim"] is True else (
            "M02" if not ordinary and (p["measure"] or kind in ("focus", "pulse")) else "M01")
        if not kind:
            reasons.append("cart_unconfirmed" if p["kind"] == "promote" else "no_decoration")
        elif rows and rows[-1]["fx"] and rows[-1]["fx"]["kind"] == kind:
            reasons.append("recent_graphic")
        elif not _place(row, p, kind, painter, family, sheet, facts):
            reasons.append("unsafe_graphic")
        else:
            fx = row["fx"]
            code = sound_id(kind)
            if kind == "cart":
                reasons.append("cart_suppresses_regular")
            at = fx["at"]*1600
            stop = at + len(painter.effects[code])//2
            if stop > sheet.narration[2]:
                reasons.append("no_audio_tail")
            elif events and (events[-1]["stop"] > at or last == code and events[-1]["page"] == i-1):
                reasons.append("audio_cooldown")
            else:
                last = code
                event = fingerprint([bound, i, fx, code])
                events.append(dict(id=event, page=i, sample=at, stop=stop, sound=code))
        rows.append(row)
    return pack(dict(bound=bound, profile=profile, rows=rows, events=events))
