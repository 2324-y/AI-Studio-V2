"""Pure rules, separate from real Windows/SQL tests."""

import unittest

from barlink_studio.submission import authorization, targets
from barlink_studio.volume import Refused


class SubmissionTests(unittest.TestCase):
    def test_valid_targets(self):
        for n, count in ((1, 1), (1, 20), (2, 2), (20, 20)):
            self.assertEqual(len(targets(list(range(n)), count)), count)

    def test_invalid_targets(self):
        for n, count in ((0, 1), (1, 0), (1, 21), (2, 3), (21, 21), (21, 20), (1, True)):
            with self.subTest(n=n, count=count), self.assertRaises(Refused):
                targets(list(range(n)), count)

    def test_explicit_exclusion_wins(self):
        plan = dict(count=1, groups=[dict(voices=["a"], visuals=["x", "y"]),
                                     dict(voices=["a"], visuals=["y"])],
                    rules=[dict(voice="a", add=["y"], exclude=["y"])])
        a = authorization(plan, ["a"], ["x", "y"])
        self.assertEqual(a[2], {"a": ["x"]})
        plan["groups"].reverse()
        self.assertEqual(authorization(plan, ["a"], ["x", "y"]), a)
        plan["rules"][0]["exclude"].append("x")
        with self.assertRaises(Refused):
            authorization(plan, ["a"], ["x", "y"])
