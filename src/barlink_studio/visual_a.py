"""Scoped visual-A decisions. A risk decision is not a DISTINCT observation."""

from dataclasses import dataclass
from types import MappingProxyType

from .contracts import Frames, Selection
from .cut_contract import fingerprint, observations, require, sha, token


@dataclass(frozen=True)
class Reading:
    """Supplied only by the independent, pinned local probe, never by a plan or HTTP."""

    version: str
    content: str
    display: str
    capture: str | None
    rasters: tuple[str, ...]
    completed: bool
    derived: bool = False


@dataclass(frozen=True)
class Decision:
    binding: str
    judgment: str
    reason: str
    denial: str | None

    def receipt(self):
        return dict(rule="visual-A/1", binding=self.binding, judgment=self.judgment,
                    reason=self.reason, blocked=self.denial, production=False)


def selection(shot):
    return Selection(shot["asset"], shot["version"], shot["source"], shot["mapping"],
                     Frames(tuple(map(tuple, shot["frames"]))))


class VisualA:
    """Short-lived trusted executor. No serialized decisions accepted as input."""

    def __init__(self, scope, raw, readings, current, *, limit=12000):
        _, facts, _ = observations(scope, raw)
        require(facts["schema"] == "display-observations.1" and not facts["pairs"]
                and callable(current) and current() is True, "visual_source")
        require(type(limit) is int and 0 < limit <= 12000, "review_budget")
        self.scope = fingerprint(scope)
        self.raw = sha(raw)
        self.current, self.limit = current, limit
        menu = facts["menu"]
        self.assets = MappingProxyType({a["version"]: (a["asset"], a["sha256"], fingerprint(menu[a["version"]]))
                                        for a in scope["pool"]})
        checked = {}
        for row in readings:
            require(type(row) is Reading and row.version in self.assets and row.version not in checked,
                    "visual_source")
            item = menu[row.version]
            require(row.content == item["sha256"] and row.display == item["display"]
                    and type(row.completed) is bool and type(row.derived) is bool, "visual_binding")
            if row.capture is not None:
                token(row.capture, True)
            require(type(row.rasters) is tuple and len(row.rasters) == len(item["pts"])-1
                    and all(token(x, True) for x in row.rasters), "visual_coverage")
            checked[row.version] = row
        self.readings = MappingProxyType(checked)
        self.log = {}
        self.ranges = {}

    def validate(self, scope, raw):
        require(self.current() is True and self.scope == fingerprint(scope)
                and self.raw == sha(raw), "visual_stale")

    def _side(self, side):
        require(type(side) is Selection and self.assets.get(side.version) ==
                (side.asset, side.source, side.mapping), "authorization")
        reading = self.readings.get(side.version)
        require(reading is not None and reading.completed is True, "visual_unknown")
        spans = side.frames.spans
        require(all(hi <= len(reading.rasters) for _, hi in spans), "visual_coverage")
        indices = tuple(n for lo, hi in spans for n in range(lo, hi))
        pixels = tuple(reading.rasters[n] for n in indices)
        identity = (side.version, side.asset, side.source, side.mapping, reading.display,
                    reading.capture, reading.derived, indices, fingerprint(pixels))
        return reading, pixels, identity

    def confirm(self, side):
        require(self.current() is True, "visual_stale")
        self._side(side)

    def compare(self, left, right):
        require(self.current() is True, "visual_stale")
        a, x, one = self._side(left)
        b, y, two = self._side(right)
        # K1 sorts options independently of edit order. Bind both complete sides canonically.
        if (right.version, right.frames.spans) < (left.version, left.frames.spans):
            one, two = two, one
            left, right = right, left
        key = fingerprint(["visual-A/1", self.scope, self.raw, one, two])
        require(key in self.log or len(self.log) < self.limit, "review_budget")
        if a.content == b.content and left.frames.overlaps(right.frames):
            result = Decision(key, "MATCH", "source_overlap", "source_overlap")
        elif a.derived or b.derived or not set(x).isdisjoint(y):
            result = Decision(key, "MATCH", "known_copy_or_equal_raster", "visual_match")
        elif a.version == b.version:
            result = Decision(key, "UNKNOWN", "disjoint_original_frames", None)
        elif a.content == b.content or (a.capture and a.capture == b.capture):
            result = Decision(key, "UNKNOWN", "shared_source", "visual_unknown")
        elif not a.capture or not b.capture:
            result = Decision(key, "UNKNOWN", "capture_unproven", "visual_unknown")
        else:
            result = Decision(key, "UNKNOWN", "distinct_captures_residual_risk", None)
        require(self.current() is True, "visual_stale")
        self.log[key] = result
        self.ranges[key] = [(s.version, s.frames.spans) for s in (left, right)]
        return result


def bind(scope, raw, facts, visual):
    if visual is None:
        return facts
    require(type(visual) is VisualA, "visual_source")
    visual.validate(scope, raw)
    return dict(facts, pairs=visual)
