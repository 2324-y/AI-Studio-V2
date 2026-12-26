"""Independent acceptance. No planner calls, mutable approvals or publication."""
from .adornment import (binding, gesture, graphic, hits, icon_for, inside, mark_for, obstacles,
                         target)
from .cut_contract import fingerprint, number, pack, require, shape, sha, unpack
from .cut_render import prepare


def _allowed(kind, p, start):
    k = p["kind"]
    if kind == "cart":
        require(k == "promote" and gesture(p, *p["span"])
                and start == max(p["intent"]["spoken"][0], p["intent"]["gesture"][0]), "purchase")
        return "P046"
    require(not p["busy"] and start == p["span"][0], "timing")
    if kind in ("point", "zoom", "focus", "pulse"):
        require(target(p) is not None, "location")
    expected = {"detail": "focus", "accent": "pulse", "quote": "ring",
                "emotion": "sparkle", "milestone": "confirm"}.get(k, k)
    require(kind == expected and kind in ("focus", "pulse", "ring", "sparkle", "point",
            "zoom", "confirm", "clock", "countdown", "reminder", "alert"), "semantic")
    return "P051" if kind in ("focus", "pulse") else "P059"


def _check_mark(row, p, last):
    style = row["style"]
    require(style in ("S01", "S02", "S03", "S04", "S05", "S06"), "style")
    if style in ("S02", "S06"):
        require(p["keyword"], "keyword")
    if style == "S04":
        require(p["measure"], "units")
    if style == "S06":
        require(p["kind"] == "emotion" and p["span"][1]-p["span"][0] >= 30, "short")
    if style == "S05":
        require(p["kind"] in ("hook", "chapter") and len(p["text"]) <= 24
                and last != "S05", "title")
    require(pack(row["mark"]) == pack(mark_for(style, p)), "range")


def inspect(inputs, permit, current, facts, payload, painter, *, visual=None):
    sheet = prepare(*inputs, permit, current, visual=visual)
    plan = unpack(payload)
    shape(plan, "bound profile rows events")
    bound = binding(sheet, inputs[3], facts, painter.assets.digest)
    require(pack(bound) == pack(plan["bound"]), "scope")
    rows = plan["rows"]
    family = number(plan["profile"]["family"], 0, 2)
    require(plan["profile"] == dict(family=family, main="F01", color="ink-gold",
            strength=("quiet", "detail", "accent")[family]), "family")
    require(len(rows) == len(facts["pages"]), "incomplete")
    events = []
    for i, row in enumerate(rows):
        p = facts["pages"][i]
        shape(row, "span index center text metrics mark desired style rect fx reasons mix")
        require(row["text"] == p["text"] and pack(row["span"]) == pack(p["span"])
                and number(row["index"]) == i, "caption")
        _check_mark(row, p, rows[i-1]["style"] if i else None)
        mark = tuple(row["mark"]) if row["mark"] else None
        ink, layout = painter.caption(row["style"], p["text"], mark)
        require(pack(row["metrics"]) == pack(layout) and min(layout["sizes"]) >= 52
                and 1 <= len(layout["lines"]) <= 2, "font")
        l, y, r, z = row["rect"]
        require(r-l == ink.width and z-y == ink.height and ink.getbbox()
                and l == 490-ink.width//2 and y == row["center"]-ink.height//2
                and row["center"] in (330, 1230, 1490), "position")
        lo, hi = p["span"]
        fx = row["fx"]
        if facts["mode"] == "plain":
            require(not fx and row["style"] in ("S01", "S03"), "control")
        if row["mix"] == "M03":
            require(p["kind"] == "promote" and p["claim"] is True, "marketing")
        else:
            require(row["mix"] in ("M01", "M02"))
        if fx is not None:
            shape(fx, "kind design icon at until rects")
            k = fx["kind"]
            at = number(fx["at"], lo, hi-1)
            require(number(fx["until"]) == hi and hi-at >= 18, "clock")
            code = _allowed(k, p, at)
            require(fx["icon"] == icon_for(k, family) and fx["design"] == graphic(k), "icon")
            require(not i or not rows[i-1]["fx"] or rows[i-1]["fx"]["kind"] != k, "frequency")
            badge = painter.badge(k, fx["icon"])
            require(badge.getbbox() and badge.getchannel("A").getextrema()[1] == 255
                    and len(fx["rects"]) == (2 if k == "focus" else 1), "invisible")
            for box in fx["rects"]:
                x, t, u, b = box
                require((u-x, b-t) == badge.size, "bounds")
            if k in ("focus", "point"):
                x0, y0, x1, y1 = target(p)
                if k == "focus":
                    require(fx["rects"][0][3] == y0-12 and t == y1+12 and
                            fx["rects"][0][0] == x == (x0+x1-badge.width)//2, "focus")
                else:
                    require(u == x0-12 and t == (y0+y1-badge.height)//2, "pointer")
            if k == "cart":
                hint = p["intent"]
                a, c, d, e = hint["target"]
                require(x == (a+d-badge.width)//2 and t == (c+e-badge.height)//2, "landing")
            first = at*1600
            end = first+len(painter.effects[code])//2
            recent = events and (events[-1]["stop"] > first or
                                  events[-1]["page"] == i-1 and events[-1]["sound"] == code)
            if not recent and end <= sheet.narration[2]:
                events.append(dict(id=fingerprint([bound, i, fx, code]), page=i,
                                   sample=first, stop=end, sound=code))
        for n in range(lo, hi):
            taken = obstacles(facts, sheet.frames[n])
            overlays = [(row["rect"], lo, row["style"] == "S06", 18)]
            if fx and n >= fx["at"]:
                overlays.extend((box, fx["at"], fx["kind"] != "focus", 24) for box in fx["rects"])
            for idx, (rect, onset, moves, amount) in enumerate(overlays):
                offset = round(amount*((6-min(n-onset, 6))/6)**3) if moves else 0
                actual = [v+offset if j in (1, 3) else v for j, v in enumerate(rect)]
                require(all(type(v) is int for v in actual) and inside(actual)
                        and not any(hits(actual, q) for q in taken), "collision")
                if idx and fx["kind"] == "cart":
                    require(inside(actual, p["intent"]["zone"]), "landing")
                taken.append(actual)
    require(pack(plan["events"]) == pack(events), "audio")
    require(current(permit) is True, "stale")
    return dict(content=sha(payload), binding=fingerprint(bound), production=False)
