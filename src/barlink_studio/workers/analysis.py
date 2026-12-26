"""Analysis and planning within the authorized input scope."""

from bisect import bisect_right
from dataclasses import dataclass, replace

from ..contracts import WorkerRole

ROLE = WorkerRole.ANALYSIS


def motion_windows(luma, pts, ticks, duration, *, cut_delta):
    """Rank complete windows by temporal activity, not by semantics or similarity.

    One 18x32 byte luma grid per displayed frame. Include the exclusive end
    in pts. Duration is a positive rational (samples, sample rate). A large
    adjacent change splits candidate runs; never extrapolate beyond a run.
    """
    samples, rate = duration
    if not all(type(x) is int and x > 0 for x in (samples, rate)):
        raise ValueError("window_clock")

    def activity():
        last = None
        for plane in luma:
            if type(plane) is not bytes or len(plane) != 18*32:
                raise ValueError("grid")
            yield sum(abs(a-b) for a, b in zip(last, plane)) if last else 0
            last = plane

    frames = (30*samples + rate-1)//rate
    edges, choices, _ = shot_windows(activity(), pts, ticks, frames, cut_delta=cut_delta)
    return edges, choices


def shot_windows(deltas, pts, ticks, frames, *, cut_delta):
    """One shot at 30 fps. Use measured adjacent grid SADs, starting at zero."""
    edges, ranked = _complete_windows(deltas, pts, ticks, frames, cut_delta=cut_delta)
    return edges, sorted(ranked, key=lambda item: (-item[2], item[0]))[:20], len(ranked)


def _complete_windows(deltas, pts, ticks, frames, *, cut_delta):
    if not (2 <= len(pts) <= 50001 and all(type(x) is int for x in pts)
            and all(a < b for a, b in zip(pts, pts[1:]))
            and all(type(x) is int and x > 0 for x in (ticks, frames, cut_delta))
            and cut_delta <= 255):
        raise ValueError("window_clock")
    edges = [0]
    cumulative = [0]
    for i, delta in enumerate(deltas):
        if (i >= len(pts)-1 or type(delta) is not int or not 0 <= delta <= 255*18*32
                or (i == 0 and delta != 0)):
            raise ValueError("grid")
        if delta > cut_delta*18*32:
            edges.append(i)
        cumulative.append(cumulative[-1]+delta)
    if len(cumulative) != len(pts):
        raise ValueError("incomplete")
    edges.append(len(pts)-1)
    ranked = []
    for left, right in zip(edges, edges[1:]):
        stop = left
        for begin in range(left, right):
            stop = max(stop, begin+1)
            while stop <= right and (pts[stop]-pts[begin])*30 < frames*ticks:
                stop += 1
            if stop > right:
                break
            energy = cumulative[stop]-cumulative[begin+1]
            mean = energy*1000//(18*32*max(1, stop-begin-1))
            ranked.append((begin, stop, mean))
    return edges[1:-1], ranked


# Explicit analysis only. The trusted caller supplies decoded luma in display order.
QUALITY_VERSION = "window-y144.1"
QUALITY_PARAMETERS = (144, 256, 32, 40, 35, 25, 3)


@dataclass(frozen=True)
class WindowSource:
    version: str
    digest: str
    grant: str
    display: str
    pts: tuple[int, ...]  # authorized display clock including exclusive sentinel
    ticks: int
    usable: bool
    authorized: bool


