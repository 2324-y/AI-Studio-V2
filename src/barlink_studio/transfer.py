"""One authenticated, exclusive whole-object transfer. Network waits never hold a DB lock."""
import hashlib
import hmac
import re
import secrets
import time
from datetime import timedelta
from uuid import UUID

from .accounts import digest, session_owner
from .admission import ensure
from .delivery import check_registered, event, now, pinned, input_fence


def complete(method, status, ranged, actual, length, finished):
    return (method == "GET" and status == 200 and ranged is False and finished is True
            and type(actual) is int and 0 < actual == length)


POLICY = "saved-mp4-v1"
BLOCK = 262144


def response_complete(status, actual, length, boundary):
    return (type(status) is int and status == 200 and type(actual) is int and
            type(length) is int and 0 < actual == length and boundary is True)


def _facts(db, run, key, op, name):
    rows = db.execute("""SELECT facts FROM studio.delivery_events
        WHERE run=%s AND object_id=%s AND operation=%s AND event=%s""",
                      (run, key, op, name)).fetchall()
    ensure(len(rows) == 1 and rows[0][0].get("policy") == POLICY, "stale")
    return rows[0][0]


def expire_confirmation(db, run, key, at):
    """Under publication lock. SENT is recorded only after closing the source pin."""
    rows = db.execute("""UPDATE studio.transfers t SET state='ABORTED'
        WHERE film=%s AND state='SENT' AND until_at<=%s AND EXISTS
        (SELECT 1 FROM studio.delivery_events e WHERE e.run=%s AND e.object_id=t.film
         AND e.operation=t.id AND e.event='sent' AND e.facts->>'policy'=%s)
        RETURNING id,sent""", (key, at, run, POLICY)).fetchall()
    for op, count in rows:
        event(db, run, key, op, "aborted", at, sent=count, reason="confirmation_timeout")


def _seed(key, op, version, entity, nonce):
    return hashlib.sha256(f"{POLICY}:{key}:{op}:{version}:{entity['size']}:{entity['sha']}:{nonce}".encode()).digest()


def _check_binding(record, owner, version, entity):
    ensure(record["owner"] == str(owner) and record["version"] == version and
           record["sha"] == entity["sha"] and record["length"] == entity["size"], "stale")


def deleting_source(db, run, key):
    row=db.execute("""SELECT b.draft_id FROM studio.targets t
        JOIN studio.batches b ON b.id=t.batch_id WHERE t.registration=%s""",(key,)).fetchone()
    ensure(row,"stale")
    input_fence(db,row[0])
    return bool(db.execute("""SELECT 1 FROM studio.disposals d
        JOIN studio.objects o ON o.key=d.id JOIN studio.uploads u ON u.id=o.upload_id
        WHERE d.run=%s AND d.kind='source' AND d.state='DELETING'
        AND d.origin=u.id AND u.draft_id=%s LIMIT 1""",(run,row[0])).fetchone())


