import unittest

from capacity_preview import LIMIT, M, assess, demand


class CapacityPreview(unittest.TestCase):
    def setUp(self):
        self.r = dict(id="one", kind="legacy", bytes=LIMIT-sum(demand(10, 1).values()),
                      volume="F", state="live")
        self.d = dict(schema="capacity/1", source="synthetic", asof="2026-12-23T12:00:00+08:00",
                      inputs=10, targets=1, volumes=dict.fromkeys("CDEF", 40000*M),
                      binding="v1", expected_binding="v1", unknown=[], objects=[self.r],
                      inventory=["one"], reserved=dict(uploads=0, candidates=0))

    def test_exact(self):
        self.assertEqual(assess(self.d)["status"], "PASS")
        self.assertFalse(assess(self.d)["launch_authorized"])

    def test_one_byte(self):
        self.r["bytes"] += 1
        self.assertEqual(assess(self.d)["pool_delta"], -1)

    def test_delayed_and_retry(self):
        self.r["bytes"] += 1
        for state in ("pending", "failed", "pending"):
            self.r["state"] = state
            self.assertEqual(assess(self.d)["first"], "pool")
        self.r.update(state="deleted", absent=False, settlement="finish")
        self.assertEqual(assess(self.d)["status"], "UNKNOWN")
        self.r.update(absent=True)
        self.assertEqual(assess(self.d)["status"], "PASS")

    def test_duplicate(self):
        self.d["objects"] *= 2
        self.assertEqual(assess(self.d)["status"], "UNKNOWN")

    def test_wrong_volume(self):
        self.d["binding"] = "v2"
        self.assertEqual(assess(self.d)["first"], "wrong_volume")

    def test_incomplete(self):
        self.d["objects"].clear()
        self.assertEqual(assess(self.d)["first"], "incomplete")

    def test_unknown(self):
        self.d["unknown"].append("prior")
        self.assertEqual(assess(self.d)["first"], "unknown")

    def test_carry(self):
        self.d["inventory"].append("A")
        self.d["objects"].append(dict(self.r, id="A", bytes=32))
        self.assertEqual(assess(self.d)["pool_delta"], -32)

    def test_realised(self):
        self.r.update(kind="parts", bytes=7)
        self.d["reserved"]["uploads"] = 13
        self.assertEqual(assess(self.d)["peak"], sum(demand(10, 1).values()))
        self.d["reserved"]["uploads"] = 20
        self.assertEqual(assess(self.d)["reservation_overlap"], 7)

    def test_disk(self):
        self.d["volumes"]["F"] = 10240*M
        self.assertEqual(assess(self.d)["first"], "disk")

    def test_double_charge(self):
        self.d["reserved"]["candidates"] = 256*M
        self.assertEqual(assess(self.d)["pool_delta"], 0)
