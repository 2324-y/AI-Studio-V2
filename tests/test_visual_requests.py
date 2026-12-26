"""Offline provenance, actual trial ranges and independent consumer regressions."""
from copy import deepcopy
from dataclasses import replace
import unittest

from barlink_studio.business import review_pair
from barlink_studio.contracts import Execution, Judgment, Origin, VisualEvidence, VisualRequest
from barlink_studio.cut_contract import (
    PROFILE, InvalidCut, attach_fixture_pairs, dereference, fingerprint, observations,
    pack, reference, sha, unpack,
)
from barlink_studio.cut_render import RenderPermit, prepare
from barlink_studio.cut_review import consume
from barlink_studio.finecut import compile_cut, visual_requests
from barlink_studio.workers.analysis import motion_windows, shot_windows
from test_multi_menu import assemble, pool, proof


def display():
    s, f = pool()
    f["schema"] = "display-observations.1"
    for k, item in f["menu"].items():
        item["display"] = fingerprint(k)
    return s, f


def old_packet(origin):
    """Reconstruct the two pre-fix packets without running the planner."""
    scope, fixture = display()
    empty, trace = assemble(scope, fixture)
    facts = unpack(empty)
    ids = sorted(trace)
    facts["pairs"]["|".join(ids)] = dict(proof(), origin=origin)
    raw = pack(facts)
    shots, reviews = [], []
    for i, key in enumerate(ids):
        version = trace[key][0]
        item = facts["menu"][version]
        shots.append(dict(action=("show", "rotate")[i], asset=f"a{i}", cue=i,
                          frames=[([8, 56], [2, 50])[i]], look="natural", mapping=fingerprint(item),
                          option=key, pts=9800, scene=f"scene{i}", source=item["sha256"],
                          speed=[1, 1], target=([0, 48], [48, 90])[i], ticks=3000,
                          transition=i*6, version=version))
        reviews.append(dict(cue=i, menu=[key], first=key, chosen=key, rejected=[]))
    body = pack(dict(
        schema="isolated-plan.1", origin=facts["schema"], observation=sha(raw), input=facts["input"],
        context=scope["context"], destination="isolated", style=PROFILE, shots=shots, review=reviews,
        fps=30, frames=90, gap=None, k1="pending", unresolved=["provider", "layout", "K2"],
        effects=[dict(kind="soft_accent", target=[48, 54])],
        captions=[dict(cue=i, emphasis=bool(i), lines=["原声。"], target=t)
                  for i, t in enumerate(([0, 18], [48, 69]))],
        audio=dict(language="zh", music="intent_only_duck_voice", narration=scope["voice"],
                   reference="excluded", samples=[0, 144000], transcript=facts["cues"])))
    return scope, raw, reference(scope, body), body


