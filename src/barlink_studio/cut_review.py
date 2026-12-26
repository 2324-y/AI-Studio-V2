"""Independent K1 and timeline reader. No planner imports or production issuer."""
from dataclasses import asdict, replace

from .business import review_pair
from .visual_a import VisualA, bind
from .contracts import (Execution, Frames, Judgment, Location, Origin, Pair, Selection,
                        TaskContext, VisualEvidence, VisualRequest)
from .cut_contract import (PROFILE, InvalidCut, dereference, fingerprint, number, observations,
                           pack, require, shape, sha, token, TrialSide, VisualTrial, unpack)


def _samples(item, o, lo, hi, lend):
    require(o["anchor"] < len(item["proxy"]) and o["through"] < len(item["pts"]), "mapping_unknown")
    ticks, pts = item["ticks"], item["pts"]
    origin = pts[item["proxy"][o["anchor"]]]
    n, d = o["speed"]
    # Independent linear walk in scaled PTS. Preserve duplicates within one shot.
    cursor, samples = (0 if lend else item["proxy"][o["anchor"]]), []
    for t in range(lo-lend, hi):
        clock = origin*30*d + (t-lo)*ticks*n
        require(pts[0]*30*d <= clock < pts[o["through"]]*30*d, "duration")
        while pts[cursor+1]*30*d <= clock:
            cursor += 1
        samples.append(cursor)
    return origin, samples


