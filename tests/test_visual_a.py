import unittest
from dataclasses import replace

from barlink_studio.cut_contract import InvalidCut, fingerprint, pack, unpack
from barlink_studio.cut_review import consume
from barlink_studio.finecut import compile_cut
from barlink_studio.visual_a import Reading, VisualA, selection
from cut_fixtures import related


class RiskTests(unittest.TestCase):
    def setUp(self):
        self.s, facts = related(75, same=False, fade=True)
        facts.update(schema="display-observations.1", pairs={})
        self.rows = []
        for v, m in facts["menu"].items():
            m["display"] = fingerprint(v)
            self.rows.append(Reading(v, m["sha256"], m["display"], fingerprint(["camera", v]),
                                     tuple(fingerprint([v, i]) for i in range(len(m["pts"])-1)), True))
        self.raw = pack(facts)
        self.active = True

    def risk(self):
        return VisualA(self.s, self.raw, self.rows, lambda: self.active)

    def test_two_captures_retain_unknown_in_both_checks(self):
        gate = self.risk()
        ref, body = compile_cut(self.s, self.raw, visual=gate)
        self.assertTrue(gate.log)
        check = self.risk()
        receipt, timeline = consume(self.s, self.raw, ref, body, visual=check)
        self.assertEqual(sum(len(r) == 2 for r in timeline), 6)
        self.assertFalse(receipt["production"])
        self.assertEqual(receipt["k2"], "pending")
        self.assertEqual(set(receipt["pairs"]), set(gate.log))
        for item in check.log.values():
            self.assertEqual(item.judgment, "UNKNOWN")
            self.assertEqual(item.reason, "distinct_captures_residual_risk")
        with self.assertRaises(InvalidCut):
            consume(self.s, self.raw, ref, body)

    def test_reversed_order_preserves_the_measured_ranges(self):
        gate = self.risk()
        _, body = compile_cut(self.s, self.raw, visual=gate)
        a, b = map(selection, unpack(body)["shots"])
        result = gate.compare(a, b)
        self.assertEqual(result, gate.compare(b, a))
        self.assertEqual(len(gate.ranges), 1)

    def test_missing_identity_detector_failure_and_copy(self):
        ref, body = compile_cut(self.s, self.raw, visual=self.risk())
        second = self.rows[1]
        for change in (dict(capture=None), dict(completed=False), dict(derived=True),
                       dict(capture=self.rows[0].capture)):
            self.rows[1] = replace(second, **change)
            _, rejected = compile_cut(self.s, self.raw, visual=self.risk())
            self.assertEqual(unpack(rejected)["k1"], "blocked")
            with self.assertRaises(InvalidCut):
                consume(self.s, self.raw, ref, body, visual=self.risk())

    def test_duplicate_pixel_and_expired_binding(self):
        gate = self.risk()
        ref, plan = compile_cut(self.s, self.raw, visual=gate)
        second = self.rows[1]
        self.rows[1] = replace(second, rasters=(self.rows[0].rasters[0],)*len(second.rasters))
        with self.assertRaisesRegex(InvalidCut, "visual_match"):
            consume(self.s, self.raw, ref, plan, visual=self.risk())
        self.active = False
        with self.assertRaises(InvalidCut):
            consume(self.s, self.raw, ref, plan, visual=gate)

    def test_partial_scan_is_not_complete(self):
        self.rows[0] = replace(self.rows[0], rasters=self.rows[0].rasters[:-1])
        with self.assertRaises(InvalidCut):
            self.risk()
