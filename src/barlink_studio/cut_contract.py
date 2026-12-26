"""Closed, canonical messages for isolated FineCut analysis. No paths or bearer grants."""
import hashlib
import json
import re
from dataclasses import dataclass

from .contracts import Frames, Selection, TaskContext, VisualRequest

LIMIT = 8 * 1024 * 1024
PROFILE = dict(name="finecut-isolated-1", canvas=[1080, 1920], grade="natural-product",
               font="yahei-80-white-black-outline", safe=True, rows=2, columns=12)
SPEEDS = [[1, 1], [1, 2], [2, 1]]


class InvalidCut(ValueError):
    pass


def require(value, reason="contract"):
    if not value:
        raise InvalidCut(reason)


def pack(value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode()
    require(len(data) <= LIMIT, "size")
    return data


def unpack(data):
    require(type(data) is bytes and 0 < len(data) <= LIMIT, "size")
    try:
        value = json.loads(data.decode())
        # Duplicate keys, non-finite numbers and noncanonical encodings fail closed.
        require(pack(value) == data)
        return value
    except (ValueError, RecursionError, UnicodeError):
        raise InvalidCut("encoding") from None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(value):
    return sha(pack(value))


def shape(row, keys):
    require(type(row) is dict and set(row) == set(keys.split()))


def number(v, lo=0, hi=2**53):
    require(type(v) is int and lo <= v <= hi)
    return v


def token(value, checksum=False):
    require(type(value) is str and re.fullmatch(
        r"[0-9a-f]{64}" if checksum else r"[\w-]{1,80}", value))
    return value


def total(samples, rate):
    number(rate, 1, 1000000)
    number(samples, 1, rate*60)
    return (samples*30 + rate-1)//rate


def validate(scope):
    shape(scope, "schema context snapshot voice pool")
    require(scope["schema"] == "cut.input.1")
    token(scope["snapshot"], True)
    shape(scope["context"], "account batch output task attempt execution plan allowlist")
    TaskContext(**scope["context"])
    voice = scope["voice"]
    shape(voice, "asset version sha256 samples rate")
    count = total(voice["samples"], voice["rate"])
    pool = scope["pool"]
    require(type(pool) is list and len(pool) <= 100)
    versions, assets = set(), set()
    for x in [voice, *pool]:
        if x is not voice:
            shape(x, "asset version sha256")
        token(x["sha256"], True)
        require(token(x["version"]) not in versions and token(x["asset"]) not in assets)
        assets.add(x["asset"])
        versions.add(x["version"])
    require(fingerprint(pool) == scope["context"]["allowlist"], "authorization")
    return count


def observations(scope, raw):
    count = validate(scope)
    require(raw is not None, "not_ready")
    facts = unpack(raw)
    shape(facts, "schema input language cues menu pairs")
    bound = facts["schema"] == "display-observations.1"
    require((bound or facts["schema"] == "fixed-observations.1") and facts["input"] == fingerprint(scope))
    token(facts["language"])
    cues, menu, pairs = facts["cues"], facts["menu"], facts["pairs"]
    require(type(cues) is list and 1 <= len(cues) <= 100 and type(menu) is dict
            and type(pairs) is dict and len(pairs) <= 20000)
    # This display schema has no trusted provider representation.
    require(not bound or not pairs, "fixture_only")
    previous = 0
    for cue in cues:
        shape(cue, "start end text topic action stage")
        previous = number(cue["end"], number(cue["start"], previous)+1, scope["voice"]["samples"])
        text = cue["text"]
        require(type(text) is str and text.strip() and len(text) <= 240 and text.isprintable())
        token(cue["topic"])
        token(cue["action"])
        require(cue["stage"] in ("setup", "develop", "turn", "climax", "resolve"))
    require(set(menu) == {a["version"] for a in scope["pool"]}, "authorization")
    options = {}
    for a in scope["pool"]:
        item = menu[a["version"]]
        shape(item, "sha256 pts ticks proxy options" + (" display" if bound else ""))
        if bound:
            token(item["display"], True)
        require(item["sha256"] == a["sha256"], "authorization")
        pts, proxy = item["pts"], item["proxy"]
        require(type(pts) is list and type(proxy) is list and type(item["options"]) is list)
        require(len(item["options"]) <= 20 and len(proxy) <= 50000)
        number(item["ticks"], 1)
        if pts:
            require(2 <= len(pts) <= 50001)
            for i, p in enumerate(pts):
                number(p, -2**53 if not i else pts[i-1]+1)
            for i, p in enumerate(proxy):
                number(p, 0 if not i else proxy[i-1]+1, len(pts)-2)
        else:
            require(not proxy)
        for o in item["options"]:
            shape(o, "id topic action scene quality usable anchor through focus speed look")
            for key in ("id", "topic", "action", "scene"):
                token(o[key])
            require(o["id"] not in options and type(o["usable"]) is bool)
            number(o["quality"], 0, 100)
            number(o["focus"], 0, 90)
            number(o["anchor"])
            number(o["through"], 1)
            require(pack(o["speed"]) in tuple(map(pack, SPEEDS)))
            require(o["look"] in ("natural", "crop", "mirror", "grade"))
            options[o["id"]] = (a, item, o)
    for key, p in pairs.items():
        ids = key.split("|")
        require(len(ids) == 2 and ids[0] < ids[1] and all(i in options for i in ids))
        shape(p, "status judgment ranges match origin")
        require(p["origin"] in ("test", "truth"))
        require(p["status"] in ("success", "timeout", "failed", "not_ready")
                and p["judgment"] in ("MATCH", "DISTINCT", "UNKNOWN"))
        for field in ("ranges", "match"):
            if p[field] is None:
                continue
            require(type(p[field]) is list and len(p[field]) == 2)
            for i, span in zip(ids, p[field]):
                require(type(span) is list and len(span) == 2)
                number(span[1], number(span[0])+1, len(options[i][1]["pts"])-1)
    return count, facts, options


def reference(scope, body):
    require(type(body) is bytes and 0 < len(body) <= LIMIT, "size")
    return dict(schema="cut.ref.1", kind="isolated-plan.1", producer="analysis",
                context=scope["context"], input=fingerprint(scope), size=len(body), sha256=sha(body))


def dereference(scope, ref, body):
    require(pack(reference(scope, body)) == pack(ref), "reference")
    return unpack(body)


def assemble_menu(scope, language, cues, sources, *, schema):
    """Build one canonical observation from trusted per-version menus.

    Keep a separate local-ID lookup for provenance. No evidence or file names
    arrive via this port. The caller pins each clock against the frozen source.
    """
    validate(scope)
    require(schema in ("fixed-observations.1", "display-observations.1"))
    require(type(sources) is dict and set(sources) == {a["version"] for a in scope["pool"]},
            "authorization")
    menu, trace = {}, {}
    for asset in scope["pool"]:
        version = asset["version"]
        item = sources[version]
        require(type(item) is dict and item.get("sha256") == asset["sha256"], "authorization")
        candidates = item.get("options")
        require(type(candidates) is list and len(candidates) <= 20)
        local = {}
        for candidate in candidates:
            require(type(candidate) is dict)
            name = token(candidate.get("id"))
            require(name not in local, "duplicate_local")
            local[name] = candidate
        # Sorting only local labels preserves their original tie order. Identical
        # labels in separate versions get independent, deterministic namespaces.
        clock = fingerprint({k: v for k, v in item.items() if k != "options"})
        namespace = fingerprint(asset)[:10]
        options = []
        for ordinal, (name, candidate) in enumerate(sorted(local.items())):
            binding = fingerprint([asset, clock, candidate])
            key = f"w{namespace}_{ordinal:02}_{binding}"
            require(key not in trace, "duplicate_candidate")
            trace[key] = (version, name)
            options.append(dict(candidate, id=key))
        menu[version] = dict(item, options=options)

    raw = pack(dict(schema=schema, input=fingerprint(scope), language=language,
                    cues=cues, menu=menu, pairs={}))
    _, _, index = observations(scope, raw)
    for _, item, opt in index.values():
        require(opt["anchor"] < len(item["proxy"]) and
                item["proxy"][opt["anchor"]] < opt["through"] < len(item["pts"]),
                "mapping_unknown")
    return raw, trace


def attach_fixture_pairs(scope, raw, binding, pairs):
    """Extend only a pinned, numbered fixture. Never relabel real observations."""
    _, facts, _ = observations(scope, raw)
    require(facts["schema"] == "fixed-observations.1", "fixture_only")
    require(sha(raw) == binding, "stale_observation")
    prior = facts["pairs"]
    require(type(pairs) is dict and len(prior) + len(pairs) <= 20000, "pair_budget")
    require(prior.keys().isdisjoint(pairs), "pair_replacement")
    prior.update(pairs)
    result = pack(facts)
    observations(scope, result)
    return result


@dataclass(frozen=True, slots=True)
class TrialSide:
    option: str
    cue: int
    target: tuple[int, int]
    transition: int
    speed: tuple[int, int]

    @property
    def contribution(self):
        return self.target[0] - self.transition, self.target[1]


@dataclass(frozen=True, slots=True)
class VisualTrial:
    """Exact query, never an observation. Compare the whole trial on replan."""
    request: VisualRequest
    left: TrialSide
    right: TrialSide
    candidate: str
    schema: str
    observation: str
    snapshot: str
    state: str

    @property
    def key(self):
        return self.left.option + "|" + self.right.option


def visual_trial(scope, schema, digest, prior, candidate, state):
    """Both the Selection and its timing follow canonical option order."""
    def side(shot):
        timing = TrialSide(shot["option"], shot["cue"], tuple(shot["target"]),
                           shot["transition"], tuple(shot["speed"]))
        frames = Frames(tuple(map(tuple, shot["frames"])))
        selection = Selection(shot["asset"], shot["version"], shot["source"],
                              shot["mapping"], frames)
        return timing, selection

    (a, x), (b, y) = map(side, sorted((prior, candidate), key=lambda s: s["option"]))
    algorithm = "fixed-v1" if schema == "fixed-observations.1" else "unconfigured"
    request = VisualRequest(TaskContext(**scope["context"]), x, y, algorithm, "source-pts-v1")
    return VisualTrial(request, a, b, candidate["option"], schema, digest, scope["snapshot"], state)


@dataclass(frozen=True, slots=True)
class ReviewBatch:
    """An ordered prefix of unresolved variants at the current frontier."""
    gap: tuple[int, int] | None
    reason: str | None
    trials: tuple[VisualTrial, ...]
    truncated: bool

    @property
    def new_keys(self):
        return tuple(dict.fromkeys(t.key for t in self.trials if t.state == "missing"))
