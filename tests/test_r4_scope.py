"""Restricted commissioning differs from staff operation only under a pinned grant."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4
from pathlib import Path
import sys

class Scope(TestCase):
    def setUp(self):
        tools = str(Path(__file__).resolve().parents[1]/"tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
            self.addCleanup(sys.path.remove, tools)
        from registered_service import Restrict
        self.users=[uuid4(),uuid4()]
        self.volume=SimpleNamespace(volume_id=uuid4())
        self.rows=[(uuid4(),str(i)*64,"VISUAL" if i else "NARRATION",i+100) for i in range(4)]
        self.body=dict(assets=[dict(version=str(r[0])) for r in self.rows],targets=[{}])
        self.data=dict(owners=list(map(str,self.users)),allowed_inputs={d:[r,s] for _,d,r,s in self.rows},new_orders=True)
        self.guard=Restrict(dict(registration=self.data),self.volume)
        self.db=Mock()
        self.db.execute.return_value.fetchall.return_value=self.rows
        self.draft=uuid4()

    def test_scope_and_time(self):
        a,b=self.users
        g=self.guard
        self.assertFalse(g(self.db,a,self.draft,1,self.body))
        g.ready=10
        self.assertTrue(g(self.db,a,self.draft,1,self.body))
        self.assertFalse(g(self.db,b,self.draft,1,self.body))
        with patch("time.monotonic_ns",return_value=720_000_000_010):
            self.assertFalse(g(self.db,b,self.draft,2,self.body))
        with patch("time.monotonic_ns",return_value=720_000_000_011):
            self.assertTrue(g(self.db,b,self.draft,2,self.body))
            self.assertFalse(g(self.db,a,self.draft,2,self.body))
            self.assertFalse(g(self.db,b,self.draft,3,self.body))

    def test_full_inputs_only(self):
        g=self.guard
        g.ready=1
        a=self.users[0]
        self.assertFalse(g(self.db,a,self.draft,1,dict(self.body,targets=[{},{}])))
        self.rows[-1]=(*self.rows[-1][:-1],999)
        self.assertFalse(g(self.db,a,self.draft,1,self.body))

    def test_retrieval_only(self):
        from registered_service import Restrict
        self.data["new_orders"]=False
        g=Restrict(dict(registration=self.data),self.volume)
        g.ready=1
        self.assertFalse(g(self.db,self.users[0],self.draft,1,self.body))
        self.assertEqual(self.volume.restricted_inputs,{})
