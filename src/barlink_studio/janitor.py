"""Core issuer. Each worker instance receives one exact object, never a directory."""
import hmac
import json
import math
from uuid import UUID, uuid4
from datetime import timedelta

from .accounts import Rejected
from .accepted_inputs import finish_input
from .admission import ensure, identifier
from .auth_api import unique_fields
from .delivery import event, now, input_fence
from .lifecycle import eligible, reconcile_draft


class Issuer:
    def __init__(self, service, worker, bearer, seconds, *, allowed=None):
        ensure(type(worker) is UUID and type(bearer) is str and bearer.isascii() and len(bearer)>=32)
        ensure(type(seconds) is int and 1 <= seconds <= 300)
        self.service, self.worker, self.bearer = service, worker, bearer
        ensure(allowed is None or type(allowed) is dict and all(
            type(v) is dict and set(v)=={"id","size","sha"} and type(v["size"]) is int and v["size"]>0
            and type(v["id"]) is str and v["id"] and type(v["sha"]) is str and len(v["sha"])==64
            for v in allowed.values()))
        self.allowed = {} if allowed is None else {k: dict(v) for k,v in allowed.items()}
        ensure(all(type(k) is UUID for k in self.allowed))
        self.window = timedelta(seconds=seconds)

    def handle(self, peer, credential, body):
        try:
            ensure(peer == "127.0.0.1" and type(credential) is str and credential.isascii()
                   and hmac.compare_digest(credential, self.bearer) and type(body) is bytes and len(body)<=4096)
            msg = json.loads(body.decode(), object_pairs_hook=unique_fields)
            ensure(set(msg) == {"worker","op","data"} and identifier(msg["worker"]) == self.worker)
            op, data = msg["op"], msg["data"]
            ensure(type(data) is dict)
            if op == "claim" and not data:
                return 200, self.claim()
            ensure(op in ("arm","unlinked","removed","failed") and set(data) == {"key","lease","generation"})
            ensure(type(data["generation"]) is int and data["generation"] > 0)
            return 200, self.respond(identifier(data["key"]), identifier(data["lease"]), op, version=data["generation"])
        except (Rejected, ValueError, TypeError, RecursionError):
            return 403, {"error":"denied"}
        except Exception:
            return 503, {"error":"unknown"}

    def claim(self):
        svc = self.service
        with svc.core.transaction() as (db, mode):
            svc.gate(db, mode, normal=True)
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,99))", (str(self.worker),))
            ensure(not db.execute("""SELECT 1 FROM studio.disposals WHERE worker=%s
                AND state='DELETING'""", (self.worker,)).fetchone(), "busy")
            rows = db.execute("""SELECT id,kind,generation,entity,origin FROM studio.disposals
                WHERE run=%s AND id=ANY(%s::uuid[]) AND state IN ('QUEUED','RETRY') AND blockers='{}'
                AND (hold_until IS NULL OR hold_until<=%s)
                ORDER BY terminal,id FOR UPDATE SKIP LOCKED""", (svc.run,list(self.allowed),now(db))).fetchall()
            for key, kind, version, entity, origin in rows:
                ensure(key in self.allowed and entity == self.allowed[key], "conflict")
                if kind=="source":
                    row=db.execute("""SELECT u.draft_id FROM studio.objects o
                        JOIN studio.uploads u ON u.id=o.upload_id
                        WHERE o.key=%s AND u.id=%s""",(key,origin)).fetchone()
                    if row:
                        input_fence(db,row[0])
                if eligible(db, svc, key, kind, version, entity, origin):
                    break
            else:
                return {"waiting": True}
            lease, at = uuid4(), now(db)
            until = at+self.window
            db.execute("""UPDATE studio.disposals SET state='DELETING',lease=%s,worker=%s,
                epoch=%s,until_at=%s,armed=NULL,fault=NULL WHERE id=%s""",
                (lease,self.worker,svc.core.epoch,until,key))
            event(db, svc.run, key, lease, "deleting", at, worker=self.worker, until=until,
                  generation=version, kind=kind, origin=origin, epoch=svc.core.epoch)
            return dict(key=str(key), volume=str(svc.volume.volume_id), binding=svc.volume.binding,
                        entity=entity, generation=version, lease=str(lease), window_ms=self.window.seconds*1000)

    def respond(self, key, lease, op, *, exited=False, version=None):
        svc = self.service
        with svc.core.transaction() as (db, mode):
            svc.gate(db, mode, normal=True)
            r = db.execute("""SELECT state,epoch,until_at,entity,generation,kind,origin,armed,deadline
                   FROM studio.disposals WHERE id=%s AND run=%s AND lease=%s AND worker=%s FOR UPDATE""",
                           (key,svc.run,lease,self.worker)).fetchone()
            ensure(r, "stale")
            state, epoch, until, entity, generation, kind, origin, armed, deadline = r
            ensure(key in self.allowed and entity == self.allowed[key], "conflict")
            ensure(type(version) is int and version == generation, "stale")
            if state == "DELETED":
                ensure(op == "removed" and epoch==svc.core.epoch and armed, "stale")
                verify_deleted(db,svc.run,key,lease,entity,generation)
                return {"state":state}
            ensure(state == "DELETING" and epoch == svc.core.epoch, "stale")
            if op == "failed":
                # A failed operation never implies absence. Rearm only after witnessed worker exit.
                if exited is True:
                    db.execute("""UPDATE studio.disposals SET state='RETRY',fault='unconfirmed',
                        hold_until=greatest(hold_until,%s) WHERE id=%s""",
                        (now(db)+timedelta(seconds=1),key))
                else:
                    db.execute("UPDATE studio.disposals SET fault='unconfirmed' WHERE id=%s",(key,))
                event(db, svc.run, key, lease, "retry" if exited else "unconfirmed", now(db))
                return {"state":"RETRY" if exited else "WAIT_EXIT"}
            ensure(eligible(db, svc, key, kind, generation, entity, origin), "busy")
            at = now(db)
            if op == "arm":
                ensure(armed is None and at<until and not exited, "stale")
                db.execute("UPDATE studio.disposals SET armed=%s WHERE id=%s", (at,key))
                event(db, svc.run, key, lease, "armed", at)
                return {"remaining_ms":int((until-at).total_seconds()*1000)}
            ensure(op in ("unlinked","removed") and armed and (at < until or exited is True), "stale")
            with svc.volume.target(key) as path:
                try:
                    path.lstat()
                except FileNotFoundError:
                    svc.volume.verify()
                else:
                    raise Rejected("busy")
                proof=unlink_proof(svc, entity, generation, self.worker, epoch, armed)
                seen=unlink_chain(db,svc.run,key,lease,proof,until)
                if op=="unlinked":
                    ensure(not seen and not exited and now(db)<until, "stale")
                    event(db,svc.run,key,lease,"unlinked",now(db),**proof)
                    return {"state":"OBSERVED"}
                ensure(seen, "stale")
                return account(db,svc,key,kind,entity,generation,origin,lease,deadline)