def _display_indices(q, item):
    start = q.pts[item.begin]
    return tuple(bisect_right(q.pts, start+i*q.ticks//30)-1 for i in range(item.frames))

@dataclass(frozen=True)
class Reading:
    clarity: int
    light: int
    noise: int
    flat: int
    reversal: int


@dataclass(frozen=True)
class Rated:
    begin: int
    stop: int
    frames: int
    activity: int
    clarity: int
    light: int
    stability: int
    dropout: bool
    quality: int


@dataclass(frozen=True)
class Assessment:
    source: WindowSource
    cut_delta: int
    status: str
    readings: tuple
    deltas: tuple
    edges: tuple
    complete: int
    ranked: tuple
    algorithm: str = QUALITY_VERSION

    def shortlist(self):
        return self.ranked[:20]

    def indices(self, item):
        """Map only this candidate's original, normal-speed, unborrowed clock."""
        if item not in self.shortlist() or self.algorithm != QUALITY_VERSION:
            raise ValueError("coverage")
        return _display_indices(self.source, item)

    def check(self, item, current, indices, *, speed, borrow, cut_delta):
        if (current != self.source or borrow != 0 or speed != (1, 1)
                or cut_delta != self.cut_delta or self.indices(item) != tuple(indices)):
            raise ValueError("coverage")

    def menu(self, current, *, topic, action, scene):
        """One source budget shared across all demands. Only emit legacy option fields."""
        if self.status != "measured" or current != self.source or self.algorithm != QUALITY_VERSION:
            raise ValueError("unavailable")
        chosen = self.shortlist()
        proxy = sorted({x.begin for x in chosen})
        options = [dict(id=f"q{i:02}", topic=topic, action=action, scene=scene,
                        quality=x.quality, usable=current.usable, anchor=proxy.index(x.begin),
                        through=x.stop, focus=0, speed=[1, 1], look="natural")
                   for i, x in enumerate(chosen)]
        return dict(sha256=current.digest, pts=list(current.pts), ticks=current.ticks,
                    display=current.display, proxy=proxy, options=options)


def _read_luma(plane, reversal):
    if not isinstance(plane, bytes) or len(plane) != 144*256:
        raise ValueError("plane")
    # Sample both directions at the same 4-pixel lattice. A narrow edge with
    # consistent slopes counts. Penalize high frequency sign changes separately.
    hist = [0]*256
    edges = [0]*65
    noisy = 0
    for y in range(2, 255, 4):
        for p in range(y*144+2, (y+1)*144-1, 4):
            b = plane[p]
            hist[b] += 1
            for step in (1, 144):
                a, c = plane[p-step], plane[p+step]
                left, right = b-a, c-b
                if left*right < 0 and min(abs(left), abs(right)) >= 10:
                    noisy += 1
                edges[min(64, abs(a-c))] += 1
    # Top 1/16 of spatial contrasts, capped to avoid rewarding extreme edges.
    n = sum(hist)
    count = n//8
    left = count
    strength = 0
    for value in range(64, 0, -1):
        take = min(left, edges[value])
        strength += value*take
        left -= take
    noise = noisy*1000//(2*n)
    clarity = max(0, min(100, strength*100//(count*42)) - min(100, 2*noise))
    dark, bright = sum(hist[:27]), sum(hist[229:])
    flat = -1 if dark*100 >= 98*n else int(bright*100 >= 98*n)
    # Do not treat a white desk surrounding a dark subject as a whiteout.
    light = 100-min(100, max(0, max(dark, bright)*1000//n-790)*100//180)
    return Reading(clarity, light, noise, flat, reversal)


def _rate(readings, begin, stop, target, activity):
    run = readings[begin:stop]
    def robust(values):
        # A short poor stretch must remain visible in the window score.
        return (3*sum(values)//len(values)+min(values)+2)//4

    clarity = robust([r.clarity for r in run])
    light = robust([r.light for r in run])
    stability = robust([max(0, 100-r.reversal) for r in run[2:]])
    dropout = any(a.flat and a.flat == b.flat == c.flat for a, b, c in zip(run, run[1:], run[2:]))
    if dropout:
        light = 0
    score = (40*clarity + 35*light + 25*stability + 50)//100
    return Rated(begin, stop, target, activity, clarity, light, stability, dropout, score)


def quality_windows(source, samples, demands, *, cut_delta, limit):
    """Consume (display index, 18x32 Y, 144x256 Y) once per eligible display frame.

    A source clock is already clipped to its authorized, display-safe interval.
    The executor owns the identity lock and hard deadline. Do not translate an
    interrupted measurement into a feasible menu or a lack of usable footage.
    """
    pts, ticks = source.pts, source.ticks
    if (not isinstance(pts, tuple) or not 2 <= len(pts) <= 50001
            or not all(type(x) is int for x in pts) or any(a >= b for a, b in zip(pts, pts[1:]))
            or type(ticks) is not int or ticks <= 0
            or type(cut_delta) is not int or not 1 <= cut_delta <= 255
            or type(limit) is not int or limit < 0
            or not all(type(x) is str and x for x in
                       (source.version, source.digest, source.grant, source.display))):
        raise ValueError("binding")
    requests = tuple(demands)
    if not 1 <= len(requests) <= 20 or not all(type(f) is int and 1 <= f <= 1800 for f in requests):
        raise ValueError("demand")
    demands = sorted(set(requests))
    readings, deltas = [], []

    def result(status, edges=(), count=0, ranked=()):
        return Assessment(source, cut_delta, status, tuple(readings), tuple(deltas),
                          tuple(edges), count, tuple(ranked))

    if source.authorized is not True:
        return result("unauthorized")
    if source.usable is not True:
        return result("unusable")
    if limit < len(pts)-1:
        return result("budget")
    previous = older = None
    try:
        for i, (index, grid, plane) in enumerate(samples):
            if type(index) is not int or index != i or i >= len(pts)-1:
                return result("missing_frame")
            if type(grid) is not bytes or len(grid) != 576:
                return result("measurement_failed")
            delta = sum(abs(a-b) for a, b in zip(previous, grid)) if previous else 0
            # Temporal reversal relative to both neighbours, in mean grid Y.
            # A monotone change contributes zero even during a gradual push-in.
            reverse = 0
            if older:
                reverse = sum(max(0, b-max(a, c), min(a, c)-b)
                              for a, b, c in zip(older, previous, grid))
            readings.append(_read_luma(plane, min(100, reverse*12//576)))
            deltas.append(delta)
            older, previous = previous, grid
    except (TimeoutError, PermissionError):
        raise
    except (OSError, ValueError, TypeError):
        return result("measurement_failed")
    if len(readings) != len(pts)-1:
        return result("missing_frame")
    rated = []
    count = 0
    cost = 0
    for frames in demands:
        edges, choices = _complete_windows(deltas, pts, ticks, frames, cut_delta=cut_delta)
        count += len(choices)
        for begin, stop, activity in choices:
            if stop-begin < 3:
                continue
            cost += stop-begin
            if cost > 2_000_000:
                return result("budget", edges, count)
            rated.append(_rate(readings, begin, stop, frames, activity))
    if not count:
        return result("no_complete_window", edges)
    if len(rated) != count:
        return result("insufficient_samples", edges, count)
    ranked = sorted(rated, key=lambda x: (-x.quality, x.begin, x.stop, x.frames))
    return result("measured", edges, count, ranked)

# Explicit single-shot preferences. These observations never certify product semantics.
MOTION_VERSION = "local-hold.1"


@dataclass(frozen=True)
class Change:
    center: int   # hundredths of a grid Y unit, after common brightness correction
    rim: int
    shift: int    # absolute common brightness change
    area: int     # permille of central cells changing by at least 6


def _change(previous, grid):
    if previous is None:
        return Change(0, 0, 0, 0)
    delta = [b-a for a, b in zip(previous, grid)]
    offset = sorted(delta)[288]
    inside = outside = active = 0
    for i, d in enumerate(delta):
        value = abs(d-offset)
        if 7 <= i//18 < 25 and 4 <= i%18 < 14:
            inside += value
            active += value >= 6
        else:
            outside += value
    return Change(inside*100//180, outside*100//396, abs(offset), active*1000//180)


@dataclass(frozen=True)
class ActionFact:
    """Trusted, externally scoped assertion. No inference from the optical trace."""
    source: WindowSource
    topic: str
    action: str
    origin: str
    start: int
    result: int
    stop: int

    def covers(self, indices):
        return {self.start, self.result-1, self.result, self.stop-1}.issubset(indices)


@dataclass(frozen=True)
class Motion:
    local: int
    sustained: int
    last: int
    hold: int
    still: int
    repeated: int
    global_steps: int
    flashes: int
    reversals: int
    kind: str


def _motion(q, changes, shot, indices):
    last = -1
    quiet = local = peak = run = repeated = broad = flashes = shake = 0
    tail = 0
    for i, (a, b) in enumerate(zip(indices, indices[1:]), 1):
        if b == a:
            repeated += 1
            continue
        x = changes[b]
        flash = x.shift >= 7
        jerk = a > shot.begin and q.readings[b].reversal >= 25
        flashes += flash
        shake += jerk
        wide = x.rim >= 130 and 4*x.center <= 5*x.rim
        broad += wide
        moving = (not (flash or wide or jerk) and x.center >= 110
                  and 4*x.center >= 5*x.rim and x.area >= 20)
        calm = not (flash or jerk) and max(x.center, x.rim) < 110
        quiet += calm
        if moving:
            run = run+1 if i-last <= 3 else 1
            local += 1
            peak = max(peak, run)
            last = i
            tail = 0
        elif last >= 0 and calm:
            tail += 1
    n = shot.frames
    kind = "unresolved"
    if (n >= 6 and repeated*2 < n and not shot.dropout and not flashes
            and shake*10 < n and broad*2 < n):
        if (local*8 >= n and peak >= 3 and n <= 3*last and last*10 <= 9*n
                and tail*10 >= n and tail*4 >= 3*(n-1-last)):
            kind = "local_hold"
        elif 5*quiet >= 4*(n-1) and 12*local <= n:
            kind = "steady"
    return Motion(local, peak, last, tail, quiet, repeated, broad, flashes, shake, kind)


def _with_backups(ranked, labels, source, original):
    """Keep the original representatives, trading only jointly redundant reserves."""
    if not original:
        return original
    keep = original.copy()
    leaders = {}
    for i in sorted(original):
        leaders.setdefault(ranked[i].frames, i)
    # All indices are in the original deterministic technical order.
    mapped = {i: frozenset(_display_indices(source, ranked[i])) for i in original}
    protected = set()
    missing = []
    for frames, leader in sorted(leaders.items()):
        for label in ("local_hold", "steady"):
            group = [i for i in sorted(original)
                     if ranked[i].frames == frames and labels[i] == label]
            if not group:
                continue
            first = group[0]
            protected.add(first)
            head = ranked[first]
            floor = ranked[leader].quality - 15
            if head.dropout or head.quality < floor:
                continue

            def suitable(i):
                r = ranked[i]
                return (i > first and r.frames == frames and labels[i] == label
                        and not r.dropout and r.quality >= floor
                        and (r.stop <= head.begin or head.stop <= r.begin)
                        and mapped[first].isdisjoint(
                            mapped[i] if i in mapped else _display_indices(source, r)))

            existing = next((i for i in group if suitable(i)), None)
            if existing is not None:
                protected.add(existing)
            else:
                backup = next((i for i in range(first + 1, len(ranked)) if suitable(i)), None)
                if backup is not None:
                    missing.append((label, backup))

    def redundant(i):
        # Recheck after each removal. Never rely on new seats to mask lost coverage.
        others = [j for j in original if j != i and j in keep]
        cursor = ranked[i].begin
        for j in sorted(others, key=lambda j: ranked[j].begin):
            if ranked[j].begin <= cursor:
                cursor = max(cursor, ranked[j].stop)
        return (cursor >= ranked[i].stop
                and mapped[i].issubset(set().union(*(mapped[j] for j in others))))

    added = set()
    for label, backup in missing:
        if label in added:
            continue
        if len(keep) >= 20:
            seat = next((i for i in sorted(keep, reverse=True)
                         if keep[i] == "reserve" and i not in protected and redundant(i)), None)
            if seat is None:
                break
            del keep[seat]
        keep[backup] = "backup"
        added.add(label)
    return keep


def _representatives(ranked, labels, source):
    # Preserve a technical leader for every demand before allocating extra places.
    chosen = {}
    leaders = {}
    for i, row in enumerate(ranked):
        leaders.setdefault(row.frames, i)
    for i in leaders.values():
        chosen[i] = "quality"
    eligible = [i for i, row in enumerate(ranked)
                if not row.dropout and row.quality+15 >= ranked[leaders[row.frames]].quality]
    for label in ("fact", "local_hold", "steady"):
        for target in leaders:
            best = next((i for i in eligible if labels[i] == label
                         and ranked[i].frames == target), None)
            if best is not None and len(chosen) < 20:
                chosen.setdefault(best, label)
    if eligible and len(chosen) < 20:
        chosen.setdefault(max(eligible, key=lambda i: ranked[i].activity), "activity")
    for reason in ("disjoint", "spread", "reserve"):
        for i in eligible:
            if len(chosen) == 20:
                return chosen
            row = ranked[i]
            if i in chosen:
                continue
            if reason == "disjoint" and any(row.begin < ranked[k].stop and
                                            ranked[k].begin < row.stop for k in chosen):
                continue
            if reason == "spread" and any(
                90*abs(source.pts[row.begin]-source.pts[ranked[k].begin])
                < source.ticks*min(row.frames, ranked[k].frames) for k in chosen
            ):
                continue
            chosen[i] = reason
    return chosen


@dataclass(frozen=True)
class PurposePool:
    quality: Assessment
    changes: tuple
    motions: tuple
    labels: tuple
    retained: tuple  # (index in the full quality order, reason)
    topic: str
    fact: ActionFact | None
    version: str = MOTION_VERSION

    def selection(self):
        return replace(self.quality, ranked=tuple(self.quality.ranked[i] for i, _ in self.retained))

    def menu(self, current, *, scene, frames, purpose, require_action=None, occupied=()):
        """Return the canonical source options, requested action token and evidence status."""
        if self.version != MOTION_VERSION or purpose not in ("operate", "display", "neutral"):
            raise ValueError("purpose")
        chosen = self.selection()
        item = chosen.menu(current, topic=self.topic, action="observe", scene=scene)
        if type(frames) is not int or frames not in {r.frames for r in chosen.ranked}:
            raise ValueError("demand")
        if require_action is not None:
            if (not self.fact or self.fact.action != require_action or purpose != "operate"
                    or self.fact.source != current or self.fact.topic != self.topic):
                raise ValueError("action_unknown")
            request = require_action
        else:
            request = dict(operate="local_hold", display="steady", neutral="observe")[purpose]
        blocked = frozenset(occupied)
        matched = False
        for option, row, (i, _) in zip(item["options"], chosen.ranked, self.retained, strict=True):
            indices = chosen.indices(row)
            hit = self.fact is not None and self.fact.covers(indices)
            option["action"] = self.fact.action if hit else self.motions[i].kind
            option["usable"] = (current.usable and row.frames == frames and blocked.isdisjoint(indices)
                                and (require_action is None or hit))
            matched |= option["usable"] and option["action"] == request
        if not any(o["usable"] for o in item["options"]):
            raise ValueError("action_unknown" if require_action is not None else "pool_exhausted")
        if require_action is not None:
            return item, request, self.fact.origin
        return item, request, ("neutral" if purpose == "neutral" else
                               "observed" if matched else "technical_fallback")


def purpose_windows(source, samples, demands, *, topic, cut_delta, limit, fact=None):
    """Opt-in, single source, all demands in one pass. Caller supplies trusted topic."""
    if not isinstance(topic, str) or not topic:
        raise ValueError("topic")
    if fact is not None:
        if (not isinstance(fact, ActionFact) or fact.origin != "scoped_observation"
                or fact.source != source or fact.topic != topic or not fact.action
                or fact.action in ("local_hold", "steady", "observe", "unresolved")
                or any(type(i) is not int for i in (fact.start, fact.result, fact.stop))
                or not 0 <= fact.start < fact.result < fact.stop < len(source.pts)):
            raise ValueError("fact")
    changes = []

    def watched():
        previous = None
        for index, grid, plane in samples:
            yield index, grid, plane
            changes.append(_change(previous, grid))
            previous = grid

    q = quality_windows(source, watched(), demands, cut_delta=cut_delta, limit=limit)
    metrics, labels = [], []
    cost = 0
    for row in q.ranked:
        cost += row.frames
        if cost > 2_000_000:
            q = replace(q, status="budget", ranked=())
            metrics, labels = [], []
            break
        indices = _display_indices(source, row)
        motion = _motion(q, changes, row, indices)
        metrics.append(motion)
        labels.append("fact" if fact and fact.covers(indices) else motion.kind)
    keep = _representatives(q.ranked, labels, source)
    keep = _with_backups(q.ranked, labels, source, keep)
    return PurposePool(q, tuple(changes), tuple(metrics), tuple(labels),
                       tuple(sorted(keep.items())), topic, fact)
