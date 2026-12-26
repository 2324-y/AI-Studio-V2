"""Opt-in display quality, no actual files, model or service."""
from dataclasses import replace
from unittest import TestCase

from barlink_studio.workers import analysis
from barlink_studio.cut_contract import InvalidCut, assemble_menu, fingerprint, pack, unpack
from barlink_studio.finecut import compile_cut
from barlink_studio.cut_review import consume
from cut_fixtures import replay, scope


def asset(n):
    return analysis.WindowSource("v0", fingerprint(0), fingerprint("scope"),
                                 fingerprint("fitted"), tuple(range(n+1)), 30, True, True)


def sample(i, y=120):
    return i, bytes([y])*576, bytes([y])*(144*256)


def assess(source, demands=(42,), frames=None, budget=300):
    if frames is None:
        frames = (sample(i) for i in range(len(source.pts)-1))
    return analysis.quality_windows(source, frames, demands, cut_delta=32, limit=budget)


class WindowQualityTests(TestCase):
    def test_exact_or_short(self):
        for n in (42, 48, 90):
            scored = assess(asset(n), [n])
            self.assertEqual(scored.complete, 1)
            self.assertEqual(scored.indices(scored.ranked[0]), tuple(range(n)))
            self.assertEqual(assess(asset(n-1), [n]).status, "no_complete_window")

    def test_split(self):
        r = assess(asset(70), frames=(sample(i, 60 if i < 35 else 120) for i in range(70)))
        self.assertEqual((r.edges, r.complete), ((35,), 0))

    def test_vfr_dwell_and_interior(self):
        a = replace(asset(5), pts=(17, 19, 20, 22, 23, 25))
        r = assess(a, (8,))
        self.assertEqual(r.indices(r.ranked[0]), (0, 0, 1, 2, 2, 3, 4, 4))
        self.assertEqual(assess(a, (9,)).complete, 0)
        self.assertEqual(assess(a, (1,)).status, "insufficient_samples")

    def test_unknown_and_abort(self):
        a = asset(50)
        self.assertEqual(assess(a, budget=49).status, "budget")
        self.assertEqual(assess(a, frames=[sample(1)]).status, "missing_frame")
        self.assertEqual(assess(a, frames=[(0, bytes(576), b"")]).status, "measurement_failed")
        def lost():
            yield sample(0)
            raise TimeoutError
        with self.assertRaises(TimeoutError):
            assess(a, frames=lost())

    def test_binding(self):
        a = asset(44)
        r = assess(a)
        choice = r.shortlist()[0]
        bound = r.indices(choice)
        args = dict(speed=(1, 1), borrow=0, cut_delta=32)
        r.check(choice, a, bound, **args)
        for item in (replace(a, version="other"), replace(a, grant="other"),
                     replace(a, digest="other"), replace(a, display="other"),
                     replace(a, authorized=False), replace(a, usable=False)):
            with self.assertRaises(ValueError):
                r.check(choice, item, bound, **args)
        for diff in (dict(speed=(2, 1)), dict(borrow=6), dict(cut_delta=31)):
            with self.assertRaises(ValueError):
                r.check(choice, a, bound, **{**args, **diff})
        with self.assertRaises(ValueError):
            r.check(choice, a, bound[1:], **args)

    def test_eligibility_before_decode(self):
        def fail():
            raise AssertionError("must not decode")
            yield
        for a in (replace(asset(50), authorized=False), replace(asset(50), usable=False)):
            r = assess(a, frames=fail())
            self.assertFalse(r.ranked)
            with self.assertRaises(ValueError):
                r.menu(a, topic="topic", action="action", scene="scene")

    def test_combined_cap_and_replay(self):
        a = asset(112)
        q = assess(a, (90, 42, 48, 42))
        self.assertEqual(q, assess(a, (48, 90, 42)))
        self.assertEqual(q.complete, 71+65+23)
        self.assertEqual(len(q.menu(a, topic="t", action="a", scene="s")["options"]), 20)
        self.assertEqual([item.begin for item in q.shortlist()], sorted(
            item.begin for item in q.shortlist()))

    def test_rank_before_activity_limit(self):
        def display():
            for i in range(80):
                yield sample(i, 53 + 20*(i%2))
            for i in range(80, 135):
                yield (i, bytes([180])*576, bytes([60, 180, 180, 60])*9216)
        a = asset(135)
        q = assess(a, frames=display())
        _, old, count = analysis.shot_windows(q.deltas, a.pts, a.ticks, 42, cut_delta=32)
        self.assertEqual(count, q.complete)
        self.assertTrue(all(z[0] < 80 for z in old))
        self.assertEqual(q.ranked[0].begin, 80)

    def test_semantics_and_authority(self):
        s = scope(4, samples=144000)
        facts = replay(s, multi=False)
        menu = facts["menu"]
        for i, (topic, action, score, usable) in enumerate([
                ("other", "show", 100, True), ("recorder", "press", 100, True),
                ("recorder", "show", 100, False), ("recorder", "show", 58, True)]):
            menu[f"v{i}"]["options"][0].update(topic=topic, action=action,
                                                quality=score, usable=usable)
        raw = pack(facts)
        desc, body = compile_cut(s, raw)
        self.assertEqual(unpack(body)["shots"][0]["version"], "v3")
        self.assertFalse(consume(s, raw, desc, body)[0]["production"])
        menu.pop("v3")
        with self.assertRaises(InvalidCut):
            compile_cut(s, pack(facts))

    def test_hundred_sources(self):
        a = asset(109)
        q = assess(a, (90,))
        s = scope(100, samples=144000)
        # Numeric interface only. No claim about decoding 100 inputs.
        template = q.menu(a, topic="recorder", action="show", scene="test")
        menu = {e["version"]: dict(template, sha256=e["sha256"], display=fingerprint(e))
                for e in s["pool"]}
        cues = replay(s, multi=False)["cues"]
        raw, keys = assemble_menu(s, "zh", cues, menu, schema="display-observations.1")
        self.assertEqual(len(keys), 2000)
        ref, body = compile_cut(s, raw)
        self.assertEqual(consume(s, raw, ref, body)[0]["status"], "isolated_pass")
        self.assertEqual(q, assess(a, (90,)))