class Transfers:
    def __init__(self, delivery, lease_seconds):
        ensure(type(lease_seconds) is int and 0 < lease_seconds <= 300)
        self.service = delivery
        self.window = timedelta(seconds=lease_seconds)

    def _film(self, db, mode, key, token=None):
        service = self.service
        service.gate(db, mode)
        owner = session_owner(db, token) if token is not None else None
        row = db.execute("""SELECT p.owner_id,p.entity,p.expiry,p.delivered,p.generation,p.target
            FROM studio.publications p JOIN studio.candidates c ON c.id=p.id
            JOIN studio.targets t ON t.plan_id=p.target JOIN studio.stages s ON s.id=c.task
            WHERE p.id=%s AND p.run=%s AND c.volume_id=%s AND p.owner_id=c.owner_id
            AND p.entity=c.entity AND c.state='VALID' AND c.generation=p.generation
            AND c.expiry=p.expiry AND s.version=p.generation AND t.registration=p.id
            AND t.state='VERIFIED' AND t.pending_boot IS NULL FOR UPDATE OF p""",
                         (key, service.run, service.volume.volume_id)).fetchone()
        ensure(row and (owner is None or owner == row[0] == session_owner(db, token)), "forbidden")
        if service.volume.purpose=="media":
            if token is not None:
                ensure(row[0] in service.volume.authority().owners,"forbidden")
            check_registered(db,service,key,row[0])
        expire_confirmation(db, service.run, key, now(db))
        return row

    @staticmethod
    def _free(db, key):
        return not db.execute("""SELECT 1 FROM studio.disposals WHERE id=%s UNION ALL
               SELECT 1 FROM studio.transfers WHERE film=%s AND state IN ('ACTIVE','SENT','SETTLED','UNCERTAIN')""",
                              (key, key)).fetchone()

    def listing(self, token, batch):
        """Server-side recovery. Never share a reusable operation between sessions."""
        s = self.service
        with s.core.transaction() as (db, mode):
            s.gate(db, mode)
            uid = session_owner(db, token)
            keys = db.execute("""SELECT p.id,t.ordinal FROM studio.publications p
                JOIN studio.targets t ON t.registration=p.id AND t.plan_id=p.target
                JOIN studio.batches b ON b.id=t.batch_id
                WHERE p.run=%s AND b.id=%s AND b.owner_id=%s AND p.owner_id=b.owner_id
                ORDER BY t.ordinal""", (s.run, batch, uid)).fetchall()
            films = []
            for key, ordinal in keys:
                _, entity, expiry, done, _, _ = self._film(db, mode, key, token)
                rec = db.execute("""SELECT id,state,session_hash FROM studio.transfers
                    WHERE film=%s ORDER BY (state IN ('ACTIVE','SENT','UNCERTAIN','SETTLED')) DESC,
                    created DESC,id DESC LIMIT 1""", (key,)).fetchone()
                available = not done and now(db) < expiry and self._free(db, key)
                state = "SETTLED" if done else "AVAILABLE" if available else "EXPIRED"
                operation = None
                if rec and (rec[1] in ("ACTIVE", "SENT", "UNCERTAIN", "SETTLED")
                            or rec[2] == digest(token) and available and rec[1] in ("INTENT", "ABORTED")):
                    state = rec[1]
                    if rec[2] == digest(token):
                        operation = str(rec[0])
                films.append(dict(film=str(key), number=ordinal, bytes=entity["size"],
                                  expires=expiry.isoformat(), state=state, operation=operation,
                                  available=available))
            session_owner(db, token)
            return dict(films=films)

    def owner(self, token, key, op=None, action="view"):
        # No intent exists while waiting. Never retry a business write or a transfer.
        end=time.monotonic()+2
        while True:
            result=self._owner(token,key,op,action)
            if result is not None:
                return result
            ensure(action=="intent" and time.monotonic()<end, "busy")
            time.sleep(.08)

    def _owner(self, token, key, op, action):
        ensure(type(token) is str and type(key) is UUID)
        s = self.service
        with s.core.transaction() as (db, mode):
            uid, entity, expiry, done, version, _ = self._film(db, mode, key, token)
            if action == "view":
                return dict(available=not done and now(db) < expiry and self._free(db, key),
                            downloaded=bool(done), expires=expiry.isoformat(), bytes=entity["size"])
            ensure(type(op) is UUID and action in ("intent", "cancel", "status"))
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,87))", (str(op),))
            row = db.execute("SELECT film,session_hash,state FROM studio.transfers WHERE id=%s FOR UPDATE",
                             (op,)).fetchone()
            ensure(not row or row[:2] == (key, digest(token)), "forbidden")
            session_owner(db, token)
            at = now(db)
            if action == "intent" and not row:
                if deleting_source(db,s.run,key):
                    return None
                at=now(db)
                ensure(not done and at < expiry and self._free(db, key), "closed")
                db.execute("""INSERT INTO studio.transfers(id,film,session_hash,epoch,state,created)
                     VALUES (%s,%s,%s,%s,'INTENT',%s)""", (op, key, digest(token), s.core.epoch, at))
                event(db, s.run, key, op, "intent", at, owner=uid, policy=POLICY, version=version,
                      length=entity["size"], sha=entity["sha"])
                return dict(state="INTENT")
            ensure(row, "forbidden")
            if action == "cancel" and row[2] == "INTENT":
                db.execute("UPDATE studio.transfers SET state='VOID' WHERE id=%s", (op,))
                event(db, s.run, key, op, "void", at)
                return dict(state="VOID")
            if action == "cancel" and row[2] == "SENT":
                _facts(db, s.run, key, op, "sent")
                ensure(not done, "closed")
                db.execute("UPDATE studio.transfers SET state='ABORTED' WHERE id=%s", (op,))
                event(db, s.run, key, op, "aborted", at, reason="owner_cancel")
                return dict(state="ABORTED")
            return dict(state=row[2])

    def _change(self, token, key, op, step, count, length, status=200, finished=False, commitment=None):
        s = self.service
        with s.core.transaction() as (db, mode):
            uid, entity, expiry, done, version, _ = self._film(db, mode, key, token)
            rec = db.execute("""SELECT state,until_at,sent FROM studio.transfers WHERE id=%s AND film=%s
                AND session_hash=%s AND epoch=%s FOR UPDATE""", (op, key, digest(token), s.core.epoch)).fetchone()
            ensure(rec and not done and length == entity["size"], "closed")
            ensure(session_owner(db, token) == uid, "forbidden")
            at = now(db)
            if step == "begin":
                ensure(rec[0] == "INTENT" and self._free(db, key) and at < expiry, "closed")
                _check_binding(_facts(db, s.run, key, op, "intent"), uid, version, entity)
                nonce = secrets.token_hex(32)
                until = at+self.window
                db.execute("""UPDATE studio.transfers SET state='ACTIVE',started=%s,until_at=%s
                    WHERE id=%s""", (at, until, op))
                event(db, s.run, key, op, step, at, owner=uid, method="POST", ranged=False,
                      until=until, length=length, version=version, sha=entity["sha"],
                      policy=POLICY, nonce=nonce)
                return _seed(key, op, version, entity, nonce)
            ensure(rec[0] == "ACTIVE" and at < rec[1], "stale")
            if step == "progress":
                ensure(type(count) is int and rec[2] < count <= length)
                until = at+self.window
                db.execute("UPDATE studio.transfers SET sent=%s,until_at=%s WHERE id=%s", (count, until, op))
                event(db, s.run, key, op, step, at, sent=count, until=until)
                return
            ensure(step == "sent" and rec[2] == count and response_complete(status, count, length, finished))
            db.execute("UPDATE studio.transfers SET state='SENT',ended=%s WHERE id=%s", (at, op))
            event(db, s.run, key, op, step, at, sent=count, status=status, finished=finished,
                  policy=POLICY, commitment=commitment, boundary="http11_reused_tls")

    def reconcile_exit(self, key, op, *, exited, known_failed):
        # Trusted transport supervisor only. Lease expiry does not prove the writer has exited.
        ensure(exited is True)
        s = self.service
        with s.core.transaction() as (db, mode):
            self._film(db, mode, key)
            state = "ABORTED" if known_failed is True else "UNCERTAIN"
            changed = db.execute("""UPDATE studio.transfers SET state=%s,ended=%s WHERE id=%s AND film=%s
                AND state IN ('ACTIVE','UNCERTAIN') RETURNING sent""", (state, now(db), op, key)).fetchone()
            if changed:
                event(db, s.run, key, op, state.lower(), now(db), sent=changed[0])

    def stream(self, token, key, op, sink, *, post=False):
        # No compatibility fall-through: even a signed legacy GET cannot start a B transfer.
        ensure(post is True and type(token) is str and type(op) is UUID and type(key) is UUID, "forbidden")
        s = self.service
        with s.core.transaction() as (db, mode):
            _, entity, expiry, done, version, _ = self._film(db, mode, key, token)
            ensure(not done and now(db) < expiry and self._free(db, key), "closed")
            ensure(db.execute("""SELECT 1 FROM studio.transfers WHERE id=%s AND film=%s
                AND session_hash=%s AND state='INTENT'""", (op, key, digest(token))).fetchone(), "forbidden")
        length, sent = entity["size"], 0
        begun = False
        try:
            with pinned(s.volume, key, entity) as stream:
                chain = self._change(token, key, op, "begin", 0, length)
                begun = True
                status = sink.headers(length)
                ensure(type(status) is int and status == 200)
                while sent < length:
                    block = stream.read(min(BLOCK, length-sent))
                    ensure(len(block) == min(BLOCK, length-sent))
                    size = sink.write(block)
                    ensure(type(size) is int and size == len(block))
                    chain = hashlib.sha256(chain + block).digest()
                    sent += size
                    self._change(token, key, op, "progress", sent, length)
                ensure(not stream.read(1) and response_complete(status, sent, length, sink.finish()))
            self._change(token, key, op, "sent", sent, length, status, True,
                         hashlib.sha256(chain).hexdigest())
        except Exception:
            if begun:
                # A lost commit may already show SENT. Never overwrite it, or settle on exit.
                self.reconcile_exit(key, op, exited=True, known_failed=True)
            raise
        return "SENT"

    def settle(self, key, op):
        """Old recovery callers may only read an already committed result."""
        s = self.service
        with s.core.transaction() as (db, mode):
            _, _, _, done, _, _ = self._film(db, mode, key)
            ensure(done and done == op, "closed")
            return "SETTLED"

    def receipt(self, token, key, op, data=None):
        s = self.service
        with s.core.transaction() as (db, mode):
            uid, entity, _, done, version, target = self._film(db, mode, key, token)
            row = db.execute("""SELECT state,sent,ended,until_at,started,epoch FROM studio.transfers
                WHERE id=%s AND film=%s AND session_hash=%s FOR UPDATE""", (op, key, digest(token))).fetchone()
            ensure(row and row[5] == s.core.epoch, "forbidden")
            ensure(row[0] in ("SENT", "SETTLED") and row[1] == entity["size"]
                   and row[4] <= row[2] < row[3], "stale")
            start = _facts(db, s.run, key, op, "begin")
            sent = _facts(db, s.run, key, op, "sent")
            _check_binding(start, uid, version, entity)
            ensure(start["method"] == "POST" and start["ranged"] is False and
                   response_complete(sent["status"], sent["sent"], row[1], sent["finished"]), "stale")
            ensure(session_owner(db, token) == uid, "forbidden")
            if data is None:
                ensure(not done and row[0] == "SENT" and now(db) < row[3], "stale")
                return dict(seed=_seed(key, op, version, entity, start["nonce"]).hex(),
                            length=row[1], version=str(version), block=BLOCK)
            proof = data["proof"]
            ensure(data["version"] == str(version) and data["length"] == str(row[1])
                   and data["closed"] == "reopened" and re.fullmatch("[0-9a-f]{64}", proof)
                   and hmac.compare_digest(sent["commitment"], hashlib.sha256(bytes.fromhex(proof)).hexdigest()),
                   "forbidden")
            if done:
                ensure(done == op and row[0] == "SETTLED", "conflict")
                return dict(state="SETTLED")
            ensure(session_owner(db, token) == uid, "forbidden")
            at = now(db)
            ensure(row[0] == "SENT" and at < row[3], "stale")
            event(db, s.run, key, op, "readback", at, policy=POLICY, owner=uid, version=version,
                  length=row[1], closed=True, reopened=True, commitment=sent["commitment"])
            db.execute("UPDATE studio.transfers SET state='SETTLED',settled=%s WHERE id=%s", (at, op))
            db.execute("UPDATE studio.publications SET delivered=%s WHERE id=%s", (op, key))
            event(db, s.run, key, op, "settled", at, sent=row[1], policy=POLICY)
            enqueue(db, s.run, key, op, entity, version, at)
            db.execute("""UPDATE studio.disposals SET hold_until=NULL WHERE kind='single'
                AND origin=%s AND run=%s AND state IN ('QUEUED','RETRY')""", (target, s.run))
            return dict(state="SETTLED")