class ProvenanceTests(unittest.TestCase):
    def test_precompiled_packets(self):
        for origin, digest, k1 in [
            ("test", "76d83877ee05d20badbdc9d75d146045b91f9609923dffdfef2d93881d436604",
             "c3864735a7577c13619eba6f879a0613b8e23e86c2de9273809ece75f4ba92d8"),
            ("truth", "61495cae4ddd0b45af92e3a0aa33f12017b2f589fd1b1b28c0f14bd04cfdb327",
             "a4e34916cd22743fd9285ce1d751536677155d496c346b1a696b4637d215252e"),
        ]:
            s, raw, ref, body = old_packet(origin)
            self.assertEqual(sha(body), digest)
            self.assertEqual(dereference(s, ref, body)["observation"], sha(raw))
            permit = RenderPermit("batch", s["snapshot"], fingerprint(s), digest, k1, "mock-render", 1)
            for fn, args in [(consume, (s, raw, ref, body)),
                             (prepare, (pack(s), raw, pack(ref), body, permit, permit.__eq__)),
                             (observations, (s, raw)), (compile_cut, (s, raw))]:
                with self.subTest(origin=origin, stage=fn.__name__):
                    with self.assertRaisesRegex(InvalidCut, "^fixture_only$"):
                        fn(*args)

    def test_display_empty_and_origin_substitution(self):
        s, f = display()
        raw, trace = assemble(s, f)
        with self.assertRaisesRegex(InvalidCut, "unresolved"):
            consume(s, raw, *compile_cut(s, raw))
        pairs = {"|".join(sorted(trace)): dict(proof(), origin="observation")}
        with self.assertRaisesRegex(InvalidCut, "fixture_only"):
            observations(s, pack(dict(unpack(raw), pairs=pairs)))
        f["cues"].pop()
        raw, _ = assemble(s, f)
        receipt, tl = consume(s, raw, *compile_cut(s, raw))
        self.assertEqual((len(tl), receipt["production"], receipt["k2"]), (90, False, "pending"))

    def test_k1_rebound_reference_does_not_hide_wrong_contributions(self):
        s, f = pool()
        raw, _ = assemble(s, f)
        key, = visual_requests(s, raw, limit=1).new_keys
        row = dict(proof(), ranges=[[8, 56], [2, 50]])
        good = attach_fixture_pairs(s, raw, sha(raw), {key: row})
        ref, body = compile_cut(s, good)
        consume(s, good, ref, body)
        for ranges in ([[2, 50], [8, 56]], [[8, 56], [3, 50]], [[8, 56], [8, 50]]):
            changed = attach_fixture_pairs(s, raw, sha(raw), {key: dict(row, ranges=ranges)})
            plan = pack(dict(unpack(body), observation=sha(changed)))
            with self.assertRaisesRegex(InvalidCut, "^coverage$"):
                consume(s, changed, reference(s, plan), plan)
        for patch, reason in ((dict(transition=0), "contribution"), (dict(version="v0"), "authorization")):
            forged = unpack(body)
            forged["shots"][1].update(patch)
            plan = pack(forged)
            with self.assertRaisesRegex(InvalidCut, reason):
                consume(s, good, reference(s, plan), plan)

    def test_prepare_snapshot_and_attempt_with_valid_digests(self):
        s, f = pool()
        raw, _ = assemble(s, f)
        key, = visual_requests(s, raw, limit=1).new_keys
        raw = attach_fixture_pairs(s, raw, sha(raw), {key: proof()})
        ref, body = compile_cut(s, raw)
        receipt, _ = consume(s, raw, ref, body)
        current = RenderPermit("batch", s["snapshot"], fingerprint(s), sha(body),
                               fingerprint(receipt), "render2", 2)
        args = pack(s), raw, pack(ref), body
        self.assertEqual(len(prepare(*args, current, current.__eq__).frames), 90)
        with self.assertRaisesRegex(InvalidCut, "authorization"):
            prepare(*args, replace(current, snapshot=fingerprint("other")), lambda _: True)
        for old in (replace(current, attempt="render1"), replace(current, execution=1)):
            with self.assertRaisesRegex(InvalidCut, "stale"):
                prepare(*args, old, current.__eq__)


