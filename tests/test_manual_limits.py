"""Offline only. No real session, grant, volume or database."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest
from tempfile import TemporaryDirectory

tools = str(Path(__file__).resolve().parents[1] / "tools")
if tools not in sys.path:
    sys.path.insert(0, tools)
from manual_limits import Limits, storage, compare_boundary, policy


class ManualChecks(unittest.TestCase):
    def setUp(self):
        self.rule = Limits(1000, 40000, 20000, 30000, 300,
                           "RELEASE-03-MANUAL-CLOSED/1", "a"*64)

    def test_long_manual_session(self):
        w = self.rule.available(1250, 200.1, 18000, True)
        for t in (0, 340, 584, 590, 720, 721, 1800, 2400, 3000, 16200, 17831):
            self.assertEqual(w.phase(1250+t), "ACCEPT")
        self.assertEqual(w.phase(1250+17832), "DRAIN")
        self.assertEqual(w.phase(1250+17952), "STOP")

    def test_authority_and_reserve(self):
        for bad in (dict(host=239), dict(scope="legacy"), dict(previous="?"),
                    dict(closing=299), dict(until=1050), dict(ceiling=20299)):
            with self.assertRaises(ValueError):
                replace(self.rule, **bad)

    def test_no_calendar_or_overspend(self):
        for args in ((999, 0, 600, True), (2000, 9701, 20000, True),
                     (20000, 0, 20000, True), (1250, -1, 300, True),
                     (1250, 0, 121, False), (1250, float("nan"), 120, False)):
            with self.assertRaises(ValueError):
                self.rule.available(*args)

    def test_missing_ticket_and_wrong_storage(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp)
            with self.assertRaises(FileNotFoundError):
                policy(p, p)
            (p/"instance-id").write_text("unit")
            (p/"persistent.json").write_text(json.dumps(dict(binding="test")))
            ok = dict(instance="unit", binding="test", id="run-20010101-125813-1234abcd")
            for change in ({}, dict(id="../other"), dict(instance="old"), dict(binding="old")):
                (p/"storage.json").write_text(json.dumps(ok | change))
                if not change:
                    self.assertEqual(storage(p), ok)
                else:
                    with self.assertRaises(ValueError):
                        storage(p)

    def test_no_rollback_or_renewal(self):
        facts = dict(frontier=8, films=[dict(id="a", expiry=120), dict(id="b", expiry=200)],
                     receipts=[], batches=[], registration=[], occupied={}, sent=1, deleted=2,
                     retired=33, reserved=0, transfers=1, epoch="e", held=0)
        old = dict(records={}, facts=facts, usage=dict(ready=False))
        compare_boundary(old, dict(old, facts=dict(facts, films=facts["films"][::-1], now=47)))
        for bad in (dict(held=1), dict(frontier=7), dict(epoch="new"), dict(retired=32),
                    dict(films=[dict(id="a", expiry=121), facts["films"][1]]),
                    dict(films=[facts["films"][1]]*2)):
            with self.assertRaises(ValueError):
                compare_boundary(old, dict(old, facts=facts | bad))