def enqueue(db, run, key, op, entity, version, at):
    import json
    db.execute("""INSERT INTO studio.disposals(id,run,kind,entity,generation,origin,terminal,blockers,state)
             VALUES (%s,%s,'film',%s,%s,%s,%s,'{}','QUEUED')""", (key, run, json.dumps(entity), version, op, at))
    event(db, run, key, op, "queued", at, reason="download" if op else "expired")


def interrupted(record, events, stamp):
    """Classify one locked operation. A transport counter is not a receipt."""
    state, started, end, until, count, settled, delivered, uid, version, entity, op = record
    names = [name for name, _, _ in events]
    ensure(names and names[0]=="intent" and names.count("intent")==1, "stale")
    first = events[0][2]
    ensure(first["policy"]==POLICY and type(count) is int and 0<=count<=entity["size"], "stale")
    _check_binding(first, uid, version, entity)
    if state=="INTENT":
        ensure(names==["intent"] and started is end is until is settled is None and count==0
               and delivered!=op, "stale")
        return "VOID"
    ensure(state in ("SENT","ACTIVE","UNCERTAIN","SETTLED") and names[:2]==["intent","begin"]
           and started is not None and events[1][1]==started and started<until, "stale")
    begin=events[1][2]
    _check_binding(begin, uid, version, entity)
    ensure(begin["policy"]==POLICY and begin["method"]=="POST" and begin["ranged"] is False,
           "stale")
    steps=events[2:]
    progress=0
    while steps and steps[0][0]=="progress":
        length=steps[0][2]["sent"]
        ensure(type(length) is int and progress<length<=count, "stale")
        progress=length
        steps=steps[1:]
    ensure(progress==count, "stale")
    names=[row[0] for row in steps]
    if state in ("ACTIVE","UNCERTAIN"):
        ensure(not settled and not delivered and (state=="ACTIVE" and not names and end is None
               or state=="UNCERTAIN" and names==["uncertain"] and end is not None), "stale")
        return "UNCERTAIN"
    ensure(names and names[0]=="sent" and started<=end<until and steps[0][1]==end, "stale")
    sent=steps[0][2]
    ensure(sent["policy"]==POLICY and sent["boundary"]=="http11_reused_tls"
           and re.fullmatch("[0-9a-f]{64}",sent["commitment"]) and count==entity["size"]
           and response_complete(sent["status"],sent["sent"],count,sent["finished"]), "stale")
    if state=="SENT":
        ensure(names==["sent"] and not settled and not delivered, "stale")
        return "ABORTED" if stamp>=until else "WAIT"
    ensure(names==["sent","readback","settled","queued"] and delivered==op and end<=settled<until
           and steps[1][1]==steps[2][1]==steps[3][1]==settled, "stale")
    ack=steps[1][2]
    ensure(ack["owner"]==str(uid) and ack["policy"]==POLICY and ack["version"]==version
           and ack["length"]==count and ack["closed"] is True and ack["reopened"] is True
           and ack["commitment"]==sent["commitment"] and steps[2][2]==dict(sent=count,policy=POLICY)
           and steps[3][2]["reason"]=="download", "stale")
    return "SETTLED"


