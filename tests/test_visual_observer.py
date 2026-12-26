"""Observation diagnostics only. No client, database, pixels or model."""
from dataclasses import replace
from itertools import product
import unittest

from barlink_studio.business import review_pair
from barlink_studio.contracts import Execution, Frames, Judgment
from barlink_studio.cut_contract import InvalidCut, fingerprint, unpack
from barlink_studio.cut_review import DiagnosticObserver, consume, ordered_trial
from barlink_studio.finecut import compile_cut, visual_requests
from test_multi_menu import assemble
from test_visual_requests import display


def capture(binding, request, order):
    return dict(binding=binding, status="success", measurement=fingerprint(order),
                checked=frozenset(product(*order)), identical=frozenset(), signal=False)


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.s, f = display()
        self.raw, _ = assemble(self.s, f)
        self.fade, self.direct = visual_requests(self.s, self.raw, limit=2).trials

    def observer(self, measure=capture, current=lambda: True, method="geometry", prep="pixels"):
        return DiagnosticObserver(self.s, self.raw, method, prep, current, measure)

    def test_grid_is_not_an_exclusion(self):
        before = compile_cut(self.s, self.raw)
        result = self.observer().inspect(self.fade)
        self.assertEqual(result.checked, result.request.ranges)
        self.assertIsNone(result.excluded)
        self.assertEqual(result.judgment, Judgment.UNKNOWN)
        self.assertFalse(review_pair(result.request, result).publishable)
        self.assertEqual(compile_cut(self.s, self.raw), before)
        self.assertFalse(unpack(self.raw)["pairs"])
        with self.assertRaisesRegex(InvalidCut, "unresolved"):
            consume(self.s, self.raw, *before)

    def test_diagonal_only_and_offset_copy(self):
        def diagonal(key, request, order):
            return dict(capture(key, request, order), checked=frozenset(zip(*order)))
        def copy(key, request, order):
            return dict(capture(key, request, order), identical=frozenset([(8, 3)]))
        partial = self.observer(diagonal).inspect(self.fade)
        self.assertEqual((partial.reason, partial.checked), ("incomplete_grid", None))
        hit = self.observer(copy).inspect(self.fade)
        self.assertEqual(hit.judgment, Judgment.MATCH)
        self.assertEqual(hit.matches.right.spans, ((3, 4),))
        self.assertIsNone(hit.excluded)
        with self.assertRaisesRegex(InvalidCut, "coverage"):
            self.observer(copy).inspect(self.direct)

    def test_missing_one_cell_or_loan(self):
        def one_short(key, request, order):
            row = capture(key, request, order)
            row["checked"] -= {(8, 2)}
            return row
        for fn in (one_short, lambda k, r, order: capture(k, r, (order[0], order[1][6:]))):
            ev = self.observer(fn).inspect(self.fade)
            self.assertEqual((ev.checked, ev.excluded, ev.judgment), (None, None, Judgment.UNKNOWN))

    def test_tampered_trial_rejected_before_measurement(self):
        t = self.fade
        request = t.request
        altered = [
            replace(t, snapshot=fingerprint("other")), replace(t, observation=fingerprint("other")),
            replace(t, left=t.right, right=t.left), replace(t, candidate=t.left.option),
            replace(t, left=replace(t.left, target=(0, 47)), right=replace(t.right, target=(47, 90))),
            replace(t, right=replace(t.right, transition=0)),
            replace(t, right=replace(t.right, speed=(1, 2))),
            replace(t, request=replace(request, algorithm="client")),
            replace(t, request=replace(request, preprocessing="changed")),
            replace(t, request=replace(request, left=request.right, right=request.left)),
        ]
        for changes in [dict(execution=2), dict(attempt="other"), dict(allowlist="other")]:
            altered.append(replace(t, request=replace(request, context=replace(request.context, **changes))))
        for patch in [dict(frames=Frames(((3, 50),))), dict(mapping="other"), dict(version="v2"),
                      dict(asset="changed"), dict(source="other")]:
            altered.append(replace(t, request=replace(request, right=replace(request.right, **patch))))
        def unexpected(*args):
            self.fail("stale trial reached reader")
        for trial in altered:
            with self.assertRaises(InvalidCut):
                self.observer(unexpected).inspect(trial)

    def test_no_injected_verdict(self):
        for field, value in [("judgment", "DISTINCT"), ("origin", "observation"), ("basis", "client"),
                             ("excluded", True), ("binding", "wrong")]:
            def forged(k, r, o):
                return dict(capture(k, r, o), **{field: value})
            with self.assertRaises(InvalidCut):
                self.observer(forged).inspect(self.fade)
        with self.assertRaisesRegex(InvalidCut, "observer"):
            self.observer(method="unconfigured")

    def test_status_and_conflict(self):
        def timed(k, r, o):
            return dict(capture(k, r, o), status="timeout")
        ev = self.observer(timed).inspect(self.fade)
        self.assertEqual((ev.status, ev.judgment, ev.checked), (Execution.TIMEOUT, Judgment.UNKNOWN, None))
        with self.assertRaisesRegex(InvalidCut, "contradictory"):
            self.observer(lambda *a: dict(timed(*a), signal=True)).inspect(self.fade)

    def test_replay_scope_and_revocation(self):
        calls = []
        def reader(*args):
            calls.append(args)
            return capture(*args)
        live = [True]
        session = self.observer(reader, lambda: live[0])
        first = session.inspect(self.fade)
        self.assertIs(first, session.inspect(self.fade))
        self.assertNotEqual(first.evidence_id, session.inspect(self.direct).evidence_id)
        self.assertEqual(len(calls), 2)
        for session2 in (self.observer(prep="next"), self.observer(method="next")):
            self.assertNotEqual(first.evidence_id, session2.inspect(self.fade).evidence_id)
        live[0] = False
        with self.assertRaisesRegex(InvalidCut, "stale"):
            session.inspect(self.fade)
        def loss(*args):
            live[0] = False
            return capture(*args)
        live[0] = True
        with self.assertRaisesRegex(InvalidCut, "stale"):
            self.observer(loss, lambda: live[0]).inspect(self.fade)

    def test_order_preserves_holds(self):
        s, f = display()
        f["menu"]["v1"]["options"][0].update(speed=[1, 2])
        raw, _ = assemble(s, f)
        t, = visual_requests(s, raw, limit=1).trials
        a, b = ordered_trial(s, raw, t)
        incoming = a if t.left.option == t.candidate else b
        self.assertEqual(incoming, tuple(8+i//2 for i in range(-6, 42)))
        self.assertEqual(len(set(incoming)), 24)
