"""Core-only registration of a closed, unpublishable test artifact."""
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

from .admission import audit, ensure, identifier
from .candidate_review import compare, digest
from .capacity import pool
from .real_candidate import KIND, OPENING, clock, verify_real
from .execution import head
from .volume import file_id, plain, read_pin


def lookup(core, owner, batch, target):
    """Internal read only. Identity comes from Core, never from a worker or a filename."""
    with core.transaction() as (db, _):
        row = db.execute("""SELECT c.id,c.ordinal,c.task,c.attempt,c.generation,c.volume_id,c.binding,
                 c.started,c.entity,c.generated,c.expiry,c.state,c.proof,c.receipt,b.cancel_id IS NOT NULL,
                 s.version=c.generation,c.expiry>clock_timestamp(),a.released,t.state
            FROM studio.candidates c JOIN studio.stages s ON s.id=c.task
            JOIN studio.batches b ON b.id=c.batch_id AND b.owner_id=c.owner_id
            JOIN studio.targets t ON t.batch_id=b.id AND t.ordinal=c.ordinal AND t.plan_id=c.target
            JOIN studio.attempts a ON a.id=c.attempt
            WHERE c.owner_id=%s AND c.batch_id=%s AND c.target=%s""", (owner, batch, target)).fetchone()
        ensure(row, "forbidden")
        keys = ("id ordinal task attempt version volume binding started entity generated expiry state proof "
                "receipt cancelled consistent unexpired released target_state").split()
        item = dict(zip(keys, row, strict=True))
        reasons = ["isolated", "K2_pending"]
        for condition, reason in [(item["cancelled"], "cancelled"), (not item["consistent"], "REG-01"),
                                  (not item["released"], "exit_unresolved"), (not item["proof"], "proof_missing"),
                                  (not item["unexpired"], "expired_or_unknown"), (item["state"] != "VALID", "recheck")]:
            if condition:
                reasons.append(reason)
        return dict(item, owner=owner, batch=batch, target=target, reasons=reasons,
                    delivery_origin=False, production=False, publish=False, download=False, K2="pending")


