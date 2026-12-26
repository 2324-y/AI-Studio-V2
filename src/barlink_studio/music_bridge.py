"""Core-owned single-flight music stage. Queue claims remain DEV-04 claims."""
import hashlib
import json
import re
from contextlib import contextmanager
from uuid import UUID

from .admission import audit, digest, ensure, identifier
from .execution import Execution, grant_valid, head
from .fixed import identity
from .volume import fingerprint, identify, read_pin


def capability(*, environment=False, locked=False, gpu=False):
    missing = [name for name, ok in (("environment", environment), ("snapshot", locked),
                                      ("gpu", gpu)) if ok is not True]
    return {"ready": not missing, "missing": missing, "production": False}


def intention(kind, *, approved=None):
    if kind == "existing":
        ensure(type(approved) is UUID)
        return {"generate": False, "reference": str(approved)}
    ensure(approved is None and kind in ("none", "mystery", "showcase"))
    return {"generate": kind != "none", "style": kind}


def plan(owner, batch, voice, revision, samples, rate, style, snapshot, engine):
    ensure(all(type(x) is UUID for x in (owner, batch, voice, revision)))
    ensure(intention(style)["generate"] and re.fullmatch("[a-f0-9]{64}", snapshot)
           and re.fullmatch("[a-f0-9]{40}", engine))
    ensure(type(samples) is type(rate) is int and rate > 0 and 0 < samples <= rate * 60)
    spec = dict(owner=str(owner), batch=str(batch), voice=str(voice), revision=str(revision),
                samples=samples, rate=rate, style=style, snapshot=snapshot, engine=engine,
                parameters="instrumental-v1-8step-sdpa-pcm16", steps=8,
                requested=max(4, (samples + rate - 1)//rate), usable=(48000*samples+rate-1)//rate)
    # The seed is reproducible even before first commit. Never roll on redelivery.
    spec["seed"] = int(digest({k: spec[k] for k in ("parameters", "style", "samples", "rate")})[:7], 16)
    return spec


class MusicExecution(Execution):
    """Only Core constructs plans, supplies preflight headroom and witnesses file/QC facts."""

    def __init__(self, core, limits, styles, snapshot, engine, volume, available, witness, *, output=None):
        super().__init__(core, limits, self._confirm)
        self.styles = dict(styles)
        self.snapshot, self.engine, self.volume = snapshot, engine, volume
        self.available, self.witness = available, witness
        # Core configuration only. Flat, exclusive output directory pinned at provisioning.
        self.output = output
        self.binding = volume
        if output is not None:
            root, folder = output
            ensure(root.is_absolute() and root.parent == type(root)(root.anchor))
            self.binding = digest([volume, folder])
            self._check_root()

    def route(self, task):
        """Core-only zero-inference route, based on the same trusted immutable intent map."""
        choice = self.styles.get(task)
        if type(choice) is tuple and len(choice) == 2:
            kind, approved = choice
        else:
            kind, approved = choice, None
        route = intention(kind, approved=approved)
        ensure(not route["generate"])
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            current = head(db)
            ensure(current and current[1] in ("QUEUED", "RUNNING"), "closed")
            batch = current[0]
            row = db.execute("""SELECT s.state,b.owner_id,b.draft_id FROM studio.stages s
                JOIN studio.batches b ON b.id=s.batch_id JOIN studio.stages a
                ON a.batch_id=b.id AND a.voice=s.voice AND a.role='analysis'
                WHERE s.id=%s AND s.batch_id=%s AND s.role='music' AND s.version=0
                AND a.state='DONE' FOR UPDATE OF s""", (task, batch)).fetchone()
            ensure(row and row[0] in ("DONE", "PENDING"), "closed")
            if approved is not None:
                ensure(db.execute("""SELECT 1 FROM studio.input_refs r JOIN studio.uploads u
                    ON r.version=u.id AND r.asset_id=u.asset_id AND r.draft_id=u.draft_id
                    WHERE r.draft_id=%s AND u.owner_id=%s AND u.role='BGM' AND u.state='VALID'
                    AND u.id=%s FOR SHARE OF u""", (row[2], row[1], approved)).fetchone(), "forbidden")
            event = "music_existing" if approved else "music_none"
            if row[0] == "DONE":
                ensure(db.execute("""SELECT event,artifact_id FROM studio.queue_events
                    WHERE batch_id=%s AND task_id=%s AND event IN ('music_none','music_existing')""",
                    (batch, task)).fetchall() == [(event, approved)], "conflict")
            else:
                db.execute("UPDATE studio.batches SET state='RUNNING' WHERE id=%s", (batch,))
                db.execute("UPDATE studio.stages SET state='DONE',progress=100 WHERE id=%s", (task,))
                audit(db, batch, event, task=task, artifact=approved)
            return route

    def request(self, instance, role, operation, data):
        ensure(role == "music", "forbidden")
        return super().request(instance, role, operation, data)

    def _claim(self, db, batch, instance, role):
        if not self.available:
            return {"waiting": "gpu"}
        # Serialize by FIFO head in Execution.request. Unreconciled external work stays held.
        if db.execute("""SELECT 1 FROM studio.music_beds m JOIN studio.attempts a ON m.attempt=a.id
                       WHERE NOT a.released OR m.state IN ('WRITING','STARTED')""").fetchone():
            return {"waiting": "music"}
        grant = super()._claim(db, batch, instance, role)
        if "waiting" in grant:
            return grant
        task = identifier(grant["task"])
        rows = db.execute("""SELECT DISTINCT b.owner_id,u.asset_id,u.id,t.samples,t.rate
            FROM studio.stages s JOIN studio.batches b ON s.batch_id=b.id
            JOIN studio.targets t ON t.batch_id=b.id AND t.voice=s.voice
            JOIN studio.uploads u ON u.id=t.voice AND u.owner_id=b.owner_id AND u.draft_id=b.draft_id
            WHERE s.id=%s AND u.role='NARRATION' AND u.state='VALID'
            AND t.samples=u.samples AND t.rate=u.rate""", (task,)).fetchall()
        ensure(len(rows) == 1 and task in self.styles)
        owner, asset, version, samples, rate = rows[0]
        ensure(not db.execute("""SELECT 1 FROM studio.targets WHERE batch_id=%s AND voice=%s
            AND (samples<>%s OR rate<>%s OR state<>'WAITING' OR pending_boot IS NOT NULL)""",
            (batch, version, samples, rate)).fetchone(), "conflict")
        spec = plan(owner, batch, asset, version, samples, rate, self.styles[task],
                    self.snapshot, self.engine)
        logic = digest(spec)
        old = db.execute("SELECT DISTINCT logic FROM studio.music_beds WHERE task=%s", (task,)).fetchall()
        ensure(not old or old == [(logic,)], "conflict")
        reserve = 44 + spec["requested"]*192000
        ensure(self.available >= reserve + db.execute(
            "SELECT coalesce(sum(reserved),0) FROM studio.music_beds").fetchone()[0], "busy")
        db.execute("""INSERT INTO studio.music_beds(attempt,task,generation,logic,spec,volume_hash,
            reserved,state) VALUES (%s,%s,%s,%s,%s,%s,%s,'WRITING')""",
                   (identifier(grant["attempt"]), task, grant["version"], logic,
                    json.dumps(spec), self.binding, reserve))
        return dict(grant, logic=logic, spec=spec)

    def begin(self, instance, grant, file_id):
        """Once only. Caller has created a unique empty file outside the transaction."""
        aid = identifier(grant["attempt"])
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            ensure(head(db) == (identifier(grant["batch"]), "RUNNING") and grant_valid(db, aid), "stale")
            ensure(re.fullmatch("[a-f0-9]{64}", file_id))
            if self.output is not None:
                root, _ = self.output
                with read_pin(root, True):
                    self._check_root()
                    path = root / (aid.hex + ".wav")
                    with read_pin(path, False):
                        ensure(identity(path) == file_id and path.stat().st_size == 0, "conflict")
            row = db.execute("""UPDATE studio.music_beds m SET file_id=%s,state='STARTED'
                FROM studio.attempts a WHERE a.id=m.attempt AND a.instance=%s AND a.lease=%s
                AND m.attempt=%s AND m.generation=%s AND m.task=%s AND m.state='WRITING'
                AND m.volume_hash=%s AND m.logic=%s RETURNING m.spec""",
                (file_id, instance, identifier(grant["lease"]), aid, grant["version"],
                 identifier(grant["task"]), self.binding, grant["logic"])).fetchone()
            ensure(row == (grant["spec"],) and digest(row[0]) == grant["logic"], "conflict")
            audit(db, identifier(grant["batch"]), "music_begin", attempt=aid)

    def _confirm(self, db, task, attempt, version, op, value, evidence):
        fact = self.witness(attempt, version, op, value, evidence)
        if op == "progress" or value == "failed":
            return fact is True
        ensure(type(fact) is dict and fact.get("passed") is True, "forbidden")
        row = db.execute("""UPDATE studio.music_beds m SET state='VALID',evidence=%s,reserved=0,
            consumers=ARRAY(SELECT plan_id FROM studio.targets t JOIN studio.stages s
            ON t.batch_id=s.batch_id AND t.voice=s.voice WHERE s.id=m.task AND t.state='WAITING'
            AND t.pending_boot IS NULL ORDER BY t.ordinal) WHERE m.attempt=%s AND m.task=%s
            AND m.generation=%s AND m.file_id=%s AND m.state='STARTED' AND m.volume_hash=%s
            AND m.logic=%s AND m.reserved=%s RETURNING spec,cardinality(consumers)""",
            (json.dumps(fact), attempt, task, version, fact["identity"], self.binding,
             fact["logic"], fact["bytes"])).fetchone()
        ensure(row and row[1] and row[0]["usable"] == fact["usable"] and fact["rate"] == 48000
               and fact["channels"] == 2 and fact["samples"] == 48000*row[0]["requested"]
               and re.fullmatch("[a-f0-9]{64}", fact["sha256"]), "conflict")
        return True

    def abandon(self, attempt, *, reconciled):
        ensure(reconciled is True, "busy")
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            ensure(db.execute("""UPDATE studio.music_beds m SET state='INVALID'
                FROM studio.attempts a WHERE m.attempt=a.id AND a.id=%s AND a.released
                AND a.state IN ('FAILED','REVOKED') AND m.state IN ('WRITING','STARTED')
                RETURNING m.attempt""", (attempt,)).fetchone(), "busy")

    def _check_root(self):
        root, folder = self.output
        ensure(fingerprint(identify(root.anchor)) == self.volume
               and identity(root, True) == folder
               and self.binding == digest([self.volume, folder]), "conflict")

    def settle_invalid(self, attempt, generation):
        """Core maintenance only. No Worker path or deletion authority. Legacy unbound rows stay held."""
        ensure(type(attempt) is UUID and type(generation) is int and generation > 0)
        ensure(self.output is not None, "busy")
        root, _ = self.output
        path = root / (attempt.hex + ".wav")
        with read_pin(root, True), self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            row = db.execute("""SELECT s.batch_id,m.task,m.reserved FROM studio.music_beds m
                JOIN studio.attempts a ON a.id=m.attempt AND a.task_id=m.task AND a.version=m.generation
                JOIN studio.stages s ON s.id=m.task AND s.role='music'
                WHERE m.attempt=%s AND m.generation=%s AND m.volume_hash=%s AND m.state='INVALID'
                AND a.state IN ('FAILED','REVOKED') AND a.released AND m.consumers='{}'
                FOR UPDATE OF m""", (attempt, generation, self.binding)).fetchone()
            ensure(row, "busy")
            batch, task, reserved = row
            self._check_root()
            if not reserved:
                return 0
            # A dead writer in a private, non-reusable namespace cannot recreate this name.
            # Only ERROR_FILE_NOT_FOUND counts. Reject missing parent, offline, busy and redirects.
            try:
                with read_pin(path, False):
                    ensure(False, "busy")
            except FileNotFoundError as exc:
                ensure(exc.winerror == 2, "busy")
            try:
                path.lstat()
            except FileNotFoundError as exc:
                ensure(exc.winerror == 2, "busy")
            else:
                ensure(False, "busy")
            self._check_root()
            ensure(db.execute("""UPDATE studio.music_beds SET reserved=0 WHERE attempt=%s
                AND reserved=%s AND state='INVALID'""", (attempt, reserved)).rowcount == 1, "conflict")
            audit(db, batch, "music_reconciled", task=task, attempt=attempt, version=generation)
            return reserved

    def _reference(self, db, owner, consumer, logic, *, opening=False):
        row = db.execute("""SELECT m.attempt,m.evidence,m.spec,m.generation,b.state,t.state,t.pending_boot
            FROM studio.music_beds m JOIN studio.stages s ON s.id=m.task
            JOIN studio.batches b ON b.id=s.batch_id JOIN studio.targets t
            ON b.id=t.batch_id AND t.voice=s.voice WHERE b.owner_id=%s AND t.plan_id=%s
            AND t.plan_id=ANY(m.consumers) AND m.state='VALID' AND m.volume_hash=%s
            AND s.version=m.generation AND s.state='DONE' AND m.logic=%s FOR UPDATE OF m""",
            (owner, consumer, self.binding, logic)).fetchone()
        ensure(row and digest(row[2]) == logic, "forbidden")
        if opening:
            ensure(row[4] == "RUNNING" and row[5] == "WAITING" and row[6] is None, "closed")
        return row[:4]

    @contextmanager
    def borrow(self, owner, consumer, logic, resolve):
        def current():
            with self.core.transaction() as (db, mode):
                self.core.gate(db, mode)
                return self._reference(db, owner, consumer, logic, opening=True)
        row = current()
        aid, qc, spec, generation = row
        with resolve(aid, self.volume) as path, read_pin(path, False), path.open("rb") as f:
            ensure(identity(path) == qc["identity"] and path.stat().st_size == qc["bytes"]
                   and hashlib.file_digest(f, "sha256").hexdigest() == qc["sha256"], "conflict")
            ensure(current() == row, "stale")
            f.seek(0)
            yield f, dict(qc=qc, spec=spec, generation=generation, attempt=str(aid))

    def drop(self, owner, consumer, logic, *, settled):
        ensure(settled is True, "busy")
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            aid = self._reference(db, owner, consumer, logic)[0]
            db.execute("UPDATE studio.music_beds SET consumers=array_remove(consumers,%s) WHERE attempt=%s",
                       (consumer, aid))

    def evaluate(self, attempt, *, protected):
        """Start the ordinary eligibility clock only after all barriers, never unlink here."""
        if protected is not False:
            return None
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            return db.execute("""UPDATE studio.music_beds m SET state='DELETING',
                eligible_at=clock_timestamp() FROM studio.attempts a,studio.stages s,studio.batches b
                WHERE m.attempt=%s AND m.state='VALID' AND m.volume_hash=%s AND m.consumers='{}'
                AND a.id=m.attempt AND a.released AND s.id=m.task AND b.id=s.batch_id
                AND b.closed IS NOT NULL AND NOT EXISTS (SELECT FROM studio.attempts x
                JOIN studio.stages y ON x.task_id=y.id WHERE y.batch_id=b.id AND NOT x.released)
                RETURNING m.file_id,m.eligible_at""", (attempt, self.binding)).fetchone()
