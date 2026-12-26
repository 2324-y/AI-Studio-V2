"""Core-side queue execution. An expired grant cannot witness a process exit."""

import json
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from .admission import audit, digest, ensure, identifier


LIVE = ("QUEUED", "RUNNING")
FIELDS = {"claim": set(), "progress": {"progress", "evidence"},
          "heartbeat": set(), "finish": {"result", "evidence"}}
GRANT = {"task", "attempt", "lease", "version"}


@dataclass(frozen=True)
class Limits:
    slots: int
    lease: int
    stall: int
    budget: int
    attempts: int
    retry: int

    def __post_init__(self):
        ensure(all(type(x) is int and x > 0 for x in vars(self).values()))
        ensure(self.lease <= self.stall <= self.budget and self.slots <= 20)


@dataclass(frozen=True)
class ExitProof:
    attempt: UUID
    version: int
    tree: bool
    writer: bool
    released: bool

    def proven(self):
        return self.tree is True and self.writer is True and self.released is True


def head(db):
    # Never skip a locked head, even when another batch has work for this role.
    return db.execute("""SELECT id,state FROM studio.batches WHERE closed IS NULL
                        ORDER BY number LIMIT 1 FOR UPDATE""").fetchone()


def eligible(db, role, batch):
    return db.execute("""SELECT s.id,s.version FROM studio.stages s
        WHERE batch_id=%s AND role=%s AND (s.state='PENDING' OR
          (s.state='RETRY' AND s.retry_at<=clock_timestamp()))
        AND NOT EXISTS (SELECT FROM studio.attempts a WHERE a.task_id=s.id AND NOT a.released)
        AND (role='analysis' OR NOT EXISTS (
            SELECT FROM studio.stages prev WHERE prev.batch_id=s.batch_id AND prev.voice=s.voice
            AND (prev.role='analysis' OR (s.role='render' AND prev.role='music')) AND prev.state<>'DONE'))
        AND NOT EXISTS (SELECT FROM studio.candidates c WHERE c.task=s.id)
        AND (role<>'render' OR EXISTS (SELECT FROM studio.targets t WHERE t.batch_id=s.batch_id
             AND t.ordinal=s.ordinal AND t.state='WAITING' AND t.pending_boot IS NULL))
        ORDER BY COALESCE(s.ordinal,(SELECT min(t.ordinal) FROM studio.targets t
            WHERE t.batch_id=s.batch_id AND t.voice=s.voice)),s.id LIMIT 1 FOR UPDATE""", (batch, role)).fetchone()


def revoke(db, batch, event):
    db.execute("""UPDATE studio.stages SET state='REVOKED',retry_at=NULL
                  WHERE batch_id=%s AND state IN ('PENDING','ACTIVE','RETRY')""", (batch,))
    rows = db.execute("""UPDATE studio.attempts a SET state='REVOKED' FROM studio.stages s
        WHERE a.task_id=s.id AND s.batch_id=%s AND a.state='ACTIVE'
        RETURNING a.id,s.id,a.version""", (batch,)).fetchall()
    for attempt, task, version in rows:
        audit(db, batch, event, task=task, attempt=attempt, version=version)


def occupied(db, batch):
    return db.execute("""SELECT EXISTS(SELECT FROM studio.attempts a JOIN studio.stages s
        ON s.id=a.task_id WHERE s.batch_id=%s AND NOT a.released)""", (batch,)).fetchone()[0]


def grant_valid(db, attempt):
    return db.execute("""SELECT 1 FROM studio.attempts a JOIN studio.stages s ON s.id=a.task_id
        JOIN studio.batches b ON b.id=s.batch_id WHERE a.id=%s AND s.version=a.version
        AND s.state='ACTIVE' AND a.state='ACTIVE' AND NOT a.released AND b.state='RUNNING'
        AND least(a.until_at,a.budget_end)>clock_timestamp()""", (attempt,)).fetchone() is not None