def _window(cues, index, rate, focus):
    if not index:
        return 0, 0
    speech = (60*cues[index]["start"]+rate)//(2*rate)
    # The end of a fractional pause cannot move the prior spoken word.
    floor = min(speech, -(-30*cues[index-1]["end"]//rate))
    return max(floor, speech-focus), speech


def _hypothesis(option, start, end, borrow):
    asset, item, opt = option
    _, samples = _samples(item, opt, start, end, borrow)
    frames = Frames(tuple((i, i+1) for i in sorted(set(samples))))
    return opt["id"], Selection(asset["asset"], asset["version"], asset["sha256"],
                                fingerprint(item), frames)


def _reason(key, lend, shot, prev, checked, options, facts, rate, ctx):
    """Test a single stated rejection against the final neighbours, without selecting a menu."""
    i, (lo, hi) = shot["cue"], shot["target"]
    _, item, opt = options[key]
    if not opt["usable"]:
        require(lend == 0, "review")
        return "quality"
    cues = facts["cues"]
    start, speech = _window(cues, i, rate, opt["focus"])
    if opt["anchor"] >= len(item["proxy"]) or opt["through"] >= len(item["pts"]):
        require(not lend or (prev and start-prev["target"][0] >= lend
                             and prev["scene"] != opt["scene"] and cues[i]["stage"] in ("turn", "resolve")),
                "review")
        return "mapping_unknown"
    # Invert the last-sample inequality independently of the compiler's capacity.
    origin = item["pts"][item["proxy"][opt["anchor"]]]
    limit = 30 * opt["speed"][1] * (item["pts"][opt["through"]]-origin)
    step = item["ticks"] * opt["speed"][0]
    if key == shot["option"]:
        start = lo
    elif (hi-1-speech)*step < limit:
        while start < speech and (hi-1-start)*step >= limit:
            start += 1
    require(not lend or (prev and start-prev["target"][0] >= lend
                         and prev["scene"] != opt["scene"] and cues[i]["stage"] in ("turn", "resolve")),
            "review")
    if start >= hi or (prev and start <= prev["target"][0]):
        return "timing_unresolved"
    try:
        trial = _hypothesis(options[key], start, hi, lend)
        prior = checked
        if prev and prev["target"][1] != start:
            adjusted = _hypothesis(options[prev["option"]], prev["target"][0], start, prev["transition"])
            prior = checked[:-1] + [adjusted]
        for other in prior:
            _check_pair(ctx, facts["pairs"], other, trial)
    except InvalidCut as exc:
        return "visual_unknown" if str(exc) == "coverage" else str(exc)
    return None


def _review(log, shot, menu, prev, checked, options, facts, rate, ctx):
    chosen, borrow = shot["option"], shot["transition"]
    i, (lo, hi) = shot["cue"], shot["target"]
    low, high = _window(facts["cues"], i, rate, options[chosen][2]["focus"])
    require(low <= lo <= high, "boundary")
    rows = log["rejected"]
    require(type(rows) is list and len(rows) <= 2*len(menu), "review")
    skipped, seen = [], set()
    for row in rows:
        require(type(row) is list and len(row) == 3, "review")
        key, lend, reason = row
        require(len(skipped) < len(menu) and key == menu[len(skipped)] and number(lend) in (0, 6)
                and (key, lend) not in seen and (key != chosen or (borrow == 0 and lend == 6)),
                "review")
        seen.add((key, lend))
        why = _reason(key, lend, shot, prev, checked, options, facts, rate, ctx)
        if why is None:
            # A documented scene change at a turn can outweigh score. A bare
            # quality label cannot prove that a usable option failed.
            require(reason == "scene_change" and not lend and prev and key != chosen
                    and facts["cues"][i]["stage"] in ("turn", "resolve")
                    and shot["action"] == facts["cues"][i]["action"]
                    and options[key][2]["scene"] == prev["scene"] != shot["scene"], "review")
        else:
            require(reason == why, "review")
        if not lend:
            skipped.append(key)
    require(skipped == menu[:menu.index(chosen)], "review")


def _read_shot(shot, options, lo, hi, prev, cue):
    shape(shot, "option version asset source mapping cue action scene target transition "
                "speed look pts ticks frames")
    key = shot["option"]
    require(isinstance(key, str) and key in options, "authorization")
    a, item, o = options[key]
    require(o["usable"] and o["topic"] == cue["topic"], "quality")
    require(shot["version"] == a["version"] and shot["asset"] == a["asset"]
            and shot["source"] == a["sha256"] and shot["mapping"] == fingerprint(item),
            "authorization")
    require(all(pack(shot[k]) == pack(o[k]) for k in ("scene", "action", "speed", "look")))
    lend = number(shot["transition"])
    require(lend == 0 or (lend == 6 and prev and lo-prev["target"][0] >= lend
                           and prev["scene"] != shot["scene"] and cue["stage"] in ("turn", "resolve")))
    origin, samples = _samples(item, o, lo, hi, lend)
    require(number(shot["ticks"]) == item["ticks"] and number(shot["pts"], -2**53) == origin)
    require(type(shot["frames"]) is list and len(shot["frames"]) <= len(samples))
    spans = Frames(tuple(tuple(p) for p in shot["frames"]))
    require(all(end <= len(item["pts"])-1 for _, end in spans.spans))
    require([i for a0, b in spans.spans for i in range(a0, b)] == sorted(set(samples)), "contribution")
    selection = Selection(shot["asset"], shot["version"], shot["source"], shot["mapping"], spans)
    return selection, samples


def _check_pair(ctx, pairs, left, right):
    (a, x), (b, y) = sorted((left, right), key=lambda item: item[0])
    request = VisualRequest(ctx, x, y, "fixed-v1", "source-pts-v1")
    require(review_pair(request, None).judgment != Judgment.MATCH, "source_overlap")
    if type(pairs) is VisualA:
        result = pairs.compare(x, y)
        require(result.denial is None, result.denial)
        return result.binding
    row = pairs.get(a+"|"+b)
    require(row and row["ranges"], "visual_unknown")
    checked = Pair(*(Frames((tuple(side),)) for side in row["ranges"]))
    matches = Pair(*(Frames((tuple(side),)) for side in row["match"])) if row["match"] else None
    for target, full in ((x.frames, checked.left), (y.frames, checked.right)):
        start, end = full.spans[0]
        require(start <= target.spans[0][0] and end >= target.spans[-1][1], "coverage")
    # Restrict a positive exclusion to the exact request only after proving containment.
    evidence = VisualEvidence(request, fingerprint([a, b, row]), Execution(row["status"]),
                              Judgment(row["judgment"]), "fixed", Origin(row["origin"]),
                              request.ranges, matches, Location.EXACT if matches else Location.ABSENT,
                              request.ranges if row["judgment"] == "DISTINCT" else None, "fixed")
    formal = review_pair(request, evidence)
    require(formal.judgment == Judgment.UNKNOWN and not formal.publishable, "isolation")
    if evidence.status == Execution.SUCCESS and evidence.judgment == Judgment.MATCH:
        if not matches or (x.frames.overlaps(matches.left) and y.frames.overlaps(matches.right)):
            raise InvalidCut("visual_match")
    require(evidence.status == Execution.SUCCESS and evidence.judgment == Judgment.DISTINCT
            and evidence.matches is None and evidence.excluded == request.ranges, "visual_unknown")
    return evidence.evidence_id


def _events(plan, cues, rate):
    pages = iter(plan["captions"])
    for i, cue in enumerate(cues):
        text = cue["text"]
        n = (len(text)+23)//24
        for j in range(n):
            span = [((cue["start"]+(cue["end"]-cue["start"])*k//n)*60+rate)//(2*rate)
                    for k in (j, j+1)]
            part = text[24*j:24*(j+1)]
            expected = dict(target=span, cue=i, lines=[part[:12]]+([part[12:]] if len(part)>12 else []),
                            emphasis=cue["stage"] in ("turn", "climax"))
            require(span[0] < span[1] and pack(next(pages, None)) == pack(expected), "captions")
    require(list(pages) == [], "captions")
    accents = [dict(kind="soft_accent", target=[lo, min(hi, lo+6)])
               for shot in plan["shots"] for lo, hi in [shot["target"]]
               if cues[shot["cue"]]["stage"] in ("turn", "climax")]
    require(pack(plan["effects"]) == pack(accents), "effects")


def consume(scope, raw, ref, body, *, visual=None):
    """Trusted scope and observation bytes come from Core, never from the plan."""
    p = dereference(scope, ref, body)
    _, facts, options = observations(scope, raw)
    shape(p, "schema input context style observation origin fps frames shots review captions "
             "effects audio gap unresolved k1 destination")
    require(p["schema"] == ref["kind"] and p["input"] == fingerprint(scope)
            and pack(p["context"]) == pack(scope["context"]) and p["origin"] == facts["schema"]
            and p["observation"] == fingerprint(facts) and pack(p["style"]) == pack(PROFILE))
    require(p["destination"] == "isolated" and p["k1"] == "pending" and p["gap"] is None
            and p["unresolved"] == ["provider", "layout", "K2"], "unresolved")
    facts = bind(scope, raw, facts, visual)
    voice, cues = scope["voice"], facts["cues"]
    rate, n = voice["rate"], voice["samples"]
    length = number(p["frames"], 1, 1800)
    require(number(p["fps"]) == 30 and (length-1)*rate < n*30 <= length*rate, "duration")
    expected = dict(narration=voice, samples=[0, n], language=facts["language"],
                    transcript=cues, music="intent_only_duck_voice", reference="excluded")
    require(pack(p["audio"]) == pack(expected), "narration")
    ctx = TaskContext(**scope["context"])
    changes = [i for i, cue in enumerate(cues) if i == 0 or any(
        cue[k] != cues[i-1][k] for k in ("topic", "action", "stage"))]
    require(type(p["shots"]) is list and type(p["review"]) is list
            and len(changes) == len(p["shots"]) == len(p["review"]))
    require(all(type(r) is dict and type(r.get("rejected")) is list for r in p["review"])
            and sum(1+len(r["rejected"]) for r in p["review"]) <= 12000, "review")
    timeline = [[] for _ in range(length)]
    checked, proofs, prev, pos = [], [], None, 0
    for i, shot, log in zip(changes, p["shots"], p["review"]):
        cue = cues[i]
        require(type(shot) is dict and number(shot.get("cue")) == i)
        lo, hi = shot["target"]
        require(number(lo) == pos < number(hi) <= length)
        shape(log, "cue menu first rejected chosen")
        menu = sorted((k for k, (_, _, o) in options.items() if o["topic"] == cue["topic"]),
                      key=lambda k: (options[k][2]["action"] != cue["action"], -options[k][2]["quality"], k))
        require(menu and log["menu"] == menu and number(log["cue"]) == i and log["first"] == menu[0]
                and log["chosen"] == shot["option"] and shot["option"] in menu)
        selection, samples = _read_shot(shot, options, lo, hi, prev, cue)
        if visual is not None:
            visual.confirm(selection)
        item = (shot["option"], selection)
        proofs.extend(_check_pair(ctx, facts["pairs"], other, item) for other in checked)
        _review(log, shot, menu, prev, checked, options, facts, rate, ctx)
        checked.append(item)
        for t, frame in enumerate(samples, lo-shot["transition"]):
            timeline[t].append([shot["version"], frame])
        prev, pos = shot, hi
    require(pos == length and all(1 <= len(x) <= 2 for x in timeline))
    _events(p, cues, rate)
    return dict(schema="k1.1", status="isolated_pass", plan=ref["sha256"], frames=length,
                timeline=fingerprint(timeline), pairs=proofs, production=False, k2="pending"), timeline


def ordered_trial(scope, raw, trial):
    """Reconstruct a two-beat display request without importing the planner.

    This is an observation boundary, not an assertion that the candidate won.
    K1 still independently reviews any actual plan and its entire rejection log.
    """
    count, facts, options = observations(scope, raw)
    require(type(trial) is VisualTrial and trial.schema == facts["schema"] == "display-observations.1"
            and trial.state == "missing" and trial.snapshot == scope["snapshot"]
            and trial.observation == sha(raw), "observation_binding")
    cues = facts["cues"]
    require(len(cues) == 2 and any(cues[0][k] != cues[1][k]
                                  for k in ("action", "topic", "stage")), "two_beats")
    sides = trial.left, trial.right
    require(all(type(x) is TrialSide and type(x.cue) is int and type(x.transition) is int
                and x.option in options for x in sides)
            and trial.left.option < trial.right.option
            and sorted(x.cue for x in sides) == [0, 1], "direction")
    lead, incoming = sorted(sides, key=lambda x: x.cue)
    require(trial.candidate == incoming.option, "candidate")
    _, m, o = options[incoming.option]
    require(o["anchor"] < len(m["proxy"]) and o["through"] < len(m["pts"]), "mapping_unknown")
    cut, speech = _window(cues, 1, scope["voice"]["rate"], o["focus"])
    origin = m["pts"][m["proxy"][o["anchor"]]]
    while cut < speech and (count-1-cut)*m["ticks"]*o["speed"][0] >= (
            m["pts"][o["through"]]-origin)*30*o["speed"][1]:
        cut += 1
    require(0 < cut < count and lead.target == (0, cut) and incoming.target == (cut, count),
            "cut_changed")
    require(lead.transition == 0 and (incoming.transition == 0 or (
        incoming.transition == 6 and cut >= 6 and cues[1]["stage"] in ("turn", "resolve")
        and options[lead.option][2]["scene"] != o["scene"])), "transition")
    order = []
    request = trial.request
    require(type(request) is VisualRequest and request.context == TaskContext(**scope["context"])
            and request.algorithm == "unconfigured" and request.preprocessing == "source-pts-v1",
            "request_binding")
    for side, picked in zip(sides, (request.left, request.right)):
        asset, item, opt = options[side.option]
        require(opt["usable"] and opt["topic"] == cues[side.cue]["topic"]
                and side.speed == tuple(opt["speed"]), "selection")
        require((picked.asset, picked.version, picked.source, picked.mapping) ==
                (asset["asset"], asset["version"], asset["sha256"], fingerprint(item)), "mapping")
        _, seq = _samples(item, opt, *side.target, side.transition)
        require(sum(b-a for a, b in picked.frames.spans) == len(set(seq))
                and [i for a, b in picked.frames.spans for i in range(a, b)] == sorted(set(seq)),
                "coverage")
        order.append(tuple(seq))
    require(review_pair(request, None).judgment != Judgment.MATCH, "source_overlap")
    return tuple(order)


class DiagnosticObserver:
    """In-process analysis only. No import of verdicts or positive exclusions.

    The bounded runner owns both callbacks, the pinned scope and live readers.
    No client, plan or saved report can supply a callback or a prior approval.
    """

    def __init__(self, scope, raw, algorithm, preprocessing, current, measure):
        require(algorithm != "unconfigured" and preprocessing and callable(current)
                and callable(measure), "observer")
        self._scope, self._raw = pack(scope), raw
        self._versions = algorithm, preprocessing
        self._current, self._measure = current, measure
        self._seen = {}

    def inspect(self, trial):
        require(self._current() is True, "stale")
        order = ordered_trial(unpack(self._scope), self._raw, trial)
        request = replace(trial.request, algorithm=self._versions[0], preprocessing=self._versions[1])
        binding = fingerprint([asdict(trial), self._versions, order])
        if binding in self._seen:
            return self._seen[binding]
        require(len(self._seen) < 12000, "review_budget")
        a, b = (tuple(sorted(set(seq))) for seq in order)
        require(len(a)*len(b) <= 20000, "pair_budget")
        # The controlled reader reports exactly which off-diagonal cells it visited.
        reading = self._measure(binding, request, order)
        require(self._current() is True, "stale")
        shape(reading, "binding status checked identical signal measurement")
        require(reading["binding"] == binding, "stale_measurement")
        token(reading["measurement"], True)
        require(reading["status"] in tuple(Execution), "status")
        status = Execution(reading["status"])
        cells, hits = reading["checked"], reading["identical"]
        require(type(cells) is frozenset and type(hits) is frozenset and hits <= cells
                and type(reading["signal"]) is bool, "coverage")
        left, right = set(a), set(b)
        require(len(cells) <= len(a)*len(b) and all(
            type(z) is tuple and len(z) == 2 and type(z[0]) is type(z[1]) is int
            and z[0] in left and z[1] in right for z in cells),
                "coverage")
        full = len(cells) == len(a)*len(b)
        ok = status == Execution.SUCCESS
        require(ok or not (hits or reading["signal"]), "contradictory")
        found = ok and (bool(hits) or reading["signal"])
        point = None
        if hits:
            point = Pair(*(Frames(tuple((i, i+1) for i in sorted(set(axis))))
                           for axis in zip(*hits)))
        reason = (status.value if not ok else "positive_signal" if found else
                  "no_exclusion" if full else "incomplete_grid")
        identifier = fingerprint([binding, status.value, sorted(cells), sorted(hits),
                                  reading["measurement"], reading["signal"]])
        evidence = VisualEvidence(
            request, identifier, status, Judgment.MATCH if found else Judgment.UNKNOWN,
            reason, Origin.OBSERVATION, request.ranges if full and ok else None, point,
            Location.PARTIAL if point else Location.ABSENT)
        result = review_pair(request, evidence)
        require(result.judgment == evidence.judgment and not result.publishable, "isolation")
        require(self._current() is True, "stale")
        self._seen[binding] = evidence
        return evidence
