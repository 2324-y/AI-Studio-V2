from unittest import TestCase
from release_window import Lease, plan, admit


class ReleaseWindow(TestCase):
    def test_groups(self):
        for group,cap in [("A",2400),("B",3000),("Mix",720)]:
            p=plan(group)
            self.assertEqual(p["host"],cap)
            self.assertRaises(ValueError,admit,p,p["opens"],0,0,cap+1,True)
            self.assertRaises(ValueError,admit,p,p["opens"],0,0,121,False)
            self.assertRaises(ValueError,admit,dict(p,group="bad"),p["opens"],0,0,90,False)

    def test_cross_old_limits(self):
        for g in ("A","B"):
            p=plan(g)
            self.assertEqual(admit(p,p["opens"],165,165,p["host"],True)["dispatch"],p["host"]-150)
            x=Lease((g,1),0,0,p["host"])
            for i in range(0,p["host"],60):
                self.assertGreater(x.observe((g,1),i,i,True,("unit",i)),0)
            t=p["host"]
            self.assertAlmostEqual(x.observe((g,1),t-.01,t-.01,True),.01)
            for n in (t,t+.01):
                self.assertRaises(ValueError,x.observe,(g,1),n,n,True)

    def test_no_revival(self):
        for bad in [("B",1,1,True),("A",1,1,False),("A",1,-1,True),("A",120,120,True)]:
            x=Lease("A",0,0,2400)
            x.observe("A",0,0,True,"read")
            x.observe("A",55,55,True,"read")
            x.observe("A",95,95,True,None)
            self.assertRaises(ValueError,x.observe,*bad)
            self.assertRaises(ValueError,x.observe,"A",100,100,True,"next")

    def test_retry_and_exit(self):
        p=plan("A")
        for cost in (449,451,1000):
            self.assertRaises(ValueError,admit,p,p["opens"],cost,cost,2400,True)
        self.assertRaises(ValueError,admit,p,p["stop"]-70,0,0,80,False)
        self.assertRaises(ValueError,admit,p,p["opens"],370,370,90,False)
        self.assertEqual(admit(p,p["stop"],2850,450,120,False,True)["first"],"budget")