class Execution:
    """Credentials are bound by the transport. Deadlines and proof sources are Core inputs."""

    def __init__(self, core, limits, verify):
        ensure(type(limits) is Limits and callable(verify))
        self.core, self.limits, self.verify = core, limits, verify

    def request(self, instance, role, operation, data):
        ensure(type(instance) is UUID and role in ("analysis", "music", "render")
               and operation in FIELDS and type(data) is dict, "forbidden")
        expected = FIELDS[operation] | {"request"}
        if operation != "claim":
            expected |= GRANT
        ensure(set(data) == expected)
        key = identifier(data["request"])
        fp = digest(data)
        with self.core.transaction() as (db, mode):
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,47))", (str(instance),))
            previous = db.execute("""SELECT role,fingerprint,response FROM studio.worker_receipts
                WHERE instance=%s AND operation=%s AND request_id=%s""",
                                  (instance, operation, key)).fetchone()
            if previous:
                ensure(previous[:2] == (role, fp), "conflict")
                # Historical confirmation never reissues a lease or changes the clock.
                reply = previous[2]
                if operation != "finish":
                    self.core.gate(db, mode)
                    if "attempt" in reply:
                        current = head(db)
                        ensure(current and str(current[0]) == reply["batch"]
                               and grant_valid(db, identifier(reply["attempt"])), "stale")
                return reply
            self.core.gate(db, mode)
            row = head(db)
            if operation == "claim":
                if not row or row[1] not in LIVE:
                    return {"waiting": "head" if row else "empty"}
                reply = self._claim(db, row[0], instance, role)
                if "waiting" in reply:
                    return reply
            else:
                ensure(row and row[1] == "RUNNING", "stale")
                reply = self._report(db, row[0], instance, role, operation, data)
            db.execute("""INSERT INTO studio.worker_receipts(instance,operation,request_id,
                role,fingerprint,response) VALUES (%s,%s,%s,%s,%s,%s)""",
                       (instance, operation, key, role, fp, json.dumps(reply)))
            return reply

    def _claim(self, db, batch, instance, role):
        picked = eligible(db, role, batch)
        if not picked:
            return {"waiting": "dependency"}
        task, prior = picked
        limits = self.limits
        ensure(prior < limits.attempts, "closed")
        held = db.execute("SELECT slot,instance FROM studio.attempts WHERE NOT released").fetchall()
        slots = set(range(1, limits.slots+1)) - {s for s, _ in held}
        if not slots or any(w == instance for _, w in held):
            return {"waiting": "capacity"}
        lease, attempt, version = uuid4(), uuid4(), prior+1
        db.execute("UPDATE studio.batches SET state='RUNNING' WHERE id=%s", (batch,))
        db.execute("""UPDATE studio.stages SET state='ACTIVE',version=%s,progress=0,retry_at=NULL
                      WHERE id=%s""", (version, task))
        now = db.execute("SELECT clock_timestamp()").fetchone()[0]
        until = now + timedelta(seconds=limits.lease)
        end = now + timedelta(seconds=limits.budget)
        db.execute("""INSERT INTO studio.attempts(id,task_id,version,instance,slot,lease,
            until_at,budget_end,last_progress,state) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'ACTIVE')""",
                   (attempt, task, version, instance, min(slots), lease, until, end, now))
        audit(db, batch, "claimed", task=task, attempt=attempt, version=version)
        return dict(batch=str(batch), task=str(task), attempt=str(attempt), version=version,
                    lease=str(lease), until=until.isoformat(), budget=end.isoformat(),
                    window_ms=limits.lease*1000)

    def _report(self, db, batch, instance, role, op, data):
        task, attempt, lease = (identifier(data[k]) for k in ("task", "attempt", "lease"))
        version = data["version"]
        ensure(type(version) is int and 0 < version < 2**63)
        selected = db.execute("""SELECT s.progress,s.ordinal,a.until_at,a.budget_end,a.last_progress
            FROM studio.stages s JOIN studio.attempts a ON a.task_id=s.id WHERE s.batch_id=%s
            AND s.role=%s AND s.id=%s AND s.version=%s AND a.id=%s AND a.version=s.version
            AND a.instance=%s AND a.lease=%s FOR UPDATE OF s,a""",
                              (batch, role, task, version, attempt, instance, lease)).fetchone()
        ensure(selected and grant_valid(db, attempt), "stale")
        progress, ordinal, until, budget, last = selected
        base = dict(batch=str(batch), attempt=str(attempt))
        if op == "heartbeat":
            db.execute("UPDATE studio.attempts SET heartbeat=clock_timestamp() WHERE id=%s", (attempt,))
            return dict(base, alive=True)
        value = data["progress" if op == "progress" else "result"]
        if op == "progress":
            ensure(type(value) is int and progress < value < 100, "stale")
        else:
            ensure(value in ("ok", "failed"))
        evidence = identifier(data["evidence"])
        ensure(self.verify(db, task, attempt, version, op, value, evidence) is True, "forbidden")
        # No external I/O in verify. A delayed proof can still cross the time boundary.
        now = db.execute("SELECT clock_timestamp()").fetchone()[0]
        ensure(now < min(until, budget, last+timedelta(seconds=self.limits.stall)), "stale")
        if op == "progress":
            deadline = min(budget, now+timedelta(seconds=self.limits.lease))
            db.execute("UPDATE studio.attempts SET until_at=%s,last_progress=%s WHERE id=%s",
                       (deadline, now, attempt))
            db.execute("UPDATE studio.stages SET progress=%s WHERE id=%s", (value, task))
            audit(db, batch, "progress", task=task, attempt=attempt, version=version)
            return dict(base, until=deadline.isoformat(), window_ms=int((deadline-now).total_seconds()*1000))
        success = value == "ok"
        if ordinal:
            candidate = db.execute("""SELECT attempt,generation,state,receipt FROM studio.candidates
                WHERE task=%s""", (task,)).fetchone()
            if candidate:
                ensure(candidate == (attempt, version, "VALID" if success else "INVALID", evidence),
                       "forbidden")
        state = "DONE" if success else "FAILED"
        db.execute("UPDATE studio.attempts SET state=%s WHERE id=%s", (state, attempt))
        db.execute("UPDATE studio.stages SET state=%s,progress=%s WHERE id=%s",
                   (state, 100 if success else progress, task))
        if ordinal and success:
            db.execute("UPDATE studio.targets SET state='READY' WHERE batch_id=%s AND ordinal=%s",
                       (batch, ordinal))
        audit(db, batch, "result", task=task, attempt=attempt, number=ordinal, version=version,
              error=None if success else "stage_failed")
        return dict(base, recorded=state)

    def retire(self, batch, proof):
        """Only trusted Core observers call this. Loss of authority is separate from release."""
        ensure(type(proof) is ExitProof)
        with self.core.transaction() as (db, mode):
            ensure(db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton FOR SHARE")
                   .fetchone() == (self.core.epoch, True), "closed")
            owner = db.execute("SELECT state FROM studio.batches WHERE id=%s FOR UPDATE", (batch,)).fetchone()
            ensure(owner, "stale")
            row = db.execute("""SELECT a.task_id,a.state,a.released,a.until_at<=clock_timestamp(),
                    s.state,s.version FROM studio.attempts a JOIN studio.stages s ON a.task_id=s.id
                    WHERE a.id=%s AND a.version=%s AND s.batch_id=%s FOR UPDATE OF s,a""",
                             (proof.attempt, proof.version, batch)).fetchone()
            ensure(row, "stale")
            task, state, released, expired, stage, version = row
            if released:
                return "released"
            ensure(version == proof.version, "stale")
            if state == "ACTIVE":
                ensure(expired or mode.mode == "STOP" or proof.proven(), "busy")
                db.execute("UPDATE studio.attempts SET state='REVOKED' WHERE id=%s", (proof.attempt,))
                db.execute("UPDATE studio.stages SET state='FAILED' WHERE id=%s", (task,))
                audit(db, batch, "revoked", task=task, attempt=proof.attempt, version=version)
                stage = "FAILED"
            if not proof.proven():
                return "held"
            db.execute("UPDATE studio.attempts SET released=true WHERE id=%s", (proof.attempt,))
            if (stage == "FAILED" and owner[0] in LIVE and version < self.limits.attempts
                    and not db.execute("SELECT 1 FROM studio.candidates WHERE task=%s", (task,)).fetchone()):
                db.execute("""UPDATE studio.stages SET state='RETRY',
                    retry_at=clock_timestamp()+%s*interval '1 second' WHERE id=%s""",
                           (self.limits.retry, task))
            elif stage == "FAILED" and owner[0] in LIVE:
                # A terminal shared failure makes only that narration's descendants unreachable.
                db.execute("""UPDATE studio.stages child SET state='REVOKED',retry_at=NULL
                    FROM studio.stages parent WHERE parent.id=%s AND parent.ordinal IS NULL
                    AND child.batch_id=parent.batch_id AND child.voice=parent.voice
                    AND (child.role='render' OR (parent.role='analysis' AND child.role='music'))
                    AND child.state IN ('PENDING','RETRY')""", (task,))
            audit(db, batch, "released", task=task, attempt=proof.attempt, version=version)
            return "released"
