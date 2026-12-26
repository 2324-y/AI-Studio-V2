import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
from barlink_studio.host_checks import Stopped
from barlink_studio.frame_clock import decode_clock, MappingUnknown
from barlink_studio.volume import Refused
from barlink_studio.media_probe import Probe
from barlink_studio.cut_bridge import check_contributions
from barlink_studio.dispatcher import Lane
from live_guard import RenderWindow, bounded, resource, same_prefix, require_returned
from live_sources import validate_movie


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.time=0.
        self.start=datetime.now(timezone.utc)
        self.grant=dict(window_ms=2000,attempt="a",batch="b",until=self.at(2),budget=self.at(6))
        self.ok=True
        self.guard=RenderWindow(self.grant,0,lambda:self.ok,lambda:self.time)
        self.ack=dict(self.grant,until=self.at(3))

    def at(self,d):
        return (self.start+timedelta(seconds=d)).isoformat()

    def test_deadline_no_revival(self):
        self.time=2.
        self.assertFalse(self.guard.valid())
        with self.assertRaises(Stopped):
            self.guard.accept(1,1.,self.ack)

    def test_progress_bounded(self):
        self.time=1.
        self.guard.accept(4,1.,self.ack)
        self.time=2.8
        self.assertTrue(self.guard.valid())
        for x,y in [(4,self.ack),(8,dict(self.ack,attempt='x')),(8,dict(self.ack,until=self.at(7)))]:
            with self.assertRaises(Stopped):
                self.guard.accept(x,2.5,y)
        self.time=3.
        self.assertFalse(self.guard.valid())

    def test_loss_is_sticky(self):
        self.ok=False
        self.assertFalse(self.guard.valid())
        self.ok=True
        self.assertFalse(self.guard.valid())

    def test_resource_and_limits(self):
        for n in (0,True,6145):
            with self.assertRaises(Stopped):bounded(n,6144)
        s=dict(cpu=12,freeF=11*1024**3,gpuFreeMiB=4000,availMiB=8000,commitFreeMiB=8800,
               tempC=48,encoder=0,disk0ReadBps=0,disk0WriteBps=0,disk1ReadBps=0,disk1WriteBps=0,volume=True)
        self.assertTrue(resource(s))
        for change in [dict(freeF=23),dict(cpu=91),dict(volume=False),dict(tempC=82)]:
            self.assertFalse(resource(dict(s,**change)))

    def test_stop_drains_without_new_work(self):
        lane=Lane(lambda:self.ok)
        lane.stopping.set()
        with self.assertRaises(Stopped),lane.take(12):pass
        with lane.take(12,cleanup=True):self.assertTrue(lane.valid())
        self.ok=False
        with self.assertRaises(Stopped),lane.take(12,cleanup=True):pass

    def test_cache_pin(self):
        with TemporaryDirectory()as raw:
            d=Path(raw).resolve();p=d/'target-01';p.mkdir()
            data=json.dumps(dict(keys=['a']))
            (p/'cache-lease.json').write_text(data)
            read=lambda f:json.loads(f.read_bytes())
            with self.assertRaises(Stopped):require_returned(d,read,'a')
            (p/'cache-return.json').write_text(data)
            require_returned(d,read,'a')

    def test_cache_mismatch(self):
        self.assertEqual(same_prefix([[0,0,'d']],[[0,0,'d'],[1,20,'f']]),1)
        for bad in ([1,0,'d'],[0,20,'d'],[0,0,'e']):
            with self.assertRaises(Stopped):same_prefix([[0,0,'d']],[bad])

    def test_alias_cannot_borrow(self):
        from barlink_studio.accounts import Rejected
        s=dict(pool=[dict(version='a',sha256='x'),dict(version='b',sha256='x')])
        with self.assertRaises(Rejected):check_contributions(s,[[('a',7),('b',9)]],{('x',9)})
        with self.assertRaises(Rejected):check_contributions(s,[[('other',2)]],set())
        check_contributions(s,[[('b',10)]],{('x',9)})

    def test_corrupt_clock(self):
        for bad in (b'bad',b'{}'):
            with self.assertRaises(MappingUnknown):decode_clock('v','f'*64,bad,clean_exit=True)

    def test_rotation_edit_and_samples(self):
        from fractions import Fraction
        c=SimpleNamespace(pts=(0,20),unit=Fraction(1,600),rotation=270,width=1920,height=1080,tail=40,proof=None,stream=0)
        m=dict(format='hvc1',cttsVersion=0,movie=[600,40],trackDuration=40,edits=[[40,0,65536]],media=[600,40])
        r=dict(meta=m,stream=dict(duration_ts=40),sampleClock=[[0,0,20],[20,20,20]])
        packets=[dict(pts=n,dts=n-40,pos=n,size=2,flags='___',stream_index=0)for n in c.pts]
        frames=[dict(pts=n,pkt_pos=n,pkt_size=2,stream_index=0)for n in c.pts]
        def check():validate_movie(c,r,packets,dict(frames=frames))
        check()
        c.rotation=180
        with self.assertRaises(Stopped):check()
        c.rotation=270
        m['edits'][0][1]=1
        with self.assertRaises(Stopped):check()
        m['edits'][0][1]=0
        frames[-1]['pkt_pos']=1
        with self.assertRaises(Stopped):check()

    def test_damage_and_unsupported_track(self):
        class Damaged(Probe):
            def __init__(self):pass
            def call(self,name,args,budget=262144):
                raise Refused("decode")
        with self.assertRaises(Refused):
            Damaged().inspect(Path(__file__).resolve(),"VISUAL","mov",60)
