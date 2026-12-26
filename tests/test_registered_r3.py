"""Synthetic boundary regressions. Neither provisioning nor a deployment credential."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock,patch
from uuid import uuid4

from barlink_studio import volume as native
from barlink_studio.delivery import Delivery
from barlink_studio.accounts import Rejected
from barlink_studio.host_checks import Stopped
from barlink_studio.manual import Manual
from barlink_studio.closure import Isolation
import live_guard
from live_reject import match_writer
from registered_service import approved_volume


class Registration(TestCase):
    def setUp(self):
        self.account,self.run,self.epoch,self.key=(uuid4() for _ in range(4))
        key=uuid4()
        dbname="bl01_"+"7"*24
        v=native.Volume(key,Path("F:/")/("Barlink-Media-"+key.hex),
            {"disk":4,"guid":"test-device"},"5"*64,"identifier","marker")
        self.v=v
        self.plan=dict(database=dbname,release="2"*64,media=dict(binding=v.binding))
        self.paths=dict(cache=str(Path("F:/")/("Barlink-Cache-"+key.hex)),cache_id="native",
                        journal=str(Path("E:/")/("registry-"+self.run.hex)),
                        journal_id="native",marker_id="native")
        self.db=MagicMock()
        self.core=MagicMock(epoch=self.epoch,config=SimpleNamespace(instance=dbname))
        self.identity=(dbname,dbname,"studio_auth","studio_auth",16,self.epoch)
        self.roots=[(self.run,)]
        self.live=True
        self.opened=True
        self.volume=(v.filesystem,v.device,v.binding,"media")
        def query(q,params=()):
            obj=MagicMock()
            if "current_user" in q:obj.fetchone.return_value=self.identity
            elif "studio.volumes" in q:obj.fetchone.return_value=self.volume
            elif "SELECT run" in q:obj.fetchall.return_value=self.roots
            elif "SELECT opened" in q:obj.fetchone.return_value=(11,) if self.opened else None
            else:raise AssertionError(q)
            return obj
        self.db.execute.side_effect=query
        for m in [patch.object(native.Volume,"verify"),patch.object(native,"plain"),
                  patch.object(native,"file_id",return_value="native"),
                  patch("registered_service.registered_volume",return_value=v)]:
            m.start()
            self.addCleanup(m.stop)
        self.svc=Delivery(self.core,v,self.run)

    def attach(self):
        self.assertIs(self.v,approved_volume(self.plan,{},self.paths,str(self.run),
            [str(self.account)],lambda:self.live,lambda *_:None,lambda *_:None))

    def gate(self):
        return self.svc.gate(self.db,"mode",normal=True)

    def test_gate_native(self):
        self.attach()
        self.assertEqual(self.gate(),11)
        self.core.gate.assert_called_once_with(self.db,"mode",admitting=True)
        self.assertTrue(callable(self.v.allocation_gate))

    def test_unconfigured_and_revoked(self):
        with self.assertRaises(native.Refused):self.gate()
        self.attach()
        self.live=False
        with self.assertRaises(native.Refused):self.gate()

    def test_db_cluster_role_major_and_epoch(self):
        self.attach()
        old=self.identity
        for index in range(6):
            with self.subTest(index=index),self.assertRaises(native.Refused):
                self.identity=old[:index]+("another",)+old[index+1:]
                self.gate()

    def test_wrong_run_disabled_unregistered(self):
        self.attach()
        self.roots=[(uuid4(),)]
        with self.assertRaises(native.Refused):self.gate()
        self.roots=[(self.run,)]
        self.opened=False
        with self.assertRaises(Rejected):self.gate()
        self.volume=None
        with self.assertRaises(native.Refused):self.gate()

    def test_cache_or_journal_alias(self):
        self.paths["cache"]=str(self.v.root)
        with self.assertRaises(native.Refused):self.attach()

    def test_mismatched_marker(self):
        self.paths["marker_id"]="other"
        with self.assertRaises(native.Refused):self.attach()

    def test_wrong_execution(self):
        source=dict(kind="render",attempt="a",generation=9)
        fact=dict(id="f",size=4,sha="2"*64)
        record=dict(opened=dict(id="f",origin=source),entity=fact)
        self.assertEqual(match_writer(record,source,4),fact)
        for wrong in (dict(source,attempt="b"),dict(source,generation=8)):
            with self.assertRaises(Stopped):match_writer(record,wrong,4)

    def test_upload_partial_never_confirmed(self):
        source=dict(kind="upload",size=5,sha="2"*64)
        for size,content in [(0,"2"),(4,"2"),(5,"3")]:
            record=dict(opened=dict(origin=source,id="f"),entity=dict(id="f",size=size,sha=content*64))
            with self.assertRaises(Stopped):match_writer(record,source,5)

    def test_single_assignment_registry(self):
        self.doCleanups()  # exercise native NTFS checks without gate fixtures
        with TemporaryDirectory() as d:
            path=Path(d).resolve()/"receipt"
            data=dict(op="example",id="1",size=8)
            native.evidence(path,data)
            old=path.stat().st_ino
            native.evidence(path,data)
            self.assertEqual(path.stat().st_ino,old)
            with self.assertRaises(native.Refused):native.evidence(path,dict(data,id="2"))

    def test_unknown_profile_not_short_default(self):
        with self.assertRaises(Stopped):live_guard.host_window(dict(profile="typo"))
        self.assertEqual(live_guard.host_window({}),720)

    def test_manual_stop_order(self):
        order=[]
        host=Manual(None,None,None,None,None,None,
                    after_close=lambda core,old:order.append("recovery"))
        host.core=self.core
        host.pause=lambda:order.append("fence")
        def stop():
            order.append("inventory")
            raise Stopped("test")
        host.snapshot=stop
        def handlers():
            order.append("handlers")
            return Isolation(True,True,True,True,True),{}
        with self.assertRaisesRegex(Stopped,"test"):host.stopped(handlers)
        self.assertEqual(order,["fence","handlers","recovery","inventory"])
