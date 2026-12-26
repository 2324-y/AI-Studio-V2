"""The real test gate is separate from both the pilot report and numbered movies."""

from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from barlink_studio.accepted_inputs import finish_input, registered_input
from barlink_studio.accounts import Rejected
from barlink_studio.candidate_qc import probe
from barlink_studio.cut_contract import InvalidCut
from barlink_studio.real_candidate import KIND, clock, verify_real
from barlink_studio.real_frames import replay


class RealDeliveryTests(TestCase):
    def test_sample_boundary(self):
        ref = dict(kind=KIND, native=2045952, rate=44100, samples=2226887)
        self.assertEqual(clock(ref), (2045952, 44100))
        for patch in (dict(samples=2226886), dict(samples=2226888), dict(native=True),
                      dict(rate=0), dict(native=44100*60+1)):
            with self.subTest(patch=patch), self.assertRaises(InvalidCut):
                clock({**ref, **patch})

    def test_numbered_still_requires_48k(self):
        self.assertEqual(clock(dict(kind="numbered", samples=96000, rate=44100)), (96000, 48000))

    def test_no_verdict_or_report_as_inspection(self):
        for item in ("PASS", {}, dict(qc="UNKNOWN", observed="consistent"), dict(qc="PASS")):
            with self.assertRaises(InvalidCut):
                verify_real({}, dict(challenge="a", file="b", inspection=item), None, "a", None)

    def test_thread_limits_before_process_creation(self):
        for value in (True, 0, 5, 1.0):
            with self.assertRaises(ValueError):
                probe(None, None, None, threads=value)

    def test_reconstruct_six_borrow_frames(self):
        for k in range(1, 7):
            row = (SimpleNamespace(weight=7-k, pixel=b"\x00\xff"),
                   SimpleNamespace(weight=k, pixel=b"\xff\x00"))
            calls = []

            def take(part):
                calls.append(part)
                return part.pixel

            self.assertEqual(replay(row, take), bytes(((255*k+3)//7, (255*(7-k)+3)//7)))
            self.assertEqual(calls, list(row))

    def test_invalid_borrow_does_not_read(self):
        for weights in ((0, 7), (1, 5), (6,), (7, 1), (1, 1, 5), (True, 6)):
            with self.assertRaises(InvalidCut):
                replay(tuple(SimpleNamespace(weight=k) for k in weights), self.fail)

    def test_bound_source_cannot_fall_through_to_materialized_copy(self):
        class Denied:
            def execute(self, query, args):
                if query.startswith("SELECT 1 FROM studio.objects"):
                    return SimpleNamespace(fetchone=lambda: (1,))
                if query.startswith("SELECT b.id"):
                    return SimpleNamespace(fetchone=lambda: None)
                raise AssertionError("unexpected update")

        args = (Denied(), SimpleNamespace(run=uuid4(), volume=SimpleNamespace(volume_id=uuid4())),
                uuid4(), 1, {}, uuid4())
        self.assertIs(registered_input(*args), False)
        with self.assertRaises(Rejected):
            finish_input(*args, uuid4())