def recover_operations(db, run, retired_epoch, current):
    """Caller has verified handler/tree exit, host lock, database and physical volume."""
    ensure(type(retired_epoch) is UUID and type(current) is UUID and retired_epoch!=current and
           db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton FOR UPDATE")
             .fetchone()==(current,False), "closed")
    rows=db.execute("""SELECT t.film,t.epoch,t.state,t.started,t.ended,t.until_at,t.sent,t.settled,
          p.delivered,p.owner_id,p.generation,p.entity,t.id FROM studio.transfers t
          JOIN studio.publications p ON p.id=t.film WHERE p.run=%s
          AND (t.state IN ('INTENT','ACTIVE','SENT','UNCERTAIN') OR (t.state='SETTLED' AND t.epoch=%s))
          ORDER BY t.film,t.id FOR UPDATE OF p,t""",(run,retired_epoch)).fetchall()
    outcomes=[]
    for key,epoch,*record in rows:
        state,op=record[0],record[-1]
        ensure(epoch==retired_epoch, "stale")
        history=db.execute("""SELECT event,observed,facts FROM studio.delivery_events
            WHERE run=%s AND object_id=%s AND operation=%s ORDER BY seq""",(run,key,op)).fetchall()
        at=now(db)
        decision=interrupted(record,history,at)
        if decision=="VOID":
            ensure(db.execute("""UPDATE studio.transfers SET state='VOID'
                   WHERE id=%s AND film=%s AND epoch=%s AND state='INTENT'""",
                   (op,key,epoch)).rowcount==1, "stale")
            event(db,run,key,op,"void",at,reason="handler_exit",epoch=epoch)
        elif decision=="ABORTED":
            expire_confirmation(db,run,key,at)
            ensure(db.execute("SELECT state FROM studio.transfers WHERE id=%s",(op,)).fetchone()
                   ==("ABORTED",), "stale")
        elif decision=="UNCERTAIN" and state=="ACTIVE":
            ensure(db.execute("""UPDATE studio.transfers SET state='UNCERTAIN',ended=%s
                WHERE id=%s AND film=%s AND epoch=%s AND state='ACTIVE'""",
                (at,op,key,epoch)).rowcount==1, "stale")
            event(db,run,key,op,"uncertain",at,sent=record[4])
        outcomes.append((op,decision))
    return outcomes
