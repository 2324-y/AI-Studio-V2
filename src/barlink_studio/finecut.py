"""Analysis only. Use supplied, version-bound observations. No provider fallback."""
from bisect import bisect_right
from dataclasses import asdict

from .visual_a import VisualA, bind, selection
from .cut_contract import (LIMIT, PROFILE, InvalidCut, ReviewBatch, fingerprint,
                           observations, pack, reference, sha, visual_trial)

MAX_REVIEWS = 12000


def menu_for(options, beat):
    """Prefer action continuity and factual relevance before aesthetic score."""
    def rank(key):
        option = options[key][2]
        return (option["action"] != beat["action"], -option["quality"], key)
    return sorted((key for key, (_, _, o) in options.items() if o["topic"] == beat["topic"]),
                  key=rank)


def beats_for(facts, options):
    beats = []
    for index, cue in enumerate(facts["cues"]):
        if index and all(cue[k] == beats[-1][1][k] for k in ("topic", "action", "stage")):
            continue
        beats.append((index, cue, menu_for(options, cue)))
    return beats


def _cut(cues, index, option, rate, end):
    if not index:
        return 0
    _, item, o = option
    speech = (cues[index]["start"]*30 + rate//2)//rate
    prior = min(speech, (cues[index-1]["end"]*30 + rate-1)//rate)
    earliest = max(prior, speech-o["focus"])
    # Reduce anticipation only as far as necessary to fit the available frames.
    if o["anchor"] < len(item["proxy"]) and o["through"] < len(item["pts"]):
        delta = item["pts"][o["through"]] - item["pts"][item["proxy"][o["anchor"]]]
        step = item["ticks"]*o["speed"][0]
        capacity = (delta*30*o["speed"][1] + step-1)//step
        if end-capacity <= speech:
            earliest = max(earliest, end-capacity)
    return earliest


def spans(frames):
    groups = []
    for frame in sorted(set(frames)):
        if groups and groups[-1][1] == frame:
            groups[-1][1] += 1
        else:
            groups.append([frame, frame+1])
    return groups


def propose(option, start, end, borrow, cue):
    a, item, o = option
    if not o["usable"]:
        raise InvalidCut("quality")
    if o["anchor"] >= len(item["proxy"]) or o["through"] >= len(item["pts"]):
        raise InvalidCut("mapping_unknown")
    pts = item["pts"]
    anchor = item["proxy"][o["anchor"]]
    num, den = o["speed"]
    step = num*item["ticks"]
    frames = []
    for t in range(-borrow, end-start):
        position = pts[anchor] + (t*step)//(den*30)
        frame = bisect_right(pts, position)-1
        if frame < 0 or frame >= o["through"]:
            raise InvalidCut("duration")
        frames.append(frame)
    return dict(option=o["id"], version=a["version"], asset=a["asset"], source=a["sha256"],
                mapping=fingerprint(item), cue=cue, action=o["action"], scene=o["scene"],
                target=[start, end], transition=borrow, speed=o["speed"], look=o["look"],
                pts=pts[anchor], ticks=item["ticks"], frames=spans(frames))


def _covers(pair, x, y):
    return pair["ranges"] and all(
        lo <= a and b <= hi
        for shot, (lo, hi) in zip((x, y), pair["ranges"]) for a, b in shot["frames"])


def conflict(facts, left, right):
    if left["source"] == right["source"] and any(
            a < d and c < b for a, b in left["frames"] for c, d in right["frames"]):
        return "source_overlap"
    if type(facts["pairs"]) is VisualA:
        return facts["pairs"].compare(selection(left), selection(right)).denial
    x, y = sorted((left, right), key=lambda s: s["option"])
    pair = facts["pairs"].get(x["option"]+"|"+y["option"])
    if not pair or pair["status"] != "success" or not _covers(pair, x, y):
        return "visual_unknown"
    if pair["judgment"] == "MATCH":
        if pair["match"] and not all(any(a < hi and b > lo for a, b in shot["frames"])
                                     for shot, (lo, hi) in zip((x, y), pair["match"])):
            return "visual_unknown"
        return "visual_match"
    if pair["judgment"] != "DISTINCT" or pair["match"]:
        return "visual_unknown"
    return None


def _trial(options, facts, shots, key, lo, hi, borrow, index, pending):
    shot = propose(options[key], lo, hi, borrow, index)
    if type(facts["pairs"]) is VisualA:
        facts["pairs"].confirm(selection(shot))
    # Rejected options are evaluated on their own cut, not a stale neighbour.
    prefix = shots
    if shots and shots[-1]["target"][1] != lo:
        prev = shots[-1]
        tail = propose(options[prev["option"]], prev["target"][0], lo,
                       prev["transition"], prev["cue"])
        prefix = shots[:-1] + [tail]
    for existing in prefix:
        reason = conflict(facts, existing, shot)
        if reason:
            if pending is not None and reason == "visual_unknown":
                pending.add(existing, shot)
            raise InvalidCut(reason)
    return shot


def arrange(facts, options, count, rate, *, pending=None):
    beats = beats_for(facts, options)
    cues = facts["cues"]
    # Only provisional right edges. A replacement invalidates the preceding
    # shot, including all of its attempts and the outgoing transition.
    cuts = [count]*(len(beats)+1)
    for pos in reversed(range(len(beats))):
        index, cue, candidates = beats[pos]
        first = next((options[k] for k in candidates if options[k][2]["usable"]), None)
        cuts[pos] = (_cut(cues, index, first, rate, cuts[pos+1]) if first else
                     (cue["start"]*30 + rate//2)//rate if index else 0)
    shots, trace = [], []
    left = MAX_REVIEWS
    while len(shots) < len(beats):
        if pending is not None:
            pending.reset()
        pos = len(shots)
        index, cue, candidates = beats[pos]
        hi = cuts[pos+1]
        if not candidates:
            return shots, trace, "authorization" if not options else "semantic_gap"
        review = dict(cue=index, menu=candidates, first=candidates[0], rejected=[], chosen=None)
        trace.append(review)
        previous = shots[-1] if shots else None
        for key in candidates:
            o = options[key][2]
            lo = _cut(cues, index, options[key], rate, hi)
            fade = (o["usable"] and previous and previous["scene"] != o["scene"]
                    and cue["stage"] in ("turn", "resolve") and lo-previous["target"][0] >= 6)
            for borrow in ([6, 0] if fade else [0]):
                if left == 0:
                    return shots, trace, "review_budget"
                left -= 1
                try:
                    if not o["usable"]:
                        raise InvalidCut("quality")
                    if hi <= lo or (previous and previous["target"][0] >= lo):
                        raise InvalidCut("timing_unresolved")
                    shot = _trial(options, facts, shots, key, lo, hi, borrow, index, pending)
                except InvalidCut as exc:
                    review["rejected"].append([key, borrow, str(exc)])
                else:
                    review["chosen"] = key
                    if lo != cuts[pos]:
                        cuts[pos] = lo
                        del shots[pos-1:]
                        del trace[pos-1:]
                    else:
                        shots.append(shot)
                    break
            if review["chosen"]:
                break
        else:
            failures = {reason for _, _, reason in review["rejected"]}
            for reason in ("mapping_unknown", "visual_unknown", "visual_match", "duration",
                           "source_overlap", "timing_unresolved", "quality"):
                if reason in failures:
                    return shots, trace, reason
    return shots, trace, None


def editorial(cues, shots, rate, count):
    pages, events = [], []
    for i, cue in enumerate(cues):
        text = cue["text"]
        # Split by readable lines, retain every original character.
        parts = [text[a:a+24] for a in range(0, len(text), 24)]
        start, end = cue["start"], cue["end"]
        edges = [min(count, ((start + (end-start)*j//len(parts))*30 + rate//2)//rate)
                 for j in range(len(parts)+1)]
        for j, part in enumerate(parts):
            if edges[j] >= edges[j+1]:
                raise InvalidCut("caption_timing")
            pages.append(dict(cue=i, lines=[part[k:k+12] for k in range(0, len(part), 12)],
                              target=edges[j:j+2], emphasis=cue["stage"] in ("turn", "climax")))
    for shot in shots:
        lo, hi = shot["target"]
        if cues[shot["cue"]]["stage"] in ("turn", "climax"):
            events.append(dict(kind="soft_accent", target=[lo, min(lo+6, hi)]))
    return pages, events


def compile_cut(scope, response, *, visual=None):
    count, facts, options = observations(scope, response)
    voice = scope["voice"]
    trusted = bind(scope, response, facts, visual)
    shots, trace, failure = arrange(trusted, options, count, voice["rate"])
    pages, accents = editorial(facts["cues"], shots, voice["rate"], count)
    plan = dict(schema="isolated-plan.1", input=fingerprint(scope), context=scope["context"],
                style=PROFILE, observation=fingerprint(facts), origin=facts["schema"],
                fps=30, frames=count, shots=shots, review=trace, captions=pages, effects=accents,
                audio=dict(narration=voice, samples=[0, voice["samples"]], language=facts["language"],
                           transcript=facts["cues"], music="intent_only_duck_voice",
                           reference="excluded"),
                gap=[shots[-1]["target"][1] if shots else 0, count] if failure else None,
                unresolved=([failure] if failure else []) + ["provider", "layout", "K2"],
                k1="blocked" if failure else "pending", destination="isolated")
    body = pack(plan)
    return reference(scope, body), body


def visual_workset(scope, raw, *, limit):
    """List missing direct pairs encountered by this bounded planning pass.

    Advisory keys only, never a judgment. A provider still has to bind the
    actual checked spans on both sides. An empty result does not grant K1.
    """
    if type(limit) is not int or not 1 <= limit <= 20000:
        raise InvalidCut("pair_budget")
    count, facts, options = observations(scope, raw)
    shots, trace, _ = arrange(facts, options, count, scope["voice"]["rate"])
    known = facts["pairs"]
    budget = min(limit, 20000-len(known))
    needed = {}
    for i, review in enumerate(trace):
        for candidate, _, reason in review["rejected"]:
            if reason != "visual_unknown":
                continue
            for shot in shots[:i]:
                left, right = sorted((shot["option"], candidate))
                key = left+"|"+right
                if left == right or key in known or key in needed:
                    continue
                if len(needed) == budget:
                    return list(needed), True
                needed[key] = None
    return list(needed), False


class _Pending:
    """Discard superseded trials whenever a beat is accepted or recut."""
    def __init__(self, scope, raw, facts, limit):
        self.scope, self.digest = scope, sha(raw)
        self.schema, self.pairs = facts["schema"], facts["pairs"]
        self.limit = limit
        self.reset()

    def reset(self):
        self.rows = []
        self.keys = set()
        self.truncated = False
        self.remaining = LIMIT - 4096  # leave room for batch metadata

    def add(self, prior, candidate):
        if self.truncated or len(self.rows) == self.limit:
            self.truncated = True
            return
        x, y = sorted((prior, candidate), key=lambda s: s["option"])
        key = x["option"] + "|" + y["option"]
        row = self.pairs.get(key)
        if row is None:
            if key not in self.keys and len(self.keys) + len(self.pairs) >= 20000:
                self.truncated = True
                return
            self.keys.add(key)
            state = "missing"
        elif row["status"] != "success":
            state = row["status"]
        elif not _covers(row, x, y):
            state = "insufficient"
        elif row["judgment"] == "MATCH":
            state = "match_outside"
        else:
            state = "unknown" if row["judgment"] == "UNKNOWN" else "contradictory"
        trial = visual_trial(self.scope, self.schema, self.digest, prior, candidate, state)
        self.remaining -= len(pack(asdict(trial))) + 1
        if self.remaining < 0:
            self.truncated = True
            return
        self.rows.append(trial)


def visual_requests(scope, raw, *, limit):
    """Inspect the first unresolved beat. Limit counts trials, not distinct keys.

    Only the first blocking relation of each trial is requested. Replan after
    new evidence. Missing keys, inconclusive rows and a gap are separate facts.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_REVIEWS:
        raise InvalidCut("review_budget")
    count, facts, options = observations(scope, raw)
    pending = _Pending(scope, raw, facts, limit)
    shots, _, failure = arrange(facts, options, count, scope["voice"]["rate"], pending=pending)
    if not failure:
        return ReviewBatch(None, None, (), False)
    start = shots[-1]["target"][1] if shots else 0
    return ReviewBatch((start, count), failure, tuple(pending.rows), pending.truncated)
