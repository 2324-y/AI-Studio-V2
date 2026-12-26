"""Isolated expired fixtures. No live handoff, credentials, listener, DB or video."""
import json, hashlib, tempfile, itertools
from pathlib import Path
from unittest.mock import patch, MagicMock
from contextlib import nullcontext
from types import SimpleNamespace as NS
from uuid import uuid4
from unittest import TestCase
from barlink_studio import closure as c
from barlink_studio.accounts import Rejected
from barlink_studio.host_checks import Stopped
import cache_plan as cp
import staff_grant as sg
import registered_service as service
from office_group import routes,deny_rule
from capacity_preview import demand as envelope
from live_io import hashfile
from registered_accounts import STAFF


def put(path,data):
    path.write_text(json.dumps(data,sort_keys=True),encoding="utf8")
    return hashfile(path)


class Cache(TestCase):
    def test_profiles(self):
        cap=(4096<<20)//cp.FRAME_BYTES
        self.assertEqual(cap,1380)
        self.assertEqual(envelope(1<<30,20,cache_mib=4096)["raw_cache"],4096<<20)
        for spans,expected in [([88,89,162,168,170,182,266],1125),([87,89,164,167,169,190,252],1118)]:
            need=dict(enumerate(spans))
            self.assertEqual(cp.demand({k:(n-1,n) for k,n in need.items()},need),expected)
            self.assertEqual(cp.fit(need,{},cap),[])
        self.assertEqual(cp.fit({1:400,2:800},{1:900,2:480},cap),[2,1])
        self.assertEqual(cp.fit({1:400,2:800},{1:500,2:800,3:80},cap),[])
        self.assertEqual(cp.fit({1:1380},{2:1380},cap),[2])
        with self.assertRaises(cp.InsufficientFrames):cp.fit({1:1381},{2:500},cap)
        for pair in ((0,101),(-1,3),(0,0),(0,False),(1.2,7)):
            with self.assertRaises(Stopped):cp.demand({1:pair},{1:100})
        with self.assertRaises(Stopped):cp.fit({1:900},{1:1400},cap)

    def test_reservation(self):
        for a,b,d,e in itertools.product(range(1,13),repeat=4):
            if d+e>14:continue
            old={1:d,3:e}
            need={1:a,2:b}
            if a+b>14:
                with self.assertRaises(cp.InsufficientFrames):cp.fit(need,old,14)
                continue
            remove=cp.fit(need,old,14)
            keep={k:v for k,v in old.items() if k not in remove}
            self.assertTrue(all(k not in need or n>=need[k] for k,n in keep.items()))
            self.assertLessEqual(sum((need|keep).values()),14)

    def test_unclaimed_only(self):
        good=c.Isolation(True,True,True,True,True)
        bid,task,key=uuid4(),uuid4(),uuid4()
        db=MagicMock()
        db.execute.return_value.fetchall.return_value=[(task,0)]
        db.execute.return_value.rowcount=1
        with patch.object(c,"head",return_value=(bid,"RUNNING")),patch.object(c,"occupied",return_value=False),patch("barlink_studio.execution.eligible",return_value=(task,0)) as el:
            c.reject_cache_demand(db,bid,1,key,1381,1380,good)
            calls=db.execute.call_args_list
            self.assertEqual(calls[-1].args[1],(bid,task,None,'cache_capacity','cache_rejected',1,key,0,None))
            self.assertIn("NOT EXISTS(SELECT FROM studio.attempts",calls[0].args[0])
            self.assertIn("FOR UPDATE OF t,s",calls[0].args[0])
            self.assertIn("SET state='FAILED'",calls[1].args[0])
            db.reset_mock()
            with self.assertRaises(Rejected):c.reject_cache_demand(db,bid,1,key,1380,1380,good)
            with self.assertRaises(Rejected):c.reject_cache_demand(db,bid,1,key,1381,1380,None)
            db.execute.assert_not_called()
            el.return_value=(task,1)
            with self.assertRaises(Rejected):c.reject_cache_demand(db,bid,1,key,1381,1380,good)
            self.assertEqual(db.execute.call_count,1)

    def test_two_targets(self):
        import live_batch as batch
        # Exercise the handler using only fake stage boundaries and temporary, empty files.
        with tempfile.TemporaryDirectory() as home:
            root=Path(home).resolve()
            scratch=root/'cache'
            scratch.mkdir()
            bid=uuid4()
            keys=[str(uuid4()),str(uuid4())]
            frozen=dict(sha=hashlib.sha256(b'test').hexdigest(),versions=[dict(id='v',i=1),dict(id='a',i=0,suffix='wav')],
                targets=[dict(plan=k,voice='a',pool=['v'],number=i+1) for i,k in enumerate(keys)])
            def freeze(*a,**kw):
                (root/bid.hex/'frozen.bin').write_bytes(b'test')
                return frozen,[]
            def plan(*a,**kw):
                dest=a[9]
                sel=put(dest/'selected.json',dict(spans={'v':[0,1381]}))
                d=put(dest/'analysis-scope.json',{'pool':[{'version':'v'}]})
                put(dest/'analysis.json',dict(slot='analysis',selection=sel,
                    inputs={'scope':d},scope=hashfile(dest/'frozen.bin')))
            log=MagicMock()
            lane=NS(stopping=NS(is_set=lambda:False),valid=lambda:True,take=lambda *a,**kw:nullcontext())
            svc=NS(volume=NS(free=lambda:100<<30),gate=MagicMock(),core=NS(transaction=lambda:nullcontext((None,None))))
            cfg=dict(profile='registered-acceptance/1',approved=None,bindings={},tools={'ffmpeg':('unused',),'ffprobe':('unused',)},asr_work=str(root),registration={'access':STAFF},cache_mib=4096)
            with patch.object(batch,'freeze',freeze),patch.object(batch,'clocks',return_value=({'v':NS(clock=NS(pts=range(1381)))},None)),patch.object(batch,'plan_one',plan),patch.object(batch,'make_movie',wraps=batch.make_movie) as produce,patch.object(batch,'reject_cache_demand') as declined,patch.object(batch,'finalize',return_value='FAILED') as done,patch.object(batch,'idle',return_value=True),patch('barlink_studio.dispatcher.housekeeping',return_value=False):
                batch.process_batch(svc,bid,None,None,cfg,lane,None,log,(None,)*5,root,scratch,None,safety=lambda:object())
                self.assertEqual((produce.call_count,declined.call_count,done.call_count),(2,2,1))
                self.assertEqual([str(q.args[3]) for q in declined.call_args_list],keys)
                self.assertEqual(log.call_args.kwargs['state'],'FAILED')
                self.assertEqual(list(scratch.iterdir()),[])


