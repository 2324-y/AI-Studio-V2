"""Batch admission. The immutable accepted row is also the account-scoped receipt."""

import hashlib
import json
import re
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from .accounts import Rejected, session_owner
from .storage_db import queue_transaction
from .submission import freeze, preview
from .volume import Refused


def ensure(condition, reason="invalid"):
    if not condition:
        raise Rejected(reason)


def frame_keys(snapshot, ordinal, contributions):
    """Resolve frames under the contributing target's own frozen authorization."""
    goals = [g for g in snapshot["targets"] if g["number"] == ordinal]
    ensure(len(goals) == 1 and contributions, "stale")
    allowed = {r["version"]: r["asset"] for r in goals[0]["allowed"]}
    ids = {x["version"]: x["sha256"] for x in snapshot["assets"]
           if x["role"] == "VISUAL" and x["asset"] == allowed.get(x["version"])}
    ensure(ids.keys() == allowed.keys(), "stale")
    used = set()
    for _, version, index in contributions:
        ensure(version in ids and type(index) is int and index >= 0, "stale")
        key = ids[version], index
        ensure(key not in used, "conflict")
        used.add(key)
    return used


def identifier(value):
    try:
        if type(value) is str and str(UUID(value)) == value:
            return UUID(value)
    except ValueError:
        pass
    raise Rejected("invalid")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def audit(db, batch, event, *, task=None, attempt=None, error=None, number=None,
          artifact=None, version=None, expiry=None):
    db.execute("""INSERT INTO studio.queue_events(batch_id,task_id,attempt_id,module_name,
        error_code,event,ordinal,artifact_id,execute_version,original_expiry)
        VALUES (%s,%s,%s,'queue',%s,%s,%s,%s,%s,%s)""",
               (batch, task, attempt, error, event, number, artifact, version, expiry))


@dataclass(frozen=True)
class Core:
    config: object
    connect: object
    epoch: UUID

    def transaction(self):
        return queue_transaction(self.config, self.connect)

    def gate(self, db, mode, *, admitting=False):
        row = db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton FOR SHARE").fetchone()
        ensure(type(self.epoch) is UUID and row == (self.epoch, True), "closed")
        ensure(mode.mode in (("NORMAL",) if admitting else ("NORMAL", "DRAINING")), "closed")


def _receipt(db, uid, key, fingerprint):
    prior = db.execute("""SELECT id,number,quantity,fingerprint FROM studio.batches
        WHERE owner_id=%s AND request_id=%s""", (uid, key)).fetchone()
    if prior:
        ensure(prior[3] == fingerprint, "conflict")
        return dict(batch=str(prior[0]), number=prior[1], count=prior[2])


def _write_targets(db, batch, targets):
    voices = set()
    for item in targets:
        voice = identifier(item["narration"]["version"])
        ordinal = item["number"]
        db.execute("""INSERT INTO studio.targets(batch_id,ordinal,plan_id,voice,samples,rate,allowed)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                   (batch, ordinal, uuid4(), voice, item["samples"], item["rate"],
                    [identifier(a["version"]) for a in item["allowed"]]))
        for role in (("render",) if voice in voices else ("analysis", "music", "render")):
            db.execute("""INSERT INTO studio.stages(id,batch_id,voice,ordinal,role)
                     VALUES (%s,%s,%s,%s,%s)""",
                       (uuid4(), batch, voice, ordinal if role == "render" else None, role))
        voices.add(voice)


def declaration(draft, review):
    return digest(["independent-originals/1", draft, review])


def submission_id(draft, review, claim=None):
    if claim is None:
        return digest([draft, review])
    ensure(claim == declaration(draft, review), "stale")
    return digest([draft, review, claim])


class Admission:
    def __init__(self, core, drafts, *, single_trial=False, accepting=None, witness=None):
        self.witness = witness
        self.accepting = accepting
        self.single_trial = single_trial
        self.core = core
        self.drafts = drafts

    def review(self, token, draft):
        view = preview(self.drafts, token, identifier(draft))
        result = dict(view.public(), review=view.checksum)
        if self.accepting is not None:
            ensure(self.accepting(), "closed")
            result["originals"] = declaration(draft, view.checksum)
        return result

    def submit(self, token, draft, request, review, *, originals=None):
        did, key = identifier(draft), identifier(request)
        ensure(type(review) is str and re.fullmatch("[a-f0-9]{64}", review))
        ensure((self.accepting is None) == (originals is None))
        fingerprint = submission_id(draft, review, originals)

        def lookup(db):
            uid = session_owner(db, token)
            return uid, _receipt(db, uid, key, fingerprint)

        with self.core.transaction() as (db, mode):
            _, old = lookup(db)
            if old:
                return old
            ensure(mode.mode == "NORMAL", "closed")
        # Another submit may commit between either preview read and this final transaction.
        try:
            view = preview(self.drafts, token, did)
        except (Refused, Rejected):
            with self.core.transaction() as (db, _):
                _, old = lookup(db)
                if old:
                    return old
            raise
        return self.commit(token, did, key, review, view)

    def commit(self, token, did, key, review, view):
        """Core-only second half, with a server-produced, revalidated preview."""
        claim = declaration(str(did), review) if self.accepting is not None else None
        fingerprint = submission_id(str(did), review, claim)
        begin = time.monotonic_ns()
        with self.core.transaction() as (db, mode):
            uid = session_owner(db, token)
            prior = _receipt(db, uid, key, fingerprint)
            if prior:
                return prior
            self.core.gate(db, mode, admitting=True)
            ensure(self.accepting is None or self.accepting(), "closed")
            ensure(view.checksum == review, "stale")
            ensure(not db.execute("""SELECT 1 FROM studio.batches
                WHERE owner_id=%s AND closed IS NULL""", (uid,)).fetchone(), "busy")
            # A transactional counter, not a sequence. Its lock lasts through commit.
            number, = db.execute("""UPDATE studio.fifo SET last_number=last_number+1
                WHERE singleton RETURNING last_number""").fetchone()
            guard = getattr(self.drafts, "submission_guard", None)
            if guard is not None:
                ensure(guard(db, uid, did, number, json.loads(view.payload)) is True, "limited")
            if self.single_trial:
                ensure(number == 1 and len(json.loads(view.payload)["targets"]) == 1, "limited")
            session_owner(db, token)
            freeze(db, self.drafts, token, did, view)
            goals = json.loads(view.payload)["targets"]
            batch = uuid4()
            db.execute("""INSERT INTO studio.batches(id,owner_id,draft_id,request_id,
                fingerprint,number,quantity) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                       (batch, uid, did, key, fingerprint, number, len(goals)))
            _write_targets(db, batch, goals)
            audit(db, batch, "accepted")
            ensure(self.accepting is None or self.accepting(), "closed")
            session_owner(db, token)
            result = _receipt(db, uid, key, fingerprint)
            if self.witness is not None:
                tx, accepted = db.execute("""SELECT txid_current(),accepted FROM studio.batches
                    WHERE id=%s AND owner_id=%s""", (batch,uid)).fetchone()
                ensure(self.accepting(), "closed")
        if self.witness is not None:
            self.witness("committed_batch", batch=str(batch), tx=tx, epoch=str(self.core.epoch),
                         operation=str(key), owner=str(uid), before_ns=begin, after_ns=time.monotonic_ns(),
                         accepted=accepted.isoformat(), quantity=len(goals), snapshot=review)
        return result
