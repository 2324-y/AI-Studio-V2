"""Isolated, unnumbered K2. Own the two I/O ports, independently of the cut renderer.

The source port is a pinned sequential decoder from presentation ordinal zero.
It supplies (measured ordinal, original PTS in stream units, immutable YUV420p).
The sink must be the exclusive encoder stdin. A trace is NOT release authority.
"""
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from fractions import Fraction

from .cut_contract import fingerprint, pack, require, sha, unpack
from .cut_render import pixel_bound, prepare, stream
from .frame_clock import DisplayClock


@dataclass(frozen=True)
class Contribution:
    shot: int
    version: str
    content: str
    index: int
    pts: int
    ticks: int
    weight: int


@dataclass(frozen=True)
class Trace:
    binding: str
    frames: tuple
    raw: tuple
    writes: tuple
    chain: str

    def evidence(self):
        return dict(schema="k2.execution.1", binding=self.binding, chain=self.chain,
                    contributions=[[asdict(p) for p in row] for row in self.frames],
                    raw=self.raw, writes=self.writes, production=False, K2="pending")


def _expected(sheet, body, facts):
    """Reconstruct phase from the shot anchor, including negative pre-roll."""
    rows = [[] for _ in sheet.frames]
    for shot_id, s in enumerate(unpack(body)["shots"]):
        v = s["version"]
        lo, hi = s["target"]
        m = facts["menu"][v]
        times = m["pts"]
        step = Fraction(s["ticks"] * s["speed"][0], 30 * s["speed"][1])
        for slot in range(lo-s["transition"], hi):
            instant = s["pts"] + (slot-lo)*step
            index = bisect_right(times, instant)-1
            require(0 <= slot < len(rows) and 0 <= index < len(times)-1, "clock")
            rows[slot].append((shot_id, v, s["source"], index, times[index], m["ticks"], lo))
    result = []
    for n, row in enumerate(rows):
        require(tuple((r[1], r[3]) for r in row) == sheet.frames[n], "k1_clock")
        incoming = 7+n-row[-1][-1] if len(row) == 2 else 0
        require((len(row) == 1 and not incoming) or
                (len(row) == 2 and 1 <= incoming <= 6), "borrow")
        result.append(tuple(Contribution(*item[:-1], incoming if pos else 7-incoming)
                            for pos, item in enumerate(row)))
    return tuple(result)


def claims(rows, occupied=()):
    """One claim per continuous run of the SAME source exposure in the SAME shot.

    Call only on rows re-derived from K1 and compared in full with the trace.
    The caller keeps the full rows, including holds, independently of claims.
    """
    owners = {}
    first = []
    occupied = frozenset(occupied)
    for slot, row in enumerate(rows):
        require(1 <= len(row) <= 2 and sum(p.weight for p in row) == 7, "coverage")
        for p in row:
            key = p.content, p.index
            require(key not in occupied, "occupied")
            previous = owners.get(key)
            if previous is None:
                first.append([slot, p.version, p.index])
            else:
                at, q = previous
                require(at+1 == slot and (p.shot, p.version, p.pts, p.ticks) ==
                        (q.shot, q.version, q.pts, q.ticks), "source_overlap")
            owners[key] = slot, p
    require(first, "coverage")
    return first


def _binding(inputs, permit, size, overlay):
    return fingerprint(["k2.execution.1", [sha(b) for b in inputs], asdict(permit), size, overlay])


def _extend(chain, n, row, samples, write):
    return fingerprint([chain, n, [asdict(p) for p in row], samples, write])


def reviewed_claims(inputs, permit, current, size, overlay, trace, occupied=(), *, visual=None):
    """Re-run K1 before turning any observation into an occupancy claim."""
    sheet = prepare(*inputs, permit, current, visual=visual)
    want = _expected(sheet, inputs[3], unpack(inputs[1]))
    chain = _binding(inputs, permit, size, overlay)
    require(type(trace) is Trace and trace.binding == chain and trace.frames == want
            and len(trace.raw) == len(trace.writes) == len(want), "execution")
    for n, row in enumerate(want):
        require(len(trace.raw[n]) == len(row) and
                all(type(d) is str and len(d) == 64 for d in (*trace.raw[n], trace.writes[n])),
                "coverage")
        chain = _extend(chain, n, row, trace.raw[n], trace.writes[n])
    require(chain == trace.chain and current(permit) is True, "execution")
    return claims(want, occupied)


