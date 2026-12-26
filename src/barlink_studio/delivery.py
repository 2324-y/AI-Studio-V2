"""Core-only issuance against an operator-provisioned isolated database and test volume."""
import hashlib
import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from .admission import audit, ensure, frame_keys
from .candidate_review import compare, digest
from .candidate_store import lookup
from .real_candidate import KIND, OPENING, clock, verify_real
from .volume import file_id, plain, read_pin


def registered_voice(proof, binding, volume, owner, target, key, attempt, version, entity):
    """Restricted QA is immutable. A change of release authority cannot rewrite that evidence."""
    return (type(proof) is dict and type(binding) is dict and proof.get("checker") == KIND
            and proof.get("qc") == proof.get("isolated_k2") == "PASS"
            and proof.get("K2") == "pending" and proof.get("production") is False
            and proof.get("publish") is False and proof.get("download") is False
            and all(type(proof.get(k)) is int and proof[k] == 0 for k in ("missing", "faults"))
            and binding.get("source") == "registered-acceptance/1" and binding.get("role") == "render"
            and binding.get("volume") == volume.binding and binding.get("owner") == str(owner)
            and binding.get("target") == str(target) and binding.get("reference")
            and binding["reference"] == proof.get("reference")
            and proof.get("challenge") == digest([key.hex, binding, entity, str(attempt), version]))


def check_registered(db, service, key, owner):
    # Match immutable publication generation, not the new process epoch after restart.
    row = db.execute("""SELECT c.proof,c.binding,c.target,c.attempt,c.generation,c.entity
        FROM studio.candidates c JOIN studio.publications p ON p.id=c.id
        JOIN studio.targets t ON t.plan_id=c.target AND t.registration=c.id AND t.batch_id=c.batch_id
        JOIN studio.batches b ON b.id=c.batch_id AND b.owner_id=c.owner_id
        WHERE c.id=%s AND c.owner_id=%s AND c.volume_id=%s AND p.run=%s
          AND c.target=p.target AND p.owner_id=c.owner_id AND p.entity=c.entity
          AND p.generation=c.generation AND t.registered_version=c.generation
          AND p.expiry=t.original_expiry AND p.expiry=c.expiry AND c.state='VALID'""",
        (key, owner, service.volume.volume_id, service.run)).fetchone()
    ensure(row and registered_voice(row[0], row[1], service.volume, owner, row[2], key,
                                    row[3], row[4], row[5]), "forbidden")


def input_fence(db, draft):
    # Both callers perform the second read *after* taking this transaction lock.
    # READ COMMITTED then observes the winning intent or source lease.
    ensure(type(draft) is UUID, "stale")
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,953))", (str(draft),))


def now(db):
    return db.execute("SELECT clock_timestamp() AS delivery_time").fetchone()[0]


def event(db, run, key, op, name, at, **facts):
    db.execute("""INSERT INTO studio.delivery_events(run,object_id,operation,event,observed,facts)
        VALUES (%s,%s,%s,%s,%s,%s)""", (run, key, op, name, at, json.dumps(facts, default=str)))


@contextmanager
def pinned(volume, key, entity):
    with volume.target(key) as path, read_pin(path, False), volume.read(key, entity["id"]) as stream:
        s = os.fstat(stream.fileno())
        ensure(file_id(s) == entity["id"] and 0 < s.st_size == entity["size"] and s.st_nlink == 1
               and hashlib.file_digest(stream, "sha256").hexdigest() == entity["sha"], "conflict")
        stream.seek(0)
        ensure(file_id(plain(path)) == entity["id"], "conflict")
        yield stream


