"""Focused, non-live R3 transfer and Janitor regressions."""
import ast
import json
import sys
from contextlib import nullcontext
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from barlink_studio import transfer as tr, dispatcher, janitor
from barlink_studio.accounts import Rejected
from barlink_studio.host_checks import Stopped
from barlink_studio.workers.cleanup import clean_one
from live_cleanup import cleanup_report

class Operation(TestCase):
    def setUp(self):
        owner,op=uuid4(),uuid4()
        self.start=datetime.now(timezone.utc)
        self.end=self.start+timedelta(seconds=1)
        self.until=self.end+timedelta(seconds=15)
        self.row=["INTENT",None,None,None,0,None,None,owner,7,dict(size=8,sha="1"*64),op]
        facts=dict(policy=tr.POLICY,owner=str(owner),version=7,length=8,sha="1"*64)
        self.log=[("intent",self.start,facts)]
        self.begin=("begin",self.start,dict(facts,method="POST",ranged=False))
        self.sent=("sent",self.end,dict(policy=tr.POLICY,boundary="http11_reused_tls",
                    sent=8,status=200,finished=True,commitment="2"*64))

    def active(self):
        self.row[:4]=["ACTIVE",self.start,None,self.until]
        self.log.append(self.begin)

    def sent_all(self):
        self.active()
        self.row[0],self.row[2],self.row[4]="SENT",self.end,8
        self.log.extend([("progress",self.end,{"sent":8}),self.sent])

    def test_intent_without_start(self):
        self.assertEqual(tr.interrupted(self.row,self.log,self.end),"VOID")
        self.log.append(self.begin)
        with self.assertRaises(Rejected):tr.interrupted(self.row,self.log,self.end)

    def test_two_intents_one_film_exited_epoch(self):
        db=MagicMock()
        run,epoch,retired,key,other=(uuid4() for _ in range(5))
        rows=[(key,retired,*self.row[:-1],op) for op in (self.row[-1],other)]
        cursor=db.execute.return_value
        cursor.fetchone.return_value=(epoch,False)
        cursor.fetchall.side_effect=[rows,self.log,self.log]
        cursor.rowcount=1
        with patch.object(tr,"now",return_value=self.end):
            result=tr.recover_operations(db,run,retired,epoch)
        self.assertEqual(result,[(self.row[-1],"VOID"),(other,"VOID")])
        self.assertEqual(sum("SET state='VOID'" in c.args[0] for c in db.execute.call_args_list),2)

    def test_requires_fence(self):
        for ready in (True,False):
            db=MagicMock()
            epoch=uuid4()
            db.execute.return_value.fetchone.return_value=(epoch,ready)
            with self.assertRaises(Rejected):
                tr.recover_operations(db,uuid4(),uuid4() if ready else epoch,epoch)

    def test_zero_sent_is_not_no_bytes(self):
        self.active()
        self.assertEqual(tr.interrupted(self.row,self.log,self.until),"UNCERTAIN")
        self.row[0],self.row[2]="UNCERTAIN",self.end
        self.log.append(("uncertain",self.end,dict(sent=0)))
        self.assertEqual(tr.interrupted(self.row,self.log,self.until),"UNCERTAIN")

    def test_wait_then_original_timeout(self):
        self.sent_all()
        self.assertEqual(tr.interrupted(self.row,self.log,self.end),"WAIT")
        self.assertEqual(tr.interrupted(self.row,self.log,self.until),"ABORTED")

    def test_lost_reply_same_settlement(self):
        self.sent_all()
        self.row[0],self.row[5],self.row[6]="SETTLED",self.end,self.row[-1]
        self.log.extend([("readback",self.end,dict(policy=tr.POLICY,owner=str(self.row[7]),version=7,
                         length=8,closed=True,reopened=True,commitment="2"*64)),
                         ("settled",self.end,dict(policy=tr.POLICY,sent=8)),
                         ("queued",self.end,dict(reason="download"))])
        for _ in range(2):
            self.assertEqual(tr.interrupted(self.row,self.log,self.until),"SETTLED")
        self.row[6]=uuid4()
        with self.assertRaises(Rejected):tr.interrupted(self.row,self.log,self.until)

    def test_evidence_missing_or_mixed(self):
        self.sent_all()
        for idx in range(len(self.log)):
            with self.assertRaises(Rejected):
                tr.interrupted(self.row,self.log[:idx]+self.log[idx+1:],self.until)
        self.log[1][2]["owner"]=str(uuid4())
        with self.assertRaises(Rejected):tr.interrupted(self.row,self.log,self.until)


