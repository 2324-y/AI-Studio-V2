import unittest
from types import SimpleNamespace

from capacity_preview import M, LIMIT, MARGIN, demand
from release_pool import TEMPORARY, authorise, charge
from barlink_studio.capacity import pool, Limits
from barlink_studio.volume import Refused


class Shared(unittest.TestCase):
    def setUp(self):
        self.scope = demand(100, 2)
        self.used = TEMPORARY-sum(self.scope.values())
        self.free = dict.fromkeys("CDEF", 80000*M)
        self.policy = dict(version="shared/1", purpose="RELEASE-02", monitor="lab",
                           limit=TEMPORARY, expires=100, unknown=[], binding="v", production=False)
        self.vol = SimpleNamespace(purpose="test", binding="v")

    def decide(self, actual=None, inputs=0, films=0):
        return charge(self.used, self.scope, actual or {}, dict(inputs=inputs, films=films),
                      self.free, limit=TEMPORARY)

    def test_boundary(self):
        self.assertTrue(self.decide()["ok"])
        self.used += 1
        self.assertFalse(self.decide()["ok"])

    def test_physical(self):
        self.free["D"] = MARGIN+self.scope["pg_including_wal"]+self.scope["exit"]-1
        self.assertFalse(self.decide()["ok"])

    def test_partial_and_released(self):
        self.assertFalse(self.decide(dict(outside=1))["ok"])
        self.assertTrue(self.decide(dict(parts=50), 150)["ok"])
        self.assertEqual(self.decide(dict(parts=50), 200)["overlap"], 50)
        self.assertFalse(self.decide(dict(parts=50), 200)["ok"])

    def test_prior_sample_not_credit(self):
        self.used += 5*1024**3
        self.assertEqual(self.decide(dict(saved=2))["spare"], -5*1024**3)

    def test_policy(self):
        authorise(self.policy, self.vol, "lab", 99)
        for k, v in dict(purpose="all", monitor="next", limit=0, expires=99,
                         unknown=["unresolved"], binding="other", production=True).items():
            with self.assertRaises(ValueError):
                authorise(dict(self.policy, **{k:v}), self.vol, "lab", 99)

    def test_default_and_recovery(self):
        db = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: (0,)))
        v = SimpleNamespace(free=lambda: 90000*M, bound=lambda _: None, filesystem="fs",
                            volume_id="id", query={"limit": TEMPORARY})
        limits = Limits(256*M,1024*M,MARGIN,8*M)
        self.assertEqual(pool(db,v,limits,LIMIT), 0)
        with self.assertRaises(Refused):
            pool(db,v,limits,LIMIT+1)
        def deny(*_):
            raise Refused("space")
        v.allocation_gate = deny
        with self.assertRaises(Refused):
            pool(db,v,limits,writing=True)
        self.assertEqual(pool(db,v,limits), 0)