class RequestTests(unittest.TestCase):
    def test_cut_changes_and_exact_sets(self):
        s, f = pool(3)
        f["menu"]["v2"]["options"][0]["focus"] = 6
        raw, trace = assemble(s, f)
        b = visual_requests(s, raw, limit=4)
        self.assertEqual(b.gap, (48, 90))
        self.assertFalse(b.truncated)
        self.assertEqual(len(b.trials), 4)
        for t in b.trials:
            self.assertIsInstance(t.request, VisualRequest)
            cut = 48 if trace[t.candidate][0] == "v1" else 42
            for side, selection in [(t.left, t.request.left), (t.right, t.request.right)]:
                self.assertEqual(trace[side.option][0], selection.version)
                if side.option == t.candidate:
                    self.assertEqual(side.contribution, (cut-side.transition, 90))
                    self.assertEqual(selection.frames.spans, ((8-side.transition, 98-cut),))
                else:
                    self.assertEqual(side.target, (0, cut))
                    self.assertEqual(selection.frames.spans, ((8, 8+cut),))

    def test_direction_and_discontinuous_speed(self):
        s, f = pool()
        # Force reversed lexical and chronological order without changing the key bindings.
        f["cues"][0]["topic"], f["cues"][1]["topic"] = "second", "recorder"
        f["menu"]["v0"]["proxy"] = [16]
        f["menu"]["v0"]["options"][0]["speed"] = [2, 1]
        raw, _ = assemble(s, f)
        fade, direct = visual_requests(s, raw, limit=2).trials
        self.assertEqual(fade.left.option, fade.candidate)
        self.assertEqual(fade.left.speed, (2, 1))
        self.assertEqual(fade.left.contribution, (42, 90))
        self.assertEqual(fade.request.left.frames.spans, tuple((i, i+1) for i in range(4, 100, 2)))
        self.assertEqual(fade.request.right.frames.spans, ((8, 56),))
        self.assertEqual(direct.request.left.frames.spans, fade.request.left.frames.spans[6:])

    def test_trial_scope(self):
        s, f = pool()
        raw, _ = assemble(s, f)
        fade, direct = visual_requests(s, raw, limit=2).trials
        q = fade.request
        ev = VisualEvidence(q, "e", Execution.SUCCESS, Judgment.DISTINCT, "numbered", Origin.TRUTH)
        self.assertEqual(review_pair(q, ev).reason, "non_production")
        for other in (replace(q, left=q.right, right=q.left),
                      replace(q, left=replace(q.left, version="v3")),
                      replace(q, right=replace(q.right, mapping="other")), direct.request):
            self.assertEqual(review_pair(other, ev).reason, "scope_changed")
        for k, v in (("attempt", "next"), ("execution", 2), ("snapshot", fingerprint("next"))):
            current = deepcopy(s)
            (current if k == "snapshot" else current["context"])[k] = v
            newer = assemble(current, f)[0]
            new = visual_requests(current, newer, limit=2).trials[0]
            self.assertNotEqual(new, fade)
            self.assertEqual(new.key, fade.key)
            self.assertEqual(new.observation, sha(newer))
            if k == "snapshot":
                self.assertEqual(q, new.request)
                self.assertNotEqual(new.snapshot, fade.snapshot)
            else:
                self.assertEqual(review_pair(new.request, ev).reason, "scope_changed")

    def test_pending_is_not_success(self):
        s, f = pool()
        raw, _ = assemble(s, f)
        first = visual_requests(s, raw, limit=1)
        self.assertTrue(first.truncated)
        key, = first.new_keys
        for state, changes in [
            ("unknown", dict(judgment="UNKNOWN")), ("timeout", dict(status="timeout")),
            ("not_ready", dict(status="not_ready")), ("failed", dict(status="failed")),
            ("insufficient", dict(ranges=[[8, 55], [2, 50]])),
        ]:
            data = attach_fixture_pairs(s, raw, sha(raw), {key: dict(proof(), **changes)})
            report = visual_requests(s, data, limit=2)
            self.assertEqual(report.new_keys, ())
            self.assertFalse(report.truncated)
            self.assertEqual(report.reason, "visual_unknown")
            self.assertEqual(report.gap, (48, 90))
            self.assertEqual([p.state for p in report.trials], [state, state])
        bound = attach_fixture_pairs(s, raw, sha(raw), {key: proof()})
        ready = visual_requests(s, bound, limit=1)
        self.assertEqual((ready.gap, ready.trials, ready.truncated), (None, (), False))
        for limit in (False, 0, 12001):
            with self.assertRaisesRegex(InvalidCut, "review_budget"):
                visual_requests(s, raw, limit=limit)

    def test_only_first_blocker_after_replan(self):
        s, f = pool(3)
        f["cues"].append(dict(f["cues"][1], start=112000, end=144000, topic="end", stage="resolve"))
        f["menu"]["v2"]["options"][0]["topic"] = "end"
        raw, trace = assemble(s, f)
        for a, b in (("v0", "v1"), ("v0", "v2"), ("v1", "v2")):
            report = visual_requests(s, raw, limit=2)
            key, = report.new_keys
            self.assertEqual({trace[k][0] for k in key.split("|")}, {a, b})
            raw = attach_fixture_pairs(s, raw, sha(raw), {key: proof()})
        self.assertIsNone(visual_requests(s, raw, limit=1).gap)
        consume(s, raw, *compile_cut(s, raw))


class ShotWindowTests(unittest.TestCase):
    def test_per_shot_activity(self):
        pts = list(range(101))
        levels = [bytes([i])*576 for i in range(100)]
        values = [0]+[576]*99
        for frames, expected in ((42, 59), (48, 53), (90, 11), (900, 0)):
            edges, best, count = shot_windows(values, pts, 30, frames, cut_delta=32)
            self.assertEqual((count, len(best)), (expected, min(20, expected)))
            self.assertEqual(motion_windows(levels, pts, 30, (frames, 30), cut_delta=32),
                             (edges, best))
        for bad in ([], [1], [False], [0, -1], [0, 255*576+1], [0]*101):
            with self.assertRaises(ValueError):
                shot_windows(bad, pts, 30, 42, cut_delta=32)
