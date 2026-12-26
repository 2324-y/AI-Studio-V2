"""Local stop race, immutable configuration, bounded log, operation replay."""
import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, MagicMock, patch
from uuid import uuid4
from barlink_studio import dispatcher as d
from barlink_studio.accounts import Rejected
from barlink_studio.delivery import Delivery
from barlink_studio.host_checks import Stopped
from live_io import Observer, safe_fields, M
from station_policy import authorize
from operator_console import load, provision


class StationR2(TestCase):
    def test_stop_between_loop_and_lane(self):
        def check():
            lane.stopping.set()
            return True
        lane=d.Lane(check)
        log=Mock()
        with patch.object(d,"housekeeping") as work:
            d.serve(None,lane,None,None,None,lambda:False,log)
        work.assert_not_called()
        self.assertIsNone(lane.deadline)
        self.assertFalse(lane.lock.locked())
        log.assert_called_once_with("drained_before_poll")

    def test_guard_failure_not_drain(self):
        def check():
            lane.stopping.set()
            return False
        lane=d.Lane(check)
        with self.assertRaises(Stopped):
            d.serve(None,lane,None,None,None,lambda:False,Mock())

    def test_housekeeping_failure_propagates(self):
        lane=d.Lane(lambda:True)
        with patch.object(d,"housekeeping",side_effect=Stopped("failure")),self.assertRaisesRegex(Stopped,"failure"):
            d.serve(None,lane,None,None,None,lambda:False,Mock())

    def test_log_cap_preserves_first(self):
        obs=MagicMock(pid=123,log_limit=1)
        log=obs.control.__truediv__.return_value
        log.stat.return_value.st_size=M-10
        with patch("live_io.add") as write,self.assertRaises(Stopped):
            Observer.tick(obs,"attempt")
        write.assert_not_called()

    def test_disk_full_not_silent(self):
        obs=MagicMock(pid=123,log_limit=1)
        obs.control.__truediv__.return_value.stat.return_value.st_size=0
        with patch("live_io.add",side_effect=OSError(28,"disk full")),self.assertRaises(OSError):
            Observer.tick(obs,"attempt")

    def test_nested_redaction(self):
        raw={k:"sensitive" for k in ("Password","cookie","X-CSRF-Token","secret","pin","session","lease","auth")}
        safe=safe_fields({"a":[raw],"lease_sha256":"abc"})
        self.assertNotIn("sensitive",json.dumps(safe))
        self.assertEqual(safe["lease_sha256"],"abc")

    def test_deadline_and_config(self):
        cfg={"run":"here"}
        rule=dict(version="operator/2",transport="loopback-pair",profile=cfg,until=101,code="a",
                  permit="x",owner={},provider="private-pipe/1")
        authorize(rule,cfg,30,70)
        for options in [(rule,cfg,31,70),(rule,{},0,20),(rule,cfg,0,True),
                        (dict(rule,until=True),cfg,0,20),(dict(rule,transport="office"),cfg,0,20)]:
            with self.assertRaises(ValueError):
                authorize(*options)

    def test_duplicate_keys(self):
        file=Mock()
        file.stat.return_value.st_size=14
        file.resolve.return_value=file
        file.read_bytes.return_value=b'{"a":1,"a":2}'
        with self.assertRaises(ValueError):
            load(file)

    def test_replaced_or_missing_input(self):
        volume=Mock(purpose="test",binding="x",volume_id=uuid4())
        cfg=dict(instance="here",run="now",volume=str(volume.volume_id),binding="x",driver_sha="a",
                 inputs_sha=hashlib.sha256(b"{}").hexdigest())
        source=Mock()
        source.resolve.return_value=source
        provider=Mock()
        from io import BytesIO
        for exists in (True,False):
            source.is_file.return_value=exists
            source.open.return_value=BytesIO(b'{"x":1}')
            with patch("operator_console.tree_digest",return_value="a"),self.assertRaises(ValueError):
                provision(cfg,"here","now",7777,volume,provider,None,source)
        provider.assert_not_called()

    def test_commit_lost_reply_lookup(self):
        db=Mock()
        run,op=uuid4(),uuid4()
        svc=Mock(run=run)
        db.execute.return_value.fetchone.side_effect=[None,(run,"fp"),(run,"fp"),(run,"other")]
        self.assertFalse(Delivery._previous(svc,db,op,"fp"))
        self.assertTrue(Delivery._previous(svc,db,op,"fp"))
        self.assertTrue(Delivery._previous(svc,db,op,"fp"))
        with self.assertRaises(Rejected):
            Delivery._previous(svc,db,op,"fp")
