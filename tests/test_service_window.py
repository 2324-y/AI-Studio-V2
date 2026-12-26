"""Clock injection never changes the OS clock or grants a live session."""
from datetime import date
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
from uuid import uuid4

from barlink_studio.admission import Admission, declaration, submission_id
from barlink_studio.accounts import Rejected
from barlink_studio.host_checks import Stopped
from barlink_studio.closure import Isolation
from barlink_studio.manual import settle

tools = str(Path(__file__).resolve().parents[1]/"tools")
if tools not in sys.path:
    sys.path.insert(0, tools)
from service_window import Window, Progress, business, validated


class ServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hours = business(date(2026, 12, 24), 1800000000)

    def test_full_window(self):
        h = self.hours
        self.assertEqual(h.cutoff-h.opens, 16200)
        self.assertEqual(h.phase(h.opens-1), "PREPARE")
        self.assertEqual(h.phase(h.opens), "ACCEPT")
        self.assertEqual(h.phase(h.closes-.001), "ACCEPT")
        self.assertEqual(h.phase(h.closes), "DRAIN")
        self.assertEqual(h.phase(h.expires), "STOP")

    def test_old_cutoffs(self):
        for delta in (120, 340, 435, 584, 590, 720, 721, 1800, 2400, 3000):
            self.assertEqual(self.hours.phase(self.hours.opens+delta), "ACCEPT")

    def test_earlier_approval(self):
        self.assertEqual(Window(500, 2200, 2000, 120).cutoff, 1880)
        with self.assertRaises(ValueError):
            Window(500, 2200, 620, 120)

    def test_bad_clock(self):
        for invalid in (True, -10, None, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Window(invalid, 12, 400, 100)

    def test_no_idle_deadline(self):
        watch = Progress()
        for tick in (0, 721, 16199):
            watch.observe(tick)
        watch.observe(16200, "dispatch", "first")
        watch.observe(16319, "http")
        with self.assertRaises(ValueError):
            watch.observe(16320, "http")

    def test_separate_batches(self):
        watch = Progress()
        watch.observe(1, "dispatch", "a")
        watch.observe(120, "source_measured")
        watch.observe(180, "batch_released", "a")
        watch.observe(999, "dispatch", "b")
        with self.assertRaises(ValueError):
            watch.observe(1000, "batch_released", "a")

    def test_permit_missing(self):
        with self.assertRaises((KeyError, ValueError)):
            validated(dict(log=".", slot="pg12"))

    def test_no_dynamic_fallback(self):
        draft, op = str(uuid4()), str(uuid4())
        gate = Admission(Mock(), Mock(), accepting=lambda: True)
        with self.assertRaises(Rejected):
            gate.submit("user", draft, op, "a"*64)
        with self.assertRaises(Rejected):
            gate.submit("user", draft, op, "a"*64, originals=declaration(draft, "b"*64))

    def test_bound_declaration(self):
        draft = str(uuid4())
        claim = declaration(draft, "a"*64)
        self.assertNotEqual(submission_id(draft, "a"*64), submission_id(draft, "a"*64, claim))
        with self.assertRaises(Rejected):
            submission_id(str(uuid4()), "a"*64, claim)

    def test_only_pristine_queue_can_wait(self):
        batch = uuid4()
        proof = Isolation(True, True, True, True, True)
        db = Mock()
        db.execute.return_value.fetchall.side_effect = [[(batch, "QUEUED")], []]
        db.execute.return_value.fetchone.return_value = None
        settle(db, proof, {}, False, keep_queue=True)
        for state in ("RUNNING", "VERIFY", "CANCELLING", "QUEUED"):
            db.execute.return_value.fetchall.side_effect = [[(batch, state)], []]
            db.execute.return_value.fetchone.return_value = (1,)
            with self.assertRaises(Stopped):
                settle(db, proof, {}, False, keep_queue=True)
