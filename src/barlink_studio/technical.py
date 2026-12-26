"""Deterministic product coverage from original speech boundaries and measured display clocks."""

from bisect import bisect_left
from dataclasses import dataclass

from .cut_contract import assemble_menu, require, total
from .speech import Transcript
from .visual_a import Reading


@dataclass(frozen=True)
class Footage:
    clock: object
    capture: str | None
    rasters: tuple[str, ...]
    quality: tuple[int, ...]
    derived: bool = False


def picture_detail(luma, width):
    """Coarse technical ordering only. No semantic or originality inference."""
    require(type(luma) is bytes and type(width) is int and 1 < width <= len(luma)
            and len(luma) % width == 0, "raster")
    return sum(abs(a-b) for i, (a, b) in enumerate(zip(luma, luma[1:])) if i % width != width-1)


def _groups(pages, rate, length):
    starts = [0]
    for i, page in enumerate(pages[1:], 1):
        t = (page["start"]*30 + rate//2)//rate
        last = (pages[starts[-1]]["start"]*30 + rate//2)//rate if starts[-1] else 0
        if t-last >= 72 and length-t >= 48:
            starts.append(i)
    return starts


def prepare_menu(scope, transcript, sources, *, occupied=frozenset()):
    """Use timed caption pages to define cuts. No supplied topic labels or frame windows."""
    require(type(transcript) is Transcript, "transcript")
    voice = scope["voice"]
    s = transcript.source
    require((voice["version"], voice["sha256"], voice["samples"], voice["rate"]) ==
            (str(s.version), s.sha256, s.samples, s.rate), "voice_binding")
    count = total(s.samples, s.rate)
    pages = transcript.pages()
    changes = _groups(pages, s.rate, count)
    edges = [0] + [(pages[i]["start"]*30+s.rate//2)//s.rate for i in changes[1:]] + [count]
    # Structural beat identifiers describe the edit alone, with no inferred product claims.
    cues = []
    for i, page in enumerate(pages):
        if i in changes:
            action = "beat_" + str(i)
        cues.append(dict(page, topic="product", action=action, stage="develop"))
    menu, reads, cursor = {}, [], {}
    require(set(sources) == {a["version"] for a in scope["pool"]}, "authorization")
    for a in scope["pool"]:
        v = a["version"]
        src = sources[v]
        require(type(src) is Footage and src.derived is False and src.clock.version == v
                and src.clock.sha256 == a["sha256"], "source_identity")
        clock = src.clock.clock_fields()
        require("display" in clock and len(src.quality) == len(src.rasters) == len(clock["pts"])-1
                and all(type(n) is int and n >= 0 for n in src.quality), "visual_coverage")
        menu[v] = dict(clock, sha256=a["sha256"], proxy=[], options=[])
        reads.append(Reading(v, a["sha256"], clock["display"], src.capture, src.rasters, True))
        # Walking forward is conservative, including any frames used only in a dissolve.
        cursor[v] = 1 + max((i for digest, i in occupied if digest == a["sha256"]), default=-1)

    # Fit longer beats first, preserving source capacity for the remaining cuts.
    lengths = [b-a for a, b in zip(edges, edges[1:])]
    for slot in sorted(range(len(lengths)), key=lambda i: (-lengths[i], i)):
        options = []
        for v, item in menu.items():
            lo, pts = cursor[v], item["pts"]
            if lo >= len(pts)-1 or len(item["options"]) >= 20:
                continue
            last = pts[lo] + ((lengths[slot]-1)*item["ticks"])//30
            hi = bisect_left(pts, last+1)
            if hi >= len(pts):
                continue
            values = sources[v].quality[lo:hi]
            detail = min(100, sum(values)//(len(values)*350))
            if not detail:
                continue
            options.append((len(item["options"]), -detail, len(pts)-1-hi, v, lo, hi))
        require(options, "insufficient_footage")
        _, quality, _, v, lo, hi = min(options)
        item = menu[v]
        item["proxy"].append(lo)
        item["options"].append(dict(id="clip_"+str(slot), topic="product",
                                    action=cues[changes[slot]]["action"], scene=v, quality=-quality,
                                    usable=True, anchor=len(item["proxy"])-1, through=hi,
                                    focus=0, speed=[1, 1], look="natural"))
        cursor[v] = hi
    raw, _ = assemble_menu(scope, transcript.language, cues, menu, schema="display-observations.1")
    return raw, tuple(reads)