class Scope(TestCase):
    def setUp(self):
        self.key,self.other,self.worker,self.epoch,self.lease=(uuid4() for _ in range(5))
        self.fact=dict(id="f",size=27,sha="b"*64)
        self.db=MagicMock()
        self.s=MagicMock()
        self.s.run=uuid4()
        self.s.volume.volume_id=uuid4()
        self.s.volume.binding="b"*64
        self.s.core.epoch=self.epoch
        self.s.core.transaction.side_effect=lambda:nullcontext((self.db,None))
        self.issuer=janitor.Issuer(self.s,self.worker,"a"*32,10,allowed={self.key:self.fact})

    def claim(self,eligible=True,wrong=False):
        candidates=[(self.other,"film",1,self.fact,None),(self.key,"film",2,
                    dict(self.fact,size=4) if wrong else self.fact,None)]
        def execute(q,args):
            cur=MagicMock()
            cur.fetchone.return_value=None
            if "SKIP LOCKED" in q:
                self.assertIn("id=ANY(%s::uuid[])",q)
                self.assertEqual(args[1],[self.key])
                cur.fetchall.return_value=[r for r in candidates if r[0] in args[1]]
            if "UPDATE studio.disposals" in q:self.assertEqual(args[-1],self.key)
            return cur
        self.db.execute.side_effect=execute
        with patch.object(janitor,"eligible",return_value=eligible),patch.object(
                janitor,"now",return_value=datetime.now(timezone.utc)):
            return self.issuer.claim()

    def test_mask_before_mutation(self):
        self.assertEqual(self.claim()["key"],str(self.key))
        self.assertEqual(sum("UPDATE studio.disposals" in c.args[0] for c in self.db.execute.call_args_list),1)

    def test_identity_mismatch_no_mutation(self):
        with self.assertRaises(Rejected):self.claim(wrong=True)
        self.assertFalse(any("UPDATE " in c.args[0].split("FOR UPDATE")[0] for c in self.db.execute.call_args_list))

    def test_wait_no_key(self):
        self.assertEqual(self.claim(False),{"waiting":True})
        self.assertEqual(clean_one(None,lambda *_:dict(waiting=True)),dict(waiting=True))

    def test_real_child_loop_waits(self):
        script=Path(__file__).resolve().parents[1]/"tools"/"cleanup_cpu.py"
        tree=ast.parse(script.read_bytes())
        node,=[n for n in tree.body if isinstance(n,ast.With)]
        code=compile(ast.Module(body=[node],type_ignores=[]),str(script),"exec")
        for done in range(3):
            result=[dict(state="DELETED")]*done
            mock=MagicMock(side_effect=result+[dict(waiting=True)])
            scope=dict(root=None,read_pin=lambda *_:nullcontext(),vol=MagicMock(purpose="test"),
                       d={"count":2},call=None,clean_one=mock)
            exec(code,scope)
            self.assertEqual(scope["result"],result)
            self.assertEqual(mock.call_count,min(done+1,2))

    def test_child_summary(self):
        for done in range(3):
            report=dict(credentialsAbsent=True,pid=41,result=[dict(state="DELETED")]*done,waiting=done<2)
            waits=[True] if done<2 else []
            self.assertEqual(cleanup_report(report,41,2,done,waits,{}),"waiting" if done<2 else "complete")
            for invalid in (dict(waiting=1),dict(pid=42),dict(credentialsAbsent=False),dict(result=[{"state":"UNKNOWN"}])):
                with self.assertRaises(AssertionError):cleanup_report(report|invalid,41,2,done,waits,{})
            with self.assertRaises(AssertionError):cleanup_report(report,41,2,done,waits,{self.key:1})

    def house(self,completed,total):
        self.db.execute.return_value.fetchall.side_effect=[[],[],[],[(self.key,self.fact)]]
        with patch.object(dispatcher,"queue_drafts"):
            return dispatcher.housekeeping(self.s,lambda *_:(frozenset(completed),total))

    def test_zero_progress_backoff(self):
        self.assertIs(self.house([],0),False)
        self.assertIs(self.house([self.key],27),True)
        for keys,n in (([],27),([self.other],27),([self.key],0)):
            with self.assertRaises(Stopped):self.house(keys,n)

    def test_unlink_receipt_gap(self):
        armed=datetime.now(timezone.utc)
        until=armed+timedelta(seconds=15)
        proof=janitor.unlink_proof(self.s,self.fact,2,self.worker,self.epoch,armed)
        events=[("deleting",armed,dict(proof,until=str(until))),("armed",armed,{})]
        def check(rows):
            self.db.execute.return_value.fetchall.return_value=rows
            return janitor.unlink_chain(self.db,self.s.run,self.key,self.lease,proof,until)
        self.assertIs(check(events),False)
        self.assertIs(check(events+[("unlinked",armed,proof)]),True)
        for field in ("generation","worker","epoch","binding","armed","entity"):
            with self.assertRaises(Rejected):check(events+[("unlinked",armed,dict(proof,**{field:None}))])

    def test_deleted_lost_response_is_read_only(self):
        row=(self.fact,27,2,2,self.lease,dict(bytes=27,generation=2,absent=True))
        for rows in ([row],[row],[],[row,row]):
            self.db.execute.return_value.fetchall.return_value=rows
            fn=lambda:janitor.verify_deleted(self.db,self.s.run,self.key,self.lease,self.fact,2)
            if len(rows)==1:fn()
            else:
                with self.assertRaises(Rejected):fn()
        self.assertTrue(all(c.args[0].startswith("SELECT")for c in self.db.execute.call_args_list))