def unlink_proof(svc, entity, generation, worker, epoch, armed):
    return dict(entity=entity,generation=generation,worker=str(worker),epoch=str(epoch),
                armed=armed.isoformat(),binding=svc.volume.binding,volume=str(svc.volume.volume_id))


def unlink_chain(db,run,key,lease,proof,until):
    rows=db.execute("""SELECT event,observed,facts FROM studio.delivery_events
        WHERE run=%s AND object_id=%s AND operation=%s ORDER BY seq""",(run,key,lease)).fetchall()
    names=[r[0] for r in rows]
    ensure(names in (["deleting","armed"],["deleting","armed","unlinked"]), "stale")
    ensure(rows[0][1]<=rows[1][1]<until and rows[1][1].isoformat()==proof["armed"]
           and all(rows[0][2][k]==proof[k] for k in ("worker","epoch","generation"))
           and rows[0][2]["until"]==str(until), "stale")
    if len(rows)==2:
        return False
    ensure(rows[2][2]==proof and rows[1][1]<=rows[2][1]<until, "stale")
    return True


def account(db,svc,key,kind,entity,generation,origin,lease,deadline):
    at = now(db)
    if kind == "draft":
        reconcile_draft(db,svc.volume,key)
    if kind == "source":
        finish_input(db, svc, key, generation, entity, origin, lease)
    late = max(0, math.ceil((at-deadline).total_seconds())) if deadline else 0
    ensure(db.execute("""UPDATE studio.disposals SET state='DELETED',completed=%s,accounted=%s,
        late_seconds=%s WHERE id=%s AND run=%s AND lease=%s AND generation=%s
        AND state='DELETING' AND completed IS NULL AND accounted=0""",
        (at,entity["size"],late,key,svc.run,lease,generation)).rowcount==1, "stale")
    event(db, svc.run, key, lease, "deleted", at, bytes=entity["size"],late=late,
          generation=generation, absent=True)
    return {"state":"DELETED"}


def verify_deleted(db,run,key,lease,entity,generation):
    rows=db.execute("""SELECT d.entity,d.accounted,d.completed,e.observed,e.operation,e.facts
        FROM studio.disposals d JOIN studio.delivery_events e ON e.run=d.run AND e.object_id=d.id
        WHERE d.id=%s AND d.run=%s AND d.state='DELETED' AND d.generation=%s AND d.lease=%s
        AND e.event='deleted'""",(key,run,generation,lease)).fetchall()
    ensure(len(rows)==1, "stale")
    saved,size,stamp,observed,op,facts=rows[0]
    ensure(saved==entity and stamp and observed==stamp and op==lease and facts["absent"] is True
           and facts["generation"]==generation and facts["bytes"]==size==entity["size"], "stale")


def reconcile_unlink(db,svc,key,lease,worker,generation,epoch,entity):
    """Only after supervisor verified complete exit. Lock the same operation; never unlink here."""
    row=db.execute("""SELECT state,kind,origin,armed,deadline,until_at,accounted,entity
        FROM studio.disposals WHERE id=%s AND run=%s AND lease=%s AND worker=%s
        AND generation=%s AND epoch=%s FOR UPDATE""",
        (key,svc.run,lease,worker,generation,epoch)).fetchone()
    ensure(row and row[7]==entity, "stale")
    state,kind,origin,armed,deadline,until,booked,_=row
    ensure(armed and state in ("DELETED","DELETING"), "stale")
    with svc.volume.target(key) as path:
        try:
            path.lstat()
        except FileNotFoundError:
            svc.volume.verify()
        else:
            raise Rejected("busy")
        if state=="DELETED":
            verify_deleted(db,svc.run,key,lease,entity,generation)
            return "COMMITTED"
        proof=unlink_proof(svc,entity,generation,worker,epoch,armed)
        ensure(not booked and unlink_chain(db,svc.run,key,lease,proof,until), "stale")
        ensure(eligible(db,svc,key,kind,generation,entity,origin), "busy")
        account(db,svc,key,kind,entity,generation,origin,lease,deadline)
        return "RECOVERED"