class Registry:
    """One live supervisor. No public method accepts a worker QC verdict or a path."""

    def __init__(self, core, volume, capacity, limits, instance, grant, spec, reference, inspect):
        ensure((volume.purpose == "test" or (volume.purpose=="media"
               and reference.get("kind")==KIND and identifier(spec["owner"]) in volume.authority().owners))
               and type(instance) is UUID and callable(inspect))
        self.core, self.volume, self.capacity = core, volume, capacity
        self.instance, self.stall = instance, limits.stall
        self.task, self.attempt, self.lease, self.batch = (
            identifier(grant[k]) for k in ("task", "attempt", "lease", "batch"))
        self.version = grant["version"]
        ensure(type(self.version) is int and self.version > 0)
        self.owner, self.target = identifier(spec["owner"]), identifier(spec["target"])
        ensure(set(spec) == {"owner", "target", "snapshot", "plan", "k1", "mix", "assets", "video",
                             "timeline", "inputs", "decision", "ceiling"})
        ensure(type(spec["ceiling"]) is int and 0 < spec["ceiling"] < 2**40)
        for field in set(spec) - {"owner", "target", "ceiling"}:
            ensure(type(spec[field]) is str and len(spec[field]) == 64 and bytes.fromhex(spec[field]).hex() == spec[field])
        ensure(spec["ceiling"] <= min(capacity.file, capacity.batch), "capacity")
        self.reference, self.inspect = reference, inspect
        self.binding = dict(spec, source="isolated" if volume.purpose=="test" else "registered-acceptance/1", reference=digest(reference), epoch=str(core.epoch),
                            instance=str(instance), role="render", volume=volume.binding)

    def _lock(self, db, mode):
        self.core.gate(db, mode)
        ensure(head(db) == (self.batch, "RUNNING"), "stale")
        self.volume.bound(db)
        if self.volume.purpose=="media":
            self.volume.check_service(db,self.core,self.volume.authority().run)
        row = db.execute("""SELECT t.ordinal,t.samples,t.rate,t.allowed,f.checksum
            FROM studio.batches b JOIN studio.snapshots f ON f.draft_id=b.draft_id
            JOIN studio.targets t ON t.batch_id=b.id JOIN studio.stages s USING(batch_id,ordinal)
            JOIN studio.attempts a ON a.task_id=s.id AND a.version=s.version
            WHERE b.owner_id=%s AND b.id=%s AND b.cancel_id IS NULL AND t.plan_id=%s
            AND t.state='WAITING' AND t.registration IS NULL AND t.pending_boot IS NULL
            AND s.id=%s AND s.version=%s AND s.role='render' AND s.state='ACTIVE'
            AND a.id=%s AND a.instance=%s AND a.lease=%s AND a.state='ACTIVE' AND NOT a.released
            FOR UPDATE OF s,t,a""", (self.owner, self.batch, self.target, self.task, self.version,
                                    self.attempt, self.instance, self.lease)).fetchone()
        ensure(row and row[1:3] == clock(self.reference)
               and set(map(str, row[3])) == set(self.reference["allowed"])
               and row[4] == self.binding["snapshot"], "stale")
        return row[0]

    def _fresh(self, db):
        ensure(db.execute("""SELECT 1 FROM studio.attempts WHERE id=%s AND
             least(until_at,budget_end,last_progress+%s*interval '1 second')>clock_timestamp()""",
                          (self.attempt, self.stall)).fetchone(), "stale")

    def _log(self, db, key, n, event, expiry=None):
        audit(db, self.batch, event, task=self.task, attempt=self.attempt, number=n,
              artifact=key, version=self.version, expiry=expiry)
        self._fresh(db)

    def reserve(self):
        with self.core.transaction() as (db, mode):
            n = self._lock(db, mode)
            ensure(not db.execute("SELECT 1 FROM studio.candidates WHERE target=%s", (self.target,)).fetchone(),
                   "conflict")
            size = self.binding["ceiling"]
            pool(db, self.volume, self.capacity, size, kind="films")
            key = uuid4()
            db.execute("""INSERT INTO studio.candidates(id,owner_id,batch_id,ordinal,target,task,
                attempt,generation,volume_id,binding,reserved) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                       (key, self.owner, self.batch, n, self.target, self.task, self.attempt, self.version,
                        self.volume.volume_id, json.dumps(self.binding), size))
            self._log(db, key, n, "candidate_writing")
            return key

    @contextmanager
    def _pin(self, key, claim):
        with self.volume.target(key) as path, read_pin(path, False), path.open("rb") as src:
            info = plain(path)
            ensure(0 < info.st_size <= self.binding["ceiling"] and file_id(os.fstat(src.fileno())) == file_id(info))
            fact = dict(id=file_id(info), size=info.st_size, sha=hashlib.file_digest(src, "sha256").hexdigest())
            ensure(claim == fact, "conflict")
            yield path, fact, datetime.fromtimestamp(info.st_mtime_ns/1e9, timezone.utc)
            ensure(file_id(plain(path)) == fact["id"], "conflict")

    def written(self, key, claim):
        """Call on observed writer exit. File time is only usable inside this witnessed window."""
        with self._pin(key, claim) as (_, fact, stamp):
            with self.core.transaction() as (db, mode):
                n = self._lock(db, mode)
                row = db.execute("""SELECT binding,entity,started,expiry FROM studio.candidates
                        WHERE id=%s AND attempt=%s FOR UPDATE""", (key, self.attempt)).fetchone()
                ensure(row and row[0] == self.binding, "conflict")
                if row[1]:
                    ensure(row[1] == fact, "conflict")
                    self._fresh(db)
                    return row[3]
                ensure(row[2] <= stamp <= db.execute("SELECT clock_timestamp()").fetchone()[0], "clock")
                expiry = db.execute("""UPDATE studio.candidates SET entity=%s,generated=%s,
                    expiry=%s::timestamptz+interval '72 hours',reserved=0 WHERE id=%s RETURNING expiry""",
                                    (json.dumps(fact), stamp, stamp, key)).fetchone()[0]
                self._log(db, key, n, "candidate_closed", expiry)
                return expiry

    def review(self, key):
        """Only the trusted independent reader supplies observations. No locks held while decoding."""
        item = lookup(self.core, self.owner, self.batch, self.target)
        ensure(item["id"] == key and item["binding"] == self.binding and item["entity"]
               and not item["cancelled"] and item["consistent"] and not item["released"], "stale")
        with self._pin(key, item["entity"]) as (path, fact, stamp):
            ensure(stamp == item["generated"], "clock")
            with self.core.transaction() as (db, mode):
                self._lock(db, mode)
                self._fresh(db)
            challenge = digest([key.hex, self.binding, fact, str(self.attempt), self.version])
            observed = self.inspect(path, challenge)
            ensure(digest(self.reference) == self.binding["reference"])
            if self.reference.get("kind") in (KIND,OPENING):
                ensure(self.volume.purpose=="test" or self.reference["kind"]==KIND,"forbidden")
                def current(permit):
                    with self.core.transaction() as (db, mode):
                        self._lock(db, mode)
                        self._fresh(db)
                    return (permit.attempt, permit.execution) == (str(self.attempt), self.version)

                proof = verify_real(self.reference, observed, item, challenge, current)
            else:
                ensure(set(observed) == {"challenge", "file", "probe", "images", "audio"}
                       and observed["challenge"] == challenge and observed["file"] == fact["sha"], "forbidden")
                proof = compare(self.reference, observed)
            proof["challenge"] = challenge
            ensure(file_id(plain(path)) == fact["id"], "conflict")
            with self.core.transaction() as (db, mode):
                n = self._lock(db, mode)
                row = db.execute("""SELECT binding,entity,receipt,proof,expiry FROM studio.candidates
                    WHERE id=%s AND attempt=%s AND generation=%s FOR UPDATE""",
                                 (key, self.attempt, self.version)).fetchone()
                ensure(row and row[:2] == (self.binding, fact), "conflict")
                self._fresh(db)
                if row[2]:
                    ensure(row[3] == proof, "conflict")
                    return row[2]
                state = {"PASS": "VALID", "FAIL": "INVALID", "UNKNOWN": "WRITING"}[proof["qc"]]
                receipt = uuid4()
                db.execute("UPDATE studio.candidates SET state=%s,proof=%s,receipt=%s WHERE id=%s",
                           (state, json.dumps(proof), receipt, key))
                self._log(db, key, n, "candidate_"+proof["qc"].lower(), row[4])
                return receipt

    def verify(self, db, task, attempt, version, op, value, evidence):
        if (task, attempt, version, op) != (self.task, self.attempt, self.version, "finish"):
            return False
        row = db.execute("SELECT state,receipt FROM studio.candidates WHERE attempt=%s", (attempt,)).fetchone()
        return row == ("VALID" if value == "ok" else "INVALID", evidence)
