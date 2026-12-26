"""Offline policy regression. No listeners, media writes, DB or credentials."""
import ssl
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from uuid import uuid4

import operator_console as console
from barlink_studio.secure_listener import listen, office_plan
from barlink_studio.lifecycle import queue_drafts
from barlink_studio.accounts import Rejected


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        self.data=dict(version="station/1",production=False,K2="pending",role="studio_auth",
                       endpoint="127.0.0.1",office=False,cache_mib=1344,channels=1,
                       instance="bl01_"+"1"*24,binding="a"*64,run=str(uuid4()),volume=str(uuid4()),
                       log_mib=16,seconds=216,driver_sha="a"*64,inputs_sha="b"*64,resource="local")

    def parse(self,**values):
        with patch.object(console,"load",return_value=dict(self.data,**values)):
            return console.profile(Path(__file__).resolve())

    def test_version(self):
        self.assertEqual(self.parse(),self.data)
        for values in (dict(version="station/0"),dict(override=True),dict(role="studio_migrate"),
                       dict(production=True),dict(K2="PASS"),dict(channels=2),dict(channels=True),
                       dict(endpoint="0.0.0.0"),dict(office=True),dict(office=0)):
            with self.subTest(values=values),self.assertRaises(ValueError):
                self.parse(**values)

    def test_hard_limits(self):
        for values in (dict(seconds=721),dict(log_mib=33),dict(cache_mib=1345),dict(seconds=True)):
            with self.assertRaises(ValueError):
                self.parse(**values)

    def test_wrong_volume_before_credentials(self):
        vol=Mock(purpose="test",binding="x"*64,volume_id=uuid4())
        credential=Mock()
        with self.assertRaises(ValueError):
            console.provision(self.data,self.data["instance"],self.data["run"],42000,vol,credential,None,None)
        credential.assert_not_called()

    def test_verified_inputs_snapshot(self):
        import hashlib
        import io
        import json
        cfg=self.parse(resource=str(Path(__file__).resolve().parent))
        vol=Mock(purpose="test",binding=cfg["binding"],volume_id=cfg["volume"])
        source=Mock()
        source.resolve.return_value=source
        source.is_file.return_value=True
        registered={"e"*64:dict(size=4096,role="VISUAL")}
        with patch.object(console,"tree_digest",return_value=cfg["driver_sha"]):
            for data in (registered,{"x":dict(size=1,role="VISUAL")},
                         {"d"*64:dict(size=True,role="NARRATION")},[],{"d"*64:dict(role="admin")}):
                raw=json.dumps(data).encode("ascii")
                cfg["inputs_sha"]=hashlib.sha256(raw).hexdigest()
                source.open.return_value=io.BytesIO(raw)
                provider=Mock(return_value="isolated")
                args=(cfg,cfg["instance"],cfg["run"],42000,vol,provider,Path.cwd(),source)
                if data==registered:
                    self.assertEqual(console.provision(*args)["approved"],data)
                    provider.assert_called_once_with(cfg["instance"],"studio_auth")
                else:
                    with self.assertRaises(ValueError):
                        console.provision(*args)
                    provider.assert_not_called()
            source.read_bytes.assert_not_called()

    def test_closed_front(self):
        cfg=office_plan("192.168.75.8","192.168.75.0/24",15884,18443)
        self.assertFalse(cfg["enabled"])
        for bad in (dict(rehearse=True,office=cfg),dict(rehearse=1),dict(rehearse="true")):
            with self.assertRaises(ValueError):
                with listen(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER),None,None,None,**bad):
                    self.fail("unexpected listener")

    def test_scan_bound(self):
        for n in (True,0,53,None,1.25):
            with self.assertRaises(Rejected):
                queue_drafts(None,n)

    def test_empty_scan(self):
        svc=Mock()
        db=Mock()
        from contextlib import nullcontext
        svc.core.transaction.return_value=nullcontext((db,"check"))
        db.execute.return_value.fetchone.return_value=None
        self.assertEqual(queue_drafts(svc),0)
        svc.gate.assert_called_once_with(db,"check",normal=True)
        sql=db.execute.call_args.args[0]
        for predicate in ("SKIP LOCKED","clock_timestamp()","12 hours","lease_until","input_refs",
                          "studio.snapshots","WRITING","RECEIVING","NOT o.exited"):
            self.assertIn(predicate,sql)