def _blend(buffers, row):
    if len(row) == 1:
        return buffers[0]
    left, right = buffers
    # Independent rounding rule for denominator seven, with no half ties.
    a, b = (r.weight for r in row)
    return bytes((a*x+b*y+3)//7 for x, y in zip(left, right, strict=True))


class Feed:
    """Single-use executor. It owns the source observations and the final write.

    A layer adapter must independently reconstruct the complete frame from the
    trusted raster and a frozen layer contract, never from the proposed image.
    """
    def __init__(self, inputs, permit, current, size, source, sink, *,
                 occupied=(), overlay=None, rebuild=None, visual=None):
        self.inputs, self.permit, self.current = inputs, permit, current
        self.size, self.source, self.sink = tuple(size), source, sink
        self.rebuild = rebuild
        require((overlay is None and rebuild is None) or
                (type(overlay) is str and len(overlay) == 64 and callable(rebuild)), "layers")
        self.visual = visual
        self.sheet = prepare(*inputs, permit, current, visual=visual)
        self.menu = unpack(inputs[1])
        self.rows = _expected(self.sheet, inputs[3], self.menu)
        claims(self.rows, occupied)
        self.width = size[0]*size[1]*3//2
        require(pixel_bound(size)+4*self.width+32*1024**2 <= 768*1024**2, "memory")
        self.ranges = {}
        for n, row in enumerate(self.rows):
            for p in row:
                begin = self.ranges.get(p.shot, (p.index,))[0]
                self.ranges[p.shot] = begin, p.index+1
        self.binding = self.chain = _binding(inputs, permit, size, overlay)
        self.active, self.opened, self.failed = {}, 0, False
        self.reads, self.writes, self.actual = [], [], []

    @contextmanager
    def open_range(self, v, digest, size, begin, stop):
        """Observe the decoder cursor before data is returned to the renderer."""
        key = self.opened
        try:
            n = len(self.actual)
            require(not self.failed and n < len(self.rows) and key in self.ranges, "extra_source")
            p = next((p for p in self.rows[n] if p.shot == key), None)
            require(p and (v, digest, tuple(size)) == (p.version, p.content, self.size)
                    and (begin, stop) == self.ranges[key], "source_selection")
            self.opened += 1
            with self.source(v, digest, self.size, stop) as (clock, measured, it):
                require(type(clock) is DisplayClock and clock.version == v
                        and clock.sha256 == measured == digest
                        and clock.matches(self.menu["menu"][v]) and clock.display(*size) == self.size,
                        "source_identity")
                iterator = iter(it)
                self.active[key] = None

                def observed():
                    for i in range(stop):
                        require(self.current(self.permit) is True, "stale")
                        item = next(iterator, None)
                        require(item is not None, "source_short")
                        ordinal, pts, frame = item
                        require(type(ordinal) is int and type(pts) is int
                                and ordinal == i and pts == clock.pts[i], "source_ordinal")
                        require(type(frame) is bytes and len(frame) == self.width, "source_size")
                        if i >= begin:
                            self.active[key] = (v, measured, ordinal, pts*clock.unit.numerator,
                                                clock.unit.denominator, frame)
                            yield ordinal, frame
                    end = object()
                    require(next(iterator, end) is end, "source_tail")

                yield clock, measured, observed()
                require(self.active[key] and self.active[key][2] == stop-1, "source_short")
                del self.active[key]
        except BaseException:
            self.failed = True
            raise

    def emit(self, slot, proposed):
        """The sole writer forwards only independently reconstructed immutable bytes."""
        try:
            require(not self.failed and type(slot) is int and slot == len(self.actual)
                    and slot < len(self.rows), "encoder_order")
            row = self.rows[slot]
            require(tuple(self.active) == tuple(p.shot for p in row), "source_lifetime")
            observed, frames = [], []
            for p in row:
                measured = self.active[p.shot]
                require(measured is not None, "source_missing")
                got = Contribution(p.shot, *measured[:-1], p.weight)
                require(got == p, "source_selection")
                observed.append(got)
                frames.append(measured[-1])
            rebuilt = _blend(frames, observed)
            if self.rebuild is not None:
                rebuilt = self.rebuild(slot, rebuilt, self.size)
            require(type(rebuilt) is bytes and type(proposed) is bytes
                    and rebuilt == proposed and rebuilt, "encoder_pixels")
            require(self.current(self.permit) is True, "stale")
            written = self.sink.write(rebuilt)
            require(type(written) is int and written == len(rebuilt), "short_write")
            samples, digest = tuple(map(sha, frames)), sha(rebuilt)
            self.chain = _extend(self.chain, slot, observed, samples, digest)
            self.actual.append(tuple(observed))
            self.reads.append(samples)
            self.writes.append(digest)
            return written
        except BaseException:
            self.failed = True
            raise

    def finish(self):
        require(not self.failed and not self.active and self.opened == len(self.ranges)
                and tuple(self.actual) == self.rows and self.current(self.permit) is True, "coverage")
        self.failed = True
        return Trace(self.binding, tuple(self.actual), tuple(self.reads), tuple(self.writes), self.chain)

    def render(self):
        stream(*self.inputs, self.permit, self.current, self.open_range, self.emit, self.size,
               visual=self.visual)
        return self.finish()
