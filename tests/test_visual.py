"""Synthetic Core snapshots. No production issuer, pixel processing or publication."""

import unittest
from dataclasses import replace

from barlink_studio.contracts import (
    Execution, Frames, Judgment, Location, Origin, Pair, Selection,
    TaskContext, VisualEvidence, VisualRequest,
)
from barlink_studio.core import check_pair


def span(start, end):
    return Frames(((start, end),))


class PairTests(unittest.TestCase):
    def setUp(self):
        context = TaskContext("one", "batch", "film", "task", "attempt", 2, "p1", "list1")
        self.a = Selection("a", "v1", "sa", "ma", span(0, 120))
        self.b = Selection("b", "v1", "sb", "mb", span(0, 60))
        self.req = VisualRequest(context, self.a, self.b, "algo1", "prep1")
        self.allowed = frozenset({("a", "v1"), ("b", "v1")})

    def proof(self, req):
        return VisualEvidence(req, "ev", Execution.SUCCESS, Judgment.DISTINCT, "checked",
                              Origin.OBSERVATION, checked=req.ranges,
                              excluded=req.ranges, basis="independent_range_review")

    def judge(self, req, proof):
        result = check_pair(req, req, self.allowed, "ev", {"ev": proof})
        self.assertFalse(result.publishable)
        self.assertFalse(result.can_trim)
        return result

    def test_h04_partial_localization_is_not_prefix_clearance(self):
        full = replace(self.req, right=replace(self.b, frames=span(0, 120)))
        match = replace(self.proof(full), judgment=Judgment.MATCH, excluded=None,
                        matches=Pair(span(107, 112), span(96, 101)), location=Location.PARTIAL)
        self.assertEqual(self.judge(full, match).judgment, Judgment.MATCH)
        self.assertEqual(self.judge(self.req, match).judgment, Judgment.UNKNOWN)
        self.assertEqual(self.judge(self.req, None).reason, "missing_evidence")

    def test_independent_prefix_exclusion_only_for_this_pair(self):
        self.assertEqual(self.judge(self.req, self.proof(self.req)).judgment, Judgment.DISTINCT)

    def test_g01_both_missed_is_location_failure(self):
        points = Pair(span(91, 111), span(25, 45))
        self.assertFalse(points.left.overlaps(span(119, 120)))
        self.assertFalse(points.right.overlaps(span(0, 1)))
        value = replace(self.proof(self.req), judgment=Judgment.MATCH, location=Location.FAILED,
                        matches=points, excluded=None)
        self.assertEqual(self.judge(self.req, value).judgment, Judgment.MATCH)
        self.assertEqual(value.location, Location.FAILED)

    def test_known_source_hard_conflict_and_transition(self):
        first = replace(self.a, frames=span(0, 30))
        for frames in (span(29, 60), Frames(((29, 30), (40, 60)))):
            second = replace(self.b, source="sa", frames=frames)
            for a, b in ((first, second), (second, first)):
                req = replace(self.req, left=a, right=b)
                for proof in (self.proof(req), None):
                    self.assertEqual(self.judge(req, proof).reason, "source_overlap")

    def test_adjacent_only_clears_source_check(self):
        req = replace(self.req, left=replace(self.a, frames=span(0, 30)),
                      right=replace(self.b, source="sa", frames=span(30, 60)))
        self.assertEqual(self.judge(req, None).judgment, Judgment.UNKNOWN)
        self.assertEqual(self.judge(req, self.proof(req)).judgment, Judgment.DISTINCT)

    def test_invalid_and_discrete_ranges(self):
        for spans in ((), ((0, 0),), ((-1, 2),), ((4, 6), (5, 9)), ((2, 3), (0, 1)),
                      ((True, 5),), ((0, 1.5),), [(0, 1)]):
            with self.assertRaises(ValueError):
                Frames(spans)
        gaps = Frames(((0, 2), (7, 9)))
        self.assertFalse(gaps.overlaps(span(2, 7)))
        self.assertTrue(gaps.overlaps(span(2, 8)))
        req = replace(self.req, left=replace(self.a, frames=gaps))
        self.assertEqual(self.judge(req, self.proof(req)).judgment, Judgment.DISTINCT)

    def test_every_endpoint_needs_positive_checked_and_excluded_evidence(self):
        good = self.proof(self.req)
        for field in ("checked", "excluded"):
            for value in (None, Pair(span(1, 120), self.b.frames),
                          Pair(self.a.frames, span(0, 59)),
                          Pair(self.a.frames, Frames(((0, 4), (5, 60))))):
                self.assertEqual(self.judge(self.req, replace(good, **{field: value})).judgment,
                                 Judgment.UNKNOWN)
        self.assertEqual(self.judge(self.req, replace(good, basis=None)).reason, "unproven_exclusion")
        conflict = replace(good, matches=good.checked, location=Location.EXACT)
        self.assertEqual(self.judge(self.req, conflict).reason, "contradictory")

    def test_swapped_evidence_must_match_order(self):
        swapped = replace(self.req, left=self.b, right=self.a)
        self.assertEqual(self.judge(swapped, self.proof(self.req)).reason, "scope_changed")
        self.assertEqual(self.judge(swapped, self.proof(swapped)).judgment, Judgment.DISTINCT)

    def test_non_transitive_conflicts(self):
        c = replace(self.a, source="sc", asset="c")
        self.allowed = self.allowed | {("c", "v1")}
        for a, b in ((self.a, self.b), (self.b, c)):
            req = replace(self.req, left=a, right=b)
            proof = replace(self.proof(req), judgment=Judgment.MATCH, excluded=None)
            self.assertEqual(self.judge(req, proof).judgment, Judgment.MATCH)
        ac = replace(self.req, right=c)
        self.assertEqual(self.judge(ac, None).judgment, Judgment.UNKNOWN)
        self.assertEqual(self.judge(ac, self.proof(ac)).judgment, Judgment.DISTINCT)

    def test_model_missing_timeout_failed_empty_unknown(self):
        good = self.proof(self.req)
        for status in [Execution.NOT_READY, Execution.TIMEOUT, Execution.FAILED]:
            item = replace(good, status=status, reason="missing_model")
            self.assertEqual(self.judge(self.req, item).reason, status.value)
        self.assertEqual(self.judge(self.req, replace(good, judgment=Judgment.UNKNOWN)).reason,
                         "inconclusive")
        for obj in ([], {}, None, replace(good, evidence_id="other")):
            self.assertEqual(self.judge(self.req, obj).reason, "missing_evidence")

    def test_identity_execution_and_authorization(self):
        expected = self.req
        for field in ("account", "batch", "task", "attempt", "execution", "output", "allowlist", "plan"):
            changed = replace(expected.context, **{field: 1 if field == "execution" else "other"})
            other = replace(expected, context=changed)
            answer = check_pair(expected, other, self.allowed, "ev", {"ev": self.proof(other)})
            self.assertEqual(answer.judgment, Judgment.UNKNOWN)
            self.assertEqual(self.judge(expected, self.proof(other)).reason, "scope_changed")
        self.allowed = frozenset({("a", "v1")})
        self.assertEqual(self.judge(expected, self.proof(expected)).reason, "not_authorized")

    def test_mapping_source_input_and_detector_versions(self):
        req = self.req
        for change in ({"algorithm": "v2"}, {"preprocessing": "v2"},
                       {"right": replace(self.b, source="foo")}, {"left": replace(self.a, version="v2")},
                       {"left": replace(self.a, mapping="v9")}, {"right": replace(self.b, mapping="v8")}):
            self.assertEqual(self.judge(req, self.proof(replace(req, **change))).reason, "scope_changed")
        with self.assertRaises(ValueError):
            replace(self.b, mapping="")
        with self.assertRaises(ValueError):
            replace(self.a, asset="../unauthorized")

    def test_replay_truth_and_self_declared_production_rejected(self):
        proof = self.proof(self.req)
        for origin in (Origin.TEST, Origin.TRUTH):
            self.assertEqual(self.judge(self.req, replace(proof, origin=origin)).reason, "non_production")
        with self.assertRaises(ValueError):
            replace(proof, origin="production")
        with self.assertRaises(TypeError):
            replace(proof, publishable=True)
        for external in ({"production": True}, proof, "unknown"):
            self.assertEqual(check_pair(self.req, self.req, self.allowed, external, {}).reason,
                             "missing_evidence")

    def test_same_narration_independent_cuts(self):
        # One line of four seconds at 30 fps, across two authorized plans.
        plans = ((self.a,), (self.b, replace(self.b, frames=span(60, 120))))
        self.assertEqual([len(plan) for plan in plans], [1, 2])
        for plan in plans:
            self.assertEqual(sum(j - i for shot in plan for i, j in shot.frames.spans), 120)
        for plan, (a, b) in enumerate(((self.b, plans[1][1]), (self.a, self.b),
                                        (self.a, plans[1][1]))):
            req = replace(self.req, left=a, right=b,
                          context=replace(self.req.context, plan=f"mix{plan}"))
            self.assertEqual(self.judge(req, self.proof(req)).judgment, Judgment.DISTINCT)
