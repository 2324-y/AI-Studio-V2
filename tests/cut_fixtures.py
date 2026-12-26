"""Deterministic transcript, action and pair observations. No generated edit decisions."""
from itertools import combinations

from barlink_studio.cut_contract import fingerprint, pack
from barlink_studio.finecut import compile_cut
from barlink_studio.cut_review import consume


def scope(size=5, samples=288000, rate=48000):
    pool = [dict(asset=f"a{i}", version=f"v{i}", sha256=fingerprint(i)) for i in range(size)]
    return dict(schema="cut.input.1", snapshot=fingerprint("snapshot"),
                context=dict(account="owner", batch="batch", task="task", output="film",
                             attempt="attempt", execution=1, plan="film", allowlist=fingerprint(pool)),
                voice=dict(asset="mic", version="original", sha256=fingerprint("voice"),
                           samples=samples, rate=rate), pool=pool)


def replay(s, multi=True):
    n = s["voice"]["samples"]
    def cue(lo, hi, text, stage, action):
        return dict(start=lo*n//60, end=hi*n//60, text=text, stage=stage,
                    topic="recorder", action=action)
    cues = ([cue(0, 12, "原声。", "setup", "show"), cue(18, 27, "原声。", "turn", "rotate"),
             cue(34, 49, "按一下，听听这一段清晰的录音。", "climax", "press"),
             cue(51, 60, "请看最后一步。", "resolve", "finish")] if multi else
            [cue(0, 60, "请看最后一步。", "setup", "show")])
    menu = {}
    for i, a in enumerate(s["pool"]):
        key = f"clip{i:03d}"
        pts = [9000+100*j for j in range(181)]
        action = ("show", "rotate", "press", "finish", "rotate")[i%5]
        option = dict(id=key, topic="recorder", action=action, scene=f"scene{i}",
                      quality=100-i, usable=True, anchor=0, through=180,
                      focus=i%7, speed=[1, 1], look="natural")
        menu[a["version"]] = dict(sha256=a["sha256"], ticks=3000, pts=pts, proxy=[8],
                                  options=[option])
    return dict(schema="fixed-observations.1", input=fingerprint(s), language="zh",
                cues=cues, menu=menu, pairs={})


def cover(f, keys=None):
    choices = {o["id"]: len(m["pts"])-1 for m in f["menu"].values() for o in m["options"]}
    for a, b in combinations(sorted(choices if keys is None else keys), 2):
        f["pairs"][a+"|"+b] = dict(origin="test", judgment="DISTINCT", status="success",
                                   ranges=[[0, choices[a]], [0, choices[b]]], match=None)
    return f


def chain(s, f):
    raw = pack(f)
    ref, body = compile_cut(s, raw)
    verdict, timeline = consume(s, raw, ref, body)
    return ref, body, verdict, timeline


def related(start=60, same=True, fade=False):
    s = scope(2, 192000)
    if same:
        s["pool"][1]["sha256"] = s["pool"][0]["sha256"]
        s["context"]["allowlist"] = fingerprint(s["pool"])
    f = replay(s)
    f["cues"] = f["cues"][:2]
    f["cues"][0]["end"] = 96000
    f["cues"][1].update(start=96000, end=192000, stage="turn" if fade else "develop")
    for i, m in enumerate(f["menu"].values()):
        m["proxy"] = [start*i]
        m["options"][0].update(focus=0)
    return s, cover(f)
