import unittest
from barlink_studio.submission import narration_order, targets
from barlink_studio.host_checks import Stopped
from live_guard import bounded, host_window, resource
from barlink_studio.capacity import pool, Limits
from barlink_studio.volume import Refused
from types import SimpleNamespace


class ScaleChecks(unittest.TestCase):
    def test_order_independent_of_asset_id(self):
        inputs=[(19-n, 'voice'+str(n), 'NARRATION', 10*n) for n in range(20)]
        rows=sorted(inputs+[(41,'v','VISUAL',5)])
        self.assertEqual(targets(narration_order(rows),20),[r[1]for r in inputs])
        self.assertEqual(targets(narration_order(rows[:1]),20),['voice19']*20)

    def test_no_implicit_extension(self):
        self.assertEqual(host_window({}),720)
        with self.assertRaises(Stopped):
            bounded(1801,1800)
        with self.assertRaises(Stopped):
            host_window(dict(run_cap=1800,group='ordinary',slot='pg2',log='.',monitor='wrong'))

    def test_unfulfilled_reservations(self):
        class DB:
            def execute(self,*_):return self
            def fetchone(self):return (10,)
        v=SimpleNamespace(filesystem='one',bound=lambda db:None,volume_id=1,free=lambda:1024+20)
        lim=Limits(4,10,1024,4)
        self.assertEqual(pool(DB(),v,lim),20)
        with self.assertRaises(Refused):
            pool(DB(),v,lim,1)

    def test_gate_evidence_loss(self):
        from live_guard import RenderWindow
        from datetime import datetime,timezone
        t=datetime.now(timezone.utc).isoformat()
        grant=dict(until=t,budget=t,window_ms=1000)
        state=[True]
        w=RenderWindow(grant,1,lambda:state[0],clock=lambda:1.1)
        self.assertTrue(w.valid())
        state[0]=False
        self.assertFalse(w.valid())
        state[0]=True
        self.assertFalse(w.valid())