class IntentFence(TestCase):
    def test_same_draft_lock_before_read(self):
        db=MagicMock()
        draft=uuid4()
        calls=[]
        def fetch(sql,args):
            calls.append((sql,args))
            cur=MagicMock()
            if "SELECT b.draft_id" in sql:
                cur.fetchone.return_value=(draft,)
            elif "DELETING" in sql:
                self.assertEqual(calls[-2][1],(str(draft),))
                self.assertIn("953",calls[-2][0])
                self.assertIn("d.origin=u.id",sql)
                self.assertEqual(args[1],draft)
                cur.fetchone.return_value=(1,)
            return cur
        db.execute.side_effect=fetch
        self.assertTrue(tr.deleting_source(db,uuid4(),uuid4()))
        self.assertIs(janitor.input_fence,tr.input_fence)

    def test_existing_intent_blocks_source(self):
        scope=Scope()
        scope.setUp()
        draft=uuid4()
        def query(sql,args):
            cur=MagicMock()
            cur.fetchone.return_value=None
            if "SKIP LOCKED" in sql:
                cur.fetchall.return_value=[(scope.key,"source",4,scope.fact,uuid4())]
            if "SELECT u.draft_id" in sql:cur.fetchone.return_value=(draft,)
            self.assertNotIn("UPDATE studio.disposals",sql)
            return cur
        scope.db.execute.side_effect=query
        def blocked(*args):
            self.assertEqual(scope.db.execute.call_args.args[1],(str(draft),))
            return False
        with patch.object(janitor,"eligible",side_effect=blocked),patch.object(janitor,"now"):
            self.assertEqual(scope.issuer.claim(),{"waiting":True})

    def test_deleting_blocks_only_new_intent(self):
        svc=MagicMock()
        db=MagicMock()
        db.execute.return_value.fetchone.return_value=None
        svc.core.transaction.side_effect=lambda:nullcontext((db,None))
        api=tr.Transfers(svc,15)
        now=datetime.now(timezone.utc)
        row=uuid4(),dict(size=45,sha="a"*64),now+timedelta(minutes=2),None,1,uuid4()
        with patch.object(api,"_film",return_value=row),patch.object(tr,"session_owner"),patch.object(
                tr,"now",return_value=now),patch.object(tr,"deleting_source",side_effect=[True,False]),patch.object(
                tr.time,"sleep") as delay:
            self.assertEqual(api.owner("tok",uuid4(),uuid4(),"intent"),dict(state="INTENT"))
            delay.assert_called_once()
        self.assertEqual(sum("INSERT INTO studio.transfers" in c.args[0]for c in db.execute.call_args_list),1)

    def test_no_reissue_after_error_or_unresolved(self):
        api=tr.Transfers(None,15)
        with patch.object(api,"_owner",side_effect=Rejected("closed"))as call:
            with self.assertRaises(Rejected):api.owner("tok",uuid4(),uuid4(),"intent")
            call.assert_called_once()
        with patch.object(api,"_owner",return_value=None),patch.object(tr.time,"monotonic",side_effect=[1,4]):
            with self.assertRaises(Rejected):api.owner("tok",uuid4(),uuid4(),"intent")