class Staff(TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root=Path(td.name).resolve()
        site_name='site-0000000000000000-staff-000000000000'
        b=self.base=root/'RELEASE-03'/site_name
        (b/'public').mkdir(parents=True)
        self.runtime=root
        self.release=put(root/'release.json',{'synthetic':True})
        self.change='R03-NO-AUTH'
        self.terms=dict(host=18000,since=10000,until=33000,budget=21500,reserve=300)
        self.start=10500
        self.spent=110.5
        self.slot='pg123'
        self.run=str(uuid4())
        self.binding='2'*64
        self.site=dict(version="office-peers/1",enabled=True,access=STAFF,session=site_name,
            since=10000,until=33000,change=self.change,interface=8,network='10.198.97.0/24',
            address='10.198.97.200',upstream=19843,external=18443,origin='https://10.198.97.200:18443',
            peers=['10.198.97.10','10.198.97.20'],approved_peers=['10.198.97.10','10.198.97.20'],
            program='b'*64,leaf_der='c'*64,issuer_der='d'*64,cert_file='e'*64,
            rule_name='BLV2-'+self.change+'-Allow',deny_name='BLV2-'+self.change+'-Block',
            peer_exception='staff-explicit/1',adapter='fake',exe='fake',profile='Public')
        self.site_pin=p=put(b/'public/office.json',self.site)
        self.tech=put(b/'technical.json',dict(server='MATCH',K2='pending',production=False,decoded=1,frames=1))
        self.pins=dict(site=p,technical=self.tech)
        for k in sg.DECISIONS:
            doc=dict(id='synthetic-'+k,kind=k,scope=STAFF,change=self.change,decision='APPROVED',
                run=self.run,binding=self.binding,release=self.release,site_pin=p,since=9999,until=33100)
            if k=='k2_approval':doc.update(standard='external-k2/1',evidence_sha256=self.tech)
            else:doc.update(limits=self.terms)
            self.pins[k]=put(b/(k+'.json'),doc)
        self.plan=dict(profile='registered-plan/1',database='synthetic',release=self.release,
           media={'binding':self.binding},production=False,enabled=False,K2='pending',channels=1,
           tree_mib=2048,render_lease=50,cache_mib=4096)
        self.data=dict(access=STAFF,plan=self.plan)
        self.boot=dict(access=STAFF,version='BOOT-R2/1',production=False,K2='pending',
            scope='registered-acceptance/1',change=self.change,files={'release.json':self.release},
            instance='synthetic',run=b.name,issued=621355968000000000+10000*10**7,
            expires=621355968000000000+33000*10**7,cache_mib=4096)
        rule=routes(self.site)[2]
        self.observed=dict(site_pin=p,checked=True,conflicts=[],rule_store_match=True,
            firewall_enforced=True,at=10499,rule_id=rule['name'],effective_rule=rule,
            block_id=self.site['deny_name'],effective_block=deny_rule(self.site,rule))

    def build(self):
        b=self.base
        master=sg.endorsement(b,self.pins,self.data,self.boot,self.run,self.terms,self.change)
        put(b/'permit.json',master)
        auth=put(b/'acceptance.json',master)
        lock=put(b/'lock.json',dict(run=b.name,auth=auth,issued=master['issued'],expires=master['expires']))
        cap=self.terms['host']
        w=sg.bounds(self.terms,self.start,cap,self.spent)
        self.assertEqual(w.cutoff-self.start,cap-168)
        raw=dict(action='start',scope=self.boot['scope'],run=self.run,binding=self.binding,
            lock=lock,ledger='3'*64,monitor=b.name,instance='synthetic',release=self.release,
            slot=self.slot,start=self.start,seconds=cap,cutoff=w.cutoff,end=w.expires)
        draft,group,extra,terms,owner,w=sg.bind_execution(raw,self.data,b,master,self.pins,
            self.start+1,cap,self.spent,self.observed,auth,'a'*64)
        gate=sg.issue_slot(draft,self.data,group,owner,master,w,extra,
            put(b/(self.slot+'.activation'),extra),put(b/(self.slot+'.terms'),terms))
        permit=put(b/(self.slot+'.grant'),gate)
        put(b/(self.slot+'.deadline'),dict(terms,grant=permit,pool={}))
        return dict(profile=self.boot['scope'],production=False,K2='pending',approved=None,relay=False,
            log=str(b),registration=self.data,office_group=group,render_lease=50,cache_mib=4096,
            permit=permit,**{k:gate[k] for k in ('instance','run','binding','slot','monitor','end','model_pin','lock')})

    def verify(self,config):
        with patch.object(service,'__file__',str(self.runtime/'repo/tools/registered_service.py')):
            return service.scoped_window(config,clock=lambda:self.start+3)

    def test_authorized_path(self):
        cfg=self.build()
        self.assertEqual(self.verify(cfg).cutoff,28332)
        for k,v in dict(production=True,K2='PASS',pool_pin='x',single_trial=True,
                        cache_mib=1344,registration=dict(self.data,new_orders=True)).items():
            with self.subTest(field=k),self.assertRaises(Stopped):self.verify(dict(cfg,**{k:v}))
        (self.base/(self.slot+'.charge')).touch()
        with self.assertRaises(Stopped):self.verify(cfg)

    def test_report_substitution(self):
        cfg=self.build()
        (self.base/'technical.json').write_bytes(b'{}')
        with self.assertRaises(Stopped):self.verify(cfg)
        with self.assertRaises(Stopped):self.build()

    def test_denials(self):
        with self.assertRaises(Stopped):sg.bounds(self.terms,self.start,1410,self.spent)
        with self.assertRaises(Stopped):sg.bounds(self.terms,self.start,18000,3201)
        self.observed['at']=self.start-11
        with self.assertRaises(Stopped):self.build()
        self.observed['at']=self.start
        self.observed['effective_rule']['remote']=['10.198.97.10']
        with self.assertRaises(Stopped):self.build()
        self.observed['effective_rule']=routes(self.site)[2]
        self.boot['trial']={}
        with self.assertRaises(Stopped):self.build()
        del self.boot['trial']
        self.pins['k2_approval']=self.pins['opening_approval']
        with self.assertRaises(Stopped):self.build()


class Registration(TestCase):
    def test_limit(self):
        from barlink_studio import accounts
        self.assertEqual(accounts.USER_LIMIT,99)
        for seats in (98,99,100):
            db=MagicMock()
            operations=[]
            def execute(sql,params=()):
                operations.append(sql.strip())
                return NS(fetchone=lambda:(seats,) if 'count(*)' in sql else (uuid4(),))
            db.execute.side_effect=execute
            api=accounts.Accounts(None,None)
            api._transaction=lambda:nullcontext(db)
            with patch.object(accounts,"encode_password",return_value="unusable"):
                if seats==98:api.register('fixture','not-a-credential')
                else:
                    with self.assertRaisesRegex(Rejected,'full'):api.register('fixture','not-a-credential')
            self.assertIn("pg_advisory_xact_lock(164027, 2)",operations[0])
            self.assertIn("role='user' AND cancelled_at IS NULL",operations[1])
            self.assertEqual(sum(s.startswith("INSERT INTO studio.accounts") for s in operations),int(seats==98))