@dataclass(frozen=True)
class Delivery:
    core: object
    volume: object
    run: UUID

    def gate(self, db, mode, *, normal=False):
        self.core.gate(db, mode, admitting=normal)
        return self.boundary(db, getattr(self.core,"epoch",None))

    def boundary(self, db, epoch):
        ensure(type(self.run) is UUID and type(epoch) is UUID and self.core.epoch==epoch, "forbidden")
        if self.volume.purpose!="test":
            self.volume.check_service(db,self.core,self.run)
        self.volume.bound(db)
        # Only the provisioning role can create this row. No enrollment via a business request.
        row = db.execute("""SELECT opened FROM studio.delivery_root
            WHERE run=%s AND database_name=current_database() AND volume=%s AND binding=%s""",
                         (self.run, self.volume.volume_id, self.volume.binding)).fetchone()
        ensure(row, "forbidden")
        return row[0]

    def publish(self, owner, batch, target, version, receipt, request, reference, observation, plan, k1):
        ensure(all(type(x) is UUID for x in (owner, batch, target, receipt, request))
               and type(version) is int and version > 0)
        item = lookup(self.core, owner, batch, target)
        key, entity, binding = item["id"], item["entity"], item["binding"]
        ensure(item["state"] == "VALID" and item["volume"] == self.volume.volume_id
               and item["receipt"] == receipt and version == item["version"] and item["released"]
               and item["consistent"] and entity and item["delivery_origin"] is False
               and binding["owner"] == str(owner) and binding["target"] == str(target)
               and binding["volume"] == self.volume.binding and binding["source"] ==
               ("isolated" if self.volume.purpose=="test" else "registered-acceptance/1")
               and binding["role"] == "render" and binding["epoch"] == str(self.core.epoch)
               and hashlib.sha256(plan).hexdigest() == binding["plan"]
               and hashlib.sha256(k1).hexdigest() == binding["k1"], "forbidden")
        challenge = digest([key.hex, binding, entity, str(item["attempt"]), version])
        real = reference.get("kind") in (KIND,OPENING)
        if self.volume.purpose=="media":
            ensure(reference.get("kind")==KIND and owner in self.volume.authority().owners, "forbidden")
        if real:
            def completed(permit):
                checked = lookup(self.core, owner, batch, target)
                return (permit.attempt == str(item["attempt"]) and permit.execution == version
                        and checked == item and checked["released"] and checked["unexpired"]
                        and checked["target_state"] == "READY" and not checked["cancelled"])

            proof = verify_real(reference, observation, item, challenge, completed)
        else:
            ensure(reference["kind"] == "numbered", "forbidden")
            proof = compare(reference, observation)
        proof["challenge"] = challenge
        if self.volume.purpose == "media":
            ensure(registered_voice(proof,binding,self.volume,owner,target,key,item["attempt"],version,entity),
                   "forbidden")
        ensure(proof == item["proof"] and proof["qc"] == "PASS"
               and proof["K2"] == "pending" and not proof["production"] and not proof["missing"]
               and not proof["faults"] and observation["challenge"] == proof["challenge"]
               and observation["file"] == entity["sha"] and binding["reference"] == proof["reference"],
               "forbidden")
        frames = reference["used"] if real else frame_usage(reference)
        native, rate = clock(reference)
        fp = digest([str(x) for x in (owner, batch, target, key, version, receipt, proof["report"])])
        with self.core.transaction() as (db, mode):
            self.gate(db, mode)
            if self._previous(db, request, fp):
                return key
        with pinned(self.volume, key, entity), self.core.transaction() as (db, mode):
            opened = self.gate(db, mode)
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,84))", (str(request),))
            # Cancellation locks the account before the batch. Acquire the publication
            # account lock in that order. SHARE also fences non-key changes to enabled,
            # role and cancelled_at through commit, unlike a foreign-key lock.
            ensure(db.execute("""SELECT user_id FROM studio.accounts WHERE user_id=%s
                AND enabled AND cancelled_at IS NULL AND role='user' FOR SHARE""",
                              (owner,)).fetchone(), "forbidden")
            state = db.execute("""SELECT state,cancel_id,accepted FROM studio.batches WHERE id=%s
                AND owner_id=%s FOR UPDATE""", (batch, owner)).fetchone()
            if self._previous(db, request, fp):
                return key
            ensure(state and state[:2] == ("RUNNING", None) and state[2] >= opened, "closed")
            row = db.execute("""SELECT c.started,c.generated,c.expiry,c.entity,c.binding,c.proof,t.samples,
                       t.allowed,f.checksum,a.instance,t.ordinal,f.payload
                FROM studio.candidates c JOIN studio.targets t ON t.plan_id=c.target
                JOIN studio.stages s ON s.id=c.task AND s.batch_id=t.batch_id AND s.ordinal=t.ordinal
                JOIN studio.attempts a ON a.id=c.attempt AND a.task_id=s.id
                JOIN studio.batches b ON b.id=t.batch_id
                JOIN studio.snapshots f ON f.draft_id=b.draft_id AND f.owner_id=c.owner_id
                WHERE c.id=%s AND c.target=%s AND c.batch_id=%s AND t.batch_id=c.batch_id AND c.owner_id=%s
                AND c.receipt=%s AND c.volume_id=%s AND c.ordinal=t.ordinal AND c.generation=%s
                AND c.state='VALID' AND c.reserved=0 AND t.state='READY' AND t.pending_boot IS NULL
                AND t.registration IS NULL AND s.role='render' AND s.version=c.generation AND s.state='DONE'
                AND a.version=s.version AND a.released AND a.state='DONE' AND t.rate=%s
                AND c.task=%s AND c.attempt=%s FOR UPDATE OF c,t,s,a""",
                (key, target, batch, owner, receipt, self.volume.volume_id, version,
                 rate, item["task"], item["attempt"])).fetchone()
            ensure(row and row[0] >= state[2] and row[3:6] == (entity, binding, proof)
                   and row[6] == native and set(map(str, row[7])) == set(reference["allowed"])
                   and row[8] == binding["snapshot"] and str(row[9]) == binding["instance"], "stale")
            events = db.execute("""SELECT event,artifact_id FROM studio.queue_events
                WHERE batch_id=%s AND task_id=%s AND attempt_id=%s AND execute_version=%s
                AND event IN ('candidate_pass','result','released') ORDER BY recorded""",
                (batch, item["task"], item["attempt"], version)).fetchall()
            ensure(events == [("candidate_pass", key), ("result", None), ("released", None)], "stale")
            prior = db.execute("""SELECT e.facts->'frames',t.ordinal FROM studio.publications p
                JOIN studio.candidates c ON c.id=p.id
                LEFT JOIN studio.targets t ON t.batch_id=c.batch_id AND t.plan_id=p.target
                LEFT JOIN studio.delivery_events e
                  ON e.run=p.run AND e.object_id=p.id AND e.event='published'
                WHERE c.batch_id=%s AND p.run=%s""", (batch, self.run)).fetchall()
            ensure(hashlib.sha256(row[11]).hexdigest() == row[8], "stale")
            snapshot = json.loads(row[11])
            usage = frame_keys(snapshot, row[10], frames)
            for previous, ordinal in prior:
                ensure(usage.isdisjoint(frame_keys(snapshot, ordinal, previous)), "conflict")
            at = now(db)
            ensure(row[1] == item["generated"] and row[2] == row[1]+timedelta(hours=72)
                   and row[1] <= at < row[2], "closed")
            db.execute("""INSERT INTO studio.publications
                (id,run,request,fingerprint,owner_id,target,generation,entity,generated,expiry,published)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (key, self.run, request, fp, owner, target, version, json.dumps(entity), row[1], row[2], at))
            db.execute("""UPDATE studio.targets SET state='VERIFIED',registration=%s,
                registered_version=%s,original_expiry=%s WHERE plan_id=%s""", (key, version, row[2], target))
            audit(db, batch, "test_published", number=row[10], artifact=key, task=item["task"],
                  attempt=item["attempt"], version=version, expiry=row[2])
            event(db, self.run, key, request, "published", at, owner=owner, batch=batch, target=target,
                  attempt=item["attempt"], version=version, expiry=row[2], sha=entity["sha"], frames=frames,
                  policy="saved-mp4-v1")
            return key

    def _previous(self, db, request, fp):
        row = db.execute("SELECT run,fingerprint FROM studio.publications WHERE request=%s",
                         (request,)).fetchone()
        ensure(not row or row == (self.run, fp), "conflict")
        return bool(row)


def frame_usage(reference):
    """The immutable publication event keeps every numbered contribution after deletion."""
    frames = [[frame, source, index] for frame, image in enumerate(reference["sequence"])
              for source, index, _ in image["links"]]
    ensure(frames and len({(v, i) for _, v, i in frames}) == len(frames), "conflict")
    return frames
