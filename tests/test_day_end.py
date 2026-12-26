"""Offline transaction model only. No PG locking, real reboot or media is claimed."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from datetime import datetime, timezone
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4
import json
import re
import sqlite3

from barlink_studio.closure import Isolation
from barlink_studio.dispatcher import Lane
from barlink_studio.execution import ExitProof
from barlink_studio.host_checks import Stopped
from barlink_studio.manual import settle
from barlink_studio.recovery import reconcile
from live_batch import process_batch
from service_window import day_requested, interrupted_stop


SAFE = Isolation(True, True, True, True, True)


def moment(x):
    return datetime.fromtimestamp(x, timezone.utc)


class LocalRows:
    """Run the actual closure statements on an in-memory fixture. Translate PG syntax only."""
    def __init__(self):
        db = self.conn = sqlite3.connect(":memory:")
        db.create_function("regexp", 2, lambda pat, s: int(bool(re.fullmatch(pat,s or ""))))
        db.create_function("clock_timestamp", 0, lambda: 900)
        db.create_function("gen_random_uuid", 0, lambda: str(uuid4()))
        db.executescript("""
          CREATE TABLE batches(id PRIMARY KEY,state,quantity,number,owner_id,closed,cancel_id);
          CREATE UNIQUE INDEX owner_live ON batches(owner_id) WHERE closed IS NULL;
          CREATE TABLE targets(batch_id,ordinal,state,registration,registered_version,original_expiry,
                 pending_boot,plan_id,voice,boot_cancelled,review_reason);
          CREATE TABLE stages(id PRIMARY KEY,batch_id,ordinal,state,version,progress,retry_at,voice);
          CREATE TABLE candidates(id, batch_id,ordinal,task,target,attempt,generation,expiry,entity,receipt,
                  proof,state,reserved,binding);
          CREATE TABLE publications(id, target,generation,expiry);
          CREATE TABLE attempts(id,task_id,version,released,state);
          CREATE TABLE queue_runtime(singleton,boot,ready,epoch,started,panel_revision DEFAULT 0);
          CREATE TABLE boot_log(boot,started);
          CREATE TABLE worker_receipts(id);
          CREATE TABLE queue_events(batch_id,task_id,attempt_id,module_name,error_code,event,
                   ordinal,artifact_id,execute_version,original_expiry);
          INSERT INTO batches VALUES('a','RUNNING',4,1,'甲',NULL,NULL),('b','QUEUED',1,2,'乙',NULL,NULL);
          INSERT INTO targets(batch_id,ordinal,state,plan_id,voice) VALUES
            ('a',1,'WAITING','p1','v'),('a',2,'WAITING','p2','v'),('a',3,'WAITING','p3','v'),
            ('a',4,'WAITING','p4','v'),('b',1,'WAITING','p5','w');
          INSERT INTO stages SELECT plan_id,batch_id,ordinal,'PENDING',0,0,NULL,voice FROM targets;
          UPDATE stages SET state='RETRY',retry_at=913,version=1 WHERE id='p3';
        """)
        self.film(1)
        db.executescript("""
           ALTER TABLE attempts ADD COLUMN slot DEFAULT 1;
           ALTER TABLE batches ADD COLUMN accepted DEFAULT 10;
        """)
        def decode(cur, row):
            fields = {"epoch": UUID, "started": moment, "accepted": moment, "clock_timestamp()": moment}
            return tuple(fields[k[0]](v) if k[0] in fields else v for k,v in zip(cur.description,row))
        db.row_factory = decode

    def execute(self, sql, args=()):
        sql = re.sub(r" FOR UPDATE(?: OF [a-z,]+)?", "", sql.replace("studio.", ""))
        sql = sql.replace(" ~ ", " REGEXP ").replace("'false'::jsonb","'false'")
        sql = re.sub(r"(c[.](?:attempt|generation|receipt))::text", r"CAST(\1 AS TEXT)", sql)
        sql = sql.replace("SELECT FROM", "SELECT 1 FROM").replace("%s", "?")
        sql = sql.replace("RETURNING a.id,s.id,a.version", "RETURNING id,task_id,version")
        sql = sql.replace("UPDATE attempts a SET", "UPDATE attempts AS a SET")
        sql = sql.replace("UPDATE targets t SET", "UPDATE targets AS t SET")
        return self.conn.execute(sql, tuple(v.timestamp() if isinstance(v,datetime) else v for v in args))

    def film(self, n):
        plan = "p"+str(n)
        key = "asset"+str(n)
        self.execute("UPDATE stages SET state='DONE',version=1 WHERE id=?", (plan,))
        self.execute("""UPDATE targets SET state='VERIFIED',registration=?,registered_version=1,
                        original_expiry=259210 WHERE plan_id=?""", (key, plan))
        self.execute("INSERT INTO attempts(id,task_id,version,released,state) VALUES(?,?,1,1,'DONE')", (key, plan))
        self.execute("""INSERT INTO candidates(id,batch_id,ordinal,task,target,generation,expiry,state)
                       VALUES(?,'a',?,?,?,1,259210,'VALID')""", (key,n,plan,plan))
        self.execute("INSERT INTO publications VALUES(?,?,1,259210)", (key, plan))
        self.conn.commit()

    def all(self, sql):
        return self.execute(sql).fetchall()


class ClosingTests(TestCase):
    def setUp(self):
        self.db = LocalRows()
        self.addCleanup(self.db.conn.close)

    def close(self, **kw):
        with self.db.conn:
            settle(self.db, SAFE, {}, False, keep_queue=True, **kw)

    def test_partial_new_acceptance_no_replay(self):
        db = self.db
        db.film(2)
        self.close(day_end=True)
        self.assertEqual(db.all("SELECT state,closed FROM batches ORDER BY number"),
                         [("PARTIAL",900),("CANCELLED",900)])
        self.assertEqual(db.all("SELECT state,original_expiry,boot_cancelled FROM targets ORDER BY plan_id"),
                         [("VERIFIED",259210,None)]*2 + [("CANCELLED",None,None)]*3)
        self.assertFalse(db.all("SELECT * FROM attempts WHERE task_id='p5' OR NOT released"))
        self.assertFalse(db.all("SELECT * FROM stages WHERE state NOT IN ('DONE','REVOKED') OR retry_at IS NOT NULL"))
        prior = db.all("SELECT * FROM queue_events")
        self.close()
        self.assertEqual(db.all("SELECT * FROM queue_events"), prior)
        db.execute("INSERT INTO batches(id,state,quantity,number,owner_id,closed,cancel_id) VALUES('c','QUEUED',1,3,'乙',NULL,NULL)")
        self.close()
        self.assertEqual(db.all("SELECT id FROM batches WHERE closed IS NULL"), [("c",)])

    def test_exited_interrupted_target(self):
        db = self.db
        db.execute("INSERT INTO attempts(id,task_id,version,released,state) VALUES('old','p2',3,0,'ACTIVE')")
        db.execute("UPDATE stages SET version=3,state='ACTIVE' WHERE id='p2'")
        db.conn.commit()
        with self.assertRaises(Stopped):
            self.close(day_end=True)
        with db.conn:
            settle(db, SAFE, {"old": ExitProof("old",3,True,True,True)}, True,
                   keep_queue=True, day_end=True)
        self.assertEqual(db.all("SELECT released,state FROM attempts WHERE id='old'"), [(1,"REVOKED")])
        self.assertEqual(db.all("SELECT state FROM batches WHERE id='a'"), [("PARTIAL",)])
        self.assertFalse(db.all("SELECT id FROM batches WHERE closed IS NULL"))

    def test_indeterminate_publication(self):
        for sql in ("UPDATE targets SET state='READY' WHERE plan_id='p2'",
                    "UPDATE publications SET generation=2",
                    "UPDATE targets SET registration='unexpected' WHERE plan_id='p2'",
                    "UPDATE targets SET state='REVIEW' WHERE plan_id='p2'",
                    "UPDATE candidates SET expiry=1"):
            with self.subTest(sql=sql), self.assertRaises(Stopped):
                self.db.execute(sql)
                self.close(day_end=True)
            self.assertFalse(self.db.all("SELECT id FROM batches WHERE closed IS NOT NULL"))

    def test_new_boot_settlement_once(self):
        db = self.db
        epoch, boot = uuid4(), uuid4()
        db.execute("INSERT INTO queue_runtime VALUES(1,?,0,?,1,0)", (str(uuid4()),str(epoch)))
        db.conn.commit()

        @contextmanager
        def transaction():
            with db.conn:
                yield db, SimpleNamespace(mode="NORMAL", revision=1)

        def check(connection, mode):
            settle(connection, SAFE, {}, False, keep_queue=True, boot=boot)
            return True

        core = SimpleNamespace(transaction=transaction, epoch=epoch)
        result = reconcile(core, boot, moment(15), {}, before_ready=check)
        self.assertTrue(result["changed"])
        self.assertEqual(result["queue"], [])
        db.execute("UPDATE queue_runtime SET ready=0")
        self.assertFalse(reconcile(core,boot,moment(15),{},before_ready=check)["changed"])
        self.assertEqual(db.all("SELECT panel_revision FROM queue_runtime"), [(1,)])
        expected = [("VERIFIED",None,259210)]+[("BOOT_CANCELLED",900,None)]*4
        for _ in range(2):
            self.close()
            self.assertEqual(db.all("SELECT state,boot_cancelled,original_expiry FROM targets ORDER BY plan_id"),
                             expected)

    def test_maintenance_keeps_pristine_queue(self):
        db = self.db
        db.execute("UPDATE batches SET closed=30,state='PARTIAL' WHERE id='a'")
        self.close()
        self.assertEqual(db.all("SELECT id,state FROM batches WHERE closed IS NULL"), [("b","QUEUED")])
        self.assertFalse(db.all("SELECT * FROM queue_events"))

    def test_stop_signal_identity(self):
        with TemporaryDirectory() as tmp:
            b = Path(tmp).resolve()
            directory = b/"service-test"
            directory.mkdir()
            ready = dict(pid=3, origin="opaque", epoch="current")
            row = dict(ready, control=directory.name)
            prior = dict(closed=True, active=0, code=87, pid=3)
            for path, record in ((directory/"ready.json",ready), (directory/"exit.json",prior),
                                 (b/"pg1.receipt",prior), (b/"pg1.ready",row)):
                path.write_text(json.dumps(record), encoding="utf8")
            self.assertFalse(interrupted_stop(b, prior))
            signal = b/"pg1.request"
            signal.write_text(json.dumps(row), encoding="utf8")
            self.assertTrue(interrupted_stop(b, prior))
            signal.write_text(json.dumps(dict(row,epoch="other")), encoding="utf8")
            with self.assertRaises(ValueError):
                day_requested(b, "pg1", directory)

    def test_stop_while_second_target_runs(self):
        started = []
        stop = []
        def movie(*args):
            dest = args[10]
            started.append(dest.name)
            if len(started) == 2:
                stop.append(True)
            for name in ("cache-lease.json","cache-return.json"):
                (dest/name).write_bytes(b"{}")
        targets = [dict(number=n, plan=str(n), voice="v", pool=["s"]) for n in range(1,5)]
        frozen = dict(sha="x",targets=targets,versions=[],batch="a")
        with TemporaryDirectory() as tmp, \
                patch("live_batch.clocks",return_value=({"s":1},{})), patch("live_batch.idle"), \
                patch("live_batch.view",return_value=dict(pool=["s"])), patch("live_batch.plan_one",side_effect=lambda *a,begin:begin()), \
                patch("live_batch.retire_cache"), patch("live_batch.make_movie",side_effect=movie), \
                patch("barlink_studio.dispatcher.housekeeping"):
            root = Path(tmp).resolve()
            scratch = root/"scratch"
            scratch.mkdir()
            bid = uuid4()
            def fill(*args, **kw):
                (root/bid.hex/"frozen.bin").write_bytes(b"test")
                return frozen,{}
            with patch("live_batch.freeze",side_effect=fill):
                process_batch(Mock(),bid,None,None,dict(slot="test",tools={},approved={},scratch="s"),
                              Lane(lambda:True),None,Mock(),None,root,scratch,None,may_begin=lambda:not stop)
        self.assertEqual(started, ["target-01","target-02"])
