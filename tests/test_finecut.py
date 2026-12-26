"""Post-compile negative tests deliberately re-seal the tampered body."""
from copy import deepcopy
import unittest

from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, reference, total, unpack
from barlink_studio.cut_review import consume
from barlink_studio.finecut import compile_cut
from cut_fixtures import chain, cover, related, replay, scope


class FineCutTests(unittest.TestCase):
    def setUp(self):
        self.s = scope()
        self.f = cover(replay(self.s))

    def test_sample_clock(self):
        for n, r, count in [(1123680, 48000, 703), (1124160, 48000, 703),
                            (1104000, 48000, 690), (1104001, 48000, 691),
                            (2880000, 48000, 1800), (1014301, 44100, 691)]:
            s = scope(samples=n, rate=r)
            f = replay(s, False)
            for m in f["menu"].values():
                m.update(pts=[5000+100*i for i in range(count+9)])
                m["options"][0]["through"] = count+8
            self.assertEqual(len(chain(s, f)[-1]), count)
        for n in (0, True, -1, 2880001):
            with self.assertRaises(InvalidCut):
                total(n, 48000)

    def test_replay_and_story(self):
        a = chain(self.s, self.f)
        self.assertEqual(a, chain(self.s, self.f))
        plan = unpack(a[1])
        self.f["cues"][1]["action"] = "finish"
        changed = unpack(chain(self.s, self.f)[1])
        for k in ("target", "option"):
            self.assertNotEqual(plan["shots"][1][k], changed["shots"][1][k])
        self.f["cues"][1].update(stage="setup", action="show")
        self.assertEqual(len(unpack(chain(self.s, self.f)[1])["shots"]), 3)

    def test_exact_original_footprint(self):
        s, f = related()
        self.assertEqual(chain(s, f)[-1][60], [["v1", 60]])
        for look in ("mirror", "natural", "crop", "grade"):
            s, f = related(59)
            f["menu"]["v1"]["options"][0]["look"] = look
            p = unpack(compile_cut(s, pack(f))[1])
            self.assertEqual(p["gap"], [60, 120])
            self.assertIn("source_overlap", p["unresolved"])

    def test_transition_and_retiming(self):
        for anchor, lend in ((60, 0), (66, 6)):
            s, f = related(anchor, fade=True)
            _, body, _, timeline = chain(s, f)
            self.assertEqual(unpack(body)["shots"][1]["transition"], lend)
            self.assertEqual(len(timeline[55]), 1+int(lend > 0))
        s, f = related(30)
        f["menu"]["v0"]["options"][0]["speed"] = [1, 2]
        timeline = chain(s, f)[-1]
        self.assertEqual(timeline[0], timeline[1])
        self.assertEqual(timeline[59], [["v0", 29]])
        f["menu"]["v1"]["proxy"] = [29]
        self.assertIn("source_overlap", unpack(compile_cut(s, pack(f))[1])["unresolved"])

    def test_unsafe_evidence(self):
        for change in (dict(status="failed"), dict(judgment="UNKNOWN"), dict(ranges=None),
                       dict(ranges=[[0, 59], [0, 180]]), dict(judgment="MATCH")):
            s, f = related(same=False)
            f["pairs"]["clip000|clip001"].update(change)
            ref, body = compile_cut(s, pack(f))
            with self.assertRaises(InvalidCut):
                consume(s, pack(f), ref, body)

    def test_failed_and_missing(self):
        for raw in (None, b"{}", b'{"a":1,"a":1}', pack(dict(self.f, input="stale"))):
            with self.assertRaises(InvalidCut):
                compile_cut(self.s, raw)
        self.f["menu"]["v1"]["options"][0]["usable"] = False
        self.assertEqual(unpack(chain(self.s, self.f)[1])["shots"][1]["option"], "clip004")

    def test_independent_reader(self):
        s, f = related()
        _, body, verdict, _ = chain(s, f)
        self.assertFalse(verdict["production"])
        for keys, value in [
                (("k1",), "pass"), (("frames",), 119), (("captions", -1, "lines"), ["删句"]),
                (("audio", "samples"), [0, 190000]), (("audio", "reference"), "voice"),
                (("shots", 1, "target"), [59, 120]), (("shots", 0, "frames"), [[0, 59]]),
                (("shots", 0, "asset"), "outside"), (("shots", 1, "speed"), [2, 1]),
                (("context", "execution"), 2), (("destination",), "render")]:
            row = plan = unpack(body)
            for key in keys[:-1]:
                row = row[key]
            row[keys[-1]] = value
            tampered = pack(plan)
            with self.subTest(keys=keys), self.assertRaises(InvalidCut):
                consume(s, pack(f), reference(s, tampered), tampered)

    def test_large_plan_reference(self):
        s = scope(100)
        f = cover(replay(s), [f"clip{i:03d}" for i in range(5)])
        ref, body, _, _ = chain(s, f)
        self.assertGreater(len(body), 4096)
        self.assertLess(len(pack(ref)), 2048)
        for key, value in (("kind", "music"), ("size", 4), ("input", fingerprint("x")),
                           ("producer", "render"), ("sha256", fingerprint("x"))):
            with self.assertRaises(InvalidCut):
                consume(s, pack(f), dict(ref, **{key: value}), body)
        old = deepcopy(ref)
        old["context"]["execution"] += 1
        with self.assertRaises(InvalidCut):
            consume(s, pack(f), old, body)
