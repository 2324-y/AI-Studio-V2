"""Owner operations and bounded reconciliation, including non-publishing test facts."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from .accounts import administrator, record_activity, session_owner
from .admission import audit, digest, ensure, identifier
from .execution import head, occupied, revoke


@dataclass(frozen=True)
class Isolation:
    processes: bool
    writers: bool
    resources: bool
    publication: bool
    external: bool

    def safe(self):
        return all(x is True for x in vars(self).values())


@dataclass(frozen=True)
class Registration:
    artifact: UUID
    version: int
    expiry: datetime
    confirmed: bool


def register_fact(db, batch, number, fact):
    """Trusted evidence projection only. Never makes a file downloadable."""
    ensure(not db.execute("SELECT 1 FROM studio.delivery_root").fetchone(), "forbidden")
    ensure(type(fact) is Registration and type(fact.artifact) is UUID and type(fact.version) is int
           and fact.version > 0 and type(fact.expiry) is datetime and fact.expiry.tzinfo is not None)
    row = db.execute("SELECT state FROM studio.batches WHERE id=%s FOR UPDATE", (batch,)).fetchone()
    ensure(row and row[0] == "RUNNING", "closed")
    target = db.execute("""SELECT t.registration,t.registered_version,t.original_expiry,s.version,t.state
        FROM studio.targets t JOIN studio.stages s USING(batch_id,ordinal)
        WHERE t.batch_id=%s AND t.ordinal=%s FOR UPDATE OF t,s""", (batch, number)).fetchone()
    ensure(target, "invalid")
    ensure(not db.execute("""SELECT 1 FROM studio.candidates WHERE id=%s OR
        (batch_id=%s AND ordinal=%s)""", (fact.artifact, batch, number)).fetchone(), "forbidden")
    if target[0]:
        ensure(target[:3] == (fact.artifact, fact.version, fact.expiry), "conflict")
        return target[4]
    good = fact.confirmed is True and target[3] == fact.version and target[4] == "READY"
    state = "VERIFIED" if good else "REVIEW"
    db.execute("""UPDATE studio.targets SET registration=%s,registered_version=%s,original_expiry=%s,
        state=%s,review_reason=%s WHERE batch_id=%s AND ordinal=%s""",
               (fact.artifact, fact.version, fact.expiry, state, None if good else "registration_unknown",
                batch, number))
    if not good:
        db.execute("UPDATE studio.batches SET state='VERIFY' WHERE id=%s", (batch,))
        revoke(db, batch, "registration_hold")
    audit(db, batch, "verified" if good else "review", number=number, artifact=fact.artifact,
          version=fact.version, expiry=fact.expiry)
    return state


def finalize(db, batch, safety=None, *, seal_review=False, day_end=False):
    row = db.execute("SELECT state,quantity,closed FROM studio.batches WHERE id=%s FOR UPDATE",
                     (batch,)).fetchone()
    ensure(row, "forbidden")
    state, quantity, closed = row
    if closed:
        return state
    if occupied(db, batch):
        return "resource_held"
    if (day_end or state != "CANCELLING") and db.execute(
            """SELECT 1 FROM studio.candidates c WHERE c.batch_id=%s
             AND NOT (c.state='INVALID' AND c.reserved=0 AND c.entity IS NOT NULL AND c.receipt IS NOT NULL
                 AND (c.proof->>'qc' IS NOT DISTINCT FROM 'FAIL' OR (c.proof->>'qc'='NOT_RUN' AND c.proof->>'K2'='NOT_RUN'
        AND c.proof->>'reason'='writer_exit_before_qc' AND c.proof->'production'='false'::jsonb
        AND c.proof->>'attempt'=c.attempt::text AND c.proof->>'generation'=c.generation::text
        AND c.proof->>'previous'=c.binding->>'epoch' AND c.proof->>'receipt'=c.receipt::text
        AND c.proof->>'exit' ~ '^[0-9a-f]{64}$' AND c.proof->>'writer' ~ '^[0-9a-f]{64}$'
        AND c.proof->>'frontier' ~ '^[0-9a-f]{64}$'
        AND EXISTS(SELECT FROM studio.queue_events e WHERE e.event='candidate_aborted'
          AND e.error_code='writer_exit_before_qc' AND e.artifact_id=c.id AND e.attempt_id=c.attempt
          AND e.ordinal=c.ordinal AND e.batch_id=c.batch_id AND e.task_id=c.task
          AND e.original_expiry=c.expiry AND e.execute_version=c.generation)
        AND NOT EXISTS(SELECT FROM studio.publications p0 WHERE p0.target=c.target OR p0.id=c.id)) IS TRUE)
                 AND c.proof->>'entity' IS NOT DISTINCT FROM c.entity->>'sha'
                 AND EXISTS(SELECT FROM studio.attempts a WHERE a.id=c.attempt AND a.released
                    AND a.version=c.generation AND a.state IN ('FAILED','REVOKED'))
                 AND NOT EXISTS(SELECT FROM studio.publications WHERE target=c.target))
             AND NOT EXISTS(
                 SELECT 1 FROM studio.publications p WHERE p.id=c.id AND p.target=c.target
                 AND p.generation=c.generation AND p.expiry=c.expiry)""", (batch,)).fetchone():
        return "verification"
    targets = db.execute("""SELECT ordinal,state,registration,registered_version,original_expiry,pending_boot
        FROM studio.targets WHERE batch_id=%s ORDER BY ordinal FOR UPDATE""", (batch,)).fetchall()
    ensure(len(targets) == quantity, "stale")
    if any(t[5] or (t[1] == "REVIEW" and seal_review is not True) for t in targets):
        return "verification"
    # A candidate's counted projection must agree with its immutable publication, even on cancel.
    if db.execute("""SELECT 1 FROM studio.candidates c JOIN studio.targets t ON t.plan_id=c.target
            LEFT JOIN studio.publications p ON p.id=c.id JOIN studio.stages s ON s.id=c.task
            WHERE c.batch_id=%s AND (p.id IS NOT NULL OR t.state='VERIFIED') AND
            (p.id IS NULL OR t.state<>'VERIFIED' OR t.registration IS DISTINCT FROM c.id OR
             p.generation<>s.version OR t.registered_version IS DISTINCT FROM p.generation OR
             t.original_expiry IS DISTINCT FROM p.expiry)""", (batch,)).fetchone():
        return "verification"
    if day_end:
        # No unidentified registration may be reclassified as an ordinary cancellation.
        if state not in ("QUEUED", "RUNNING", "CANCELLING") or any(
                item in ("READY", "REVIEW") or
                (item != "VERIFIED" and any(v is not None for v in (reg, version, expiry)))
                for _, item, reg, version, expiry, _ in targets):
            return "verification"
        if type(safety) is not Isolation or not safety.safe():
            return "isolation_unknown"
        audit(db, batch, "day_end")
        if state != "CANCELLING" and any(t[1] == "WAITING" for t in targets):
            ensure(db.execute("""UPDATE studio.batches SET state='CANCELLING',cancel_id=gen_random_uuid()
                WHERE id=%s AND cancel_id IS NULL RETURNING id""", (batch,)).fetchone() == (batch,), "stale")
            state = "CANCELLING"
        else:
            day_end = False  # preserve the original user's cancellation
    complete = sum(t[1] == "VERIFIED" for t in targets)
    if (state != "CANCELLING" and complete != quantity and db.execute(
            """SELECT 1 FROM studio.stages WHERE batch_id=%s AND state IN ('ACTIVE','RETRY','PENDING')
               LIMIT 1""", (batch,)).fetchone()):
        return "work_pending"
    if type(safety) is not Isolation or not safety.safe():
        return "isolation_unknown"
    revoke(db, batch, "sealed")
    terminal = ("COMPLETE" if complete == quantity else "PARTIAL" if complete else
                "CANCELLED" if state == "CANCELLING" or any(t[1] in ("BOOT_CANCELLED", "CANCELLED")
                                                          for t in targets) else "FAILED")
    for number, item, reg, version, expiry, _ in targets:
        if item in ("VERIFIED", "CANCELLED", "BOOT_CANCELLED", "ISOLATED"):
            continue
        if item == "REVIEW":
            audit(db, batch, "exception", number=number, artifact=reg, version=version,
                  expiry=expiry, error="registration_unknown")
            continue
        end = "CANCELLED" if (not day_end or item != "FAILED") and state == "CANCELLING" else "ISOLATED"
        db.execute("UPDATE studio.targets SET state=%s WHERE batch_id=%s AND ordinal=%s",
                   (end, batch, number))
        audit(db, batch, "exception", number=number, artifact=reg, version=version,
              expiry=expiry, error=("day_end" if day_end else "user_cancel") if end == "CANCELLED"
              else "isolated_failure")
    db.execute("UPDATE studio.batches SET state=%s,closed=clock_timestamp() WHERE id=%s",
               (terminal, batch))
    audit(db, batch, "closed")
    return terminal


def reject_cache_demand(db, batch, number, target, required, capacity, safety):
    """No render attempt. Only an untouched eligible target can be declined."""
    from .execution import eligible
    ensure(type(safety) is Isolation and safety.safe(), "isolation_unknown")
    ensure(type(required) is int and type(capacity) is int and required > capacity > 0, "invalid")
    ensure(head(db) == (batch, "RUNNING") and not occupied(db, batch), "resource_held")
    row = db.execute("""SELECT s.id,s.version FROM studio.targets t JOIN studio.stages s
        ON s.batch_id=t.batch_id AND s.ordinal=t.ordinal AND s.voice=t.voice AND s.role='render'
        WHERE t.batch_id=%s AND t.ordinal=%s AND t.plan_id=%s AND t.state='WAITING'
          AND t.registration IS NULL AND t.registered_version IS NULL AND t.original_expiry IS NULL
          AND t.pending_boot IS NULL AND s.state='PENDING' AND s.version=0
          AND s.progress=0 AND s.retry_at IS NULL
          AND NOT EXISTS(SELECT FROM studio.attempts a WHERE a.task_id=s.id)
          AND NOT EXISTS(SELECT FROM studio.candidates c WHERE c.task=s.id OR c.target=t.plan_id
                       OR (c.batch_id=t.batch_id AND c.ordinal=t.ordinal))
          AND NOT EXISTS(SELECT FROM studio.publications p WHERE p.target=t.plan_id)
        FOR UPDATE OF t,s""", (batch, number, target)).fetchall()
    ensure(len(row)==1 and eligible(db, "render", batch)==row[0], "stale")
    task, version = row[0]
    ensure(db.execute("""UPDATE studio.stages SET state='FAILED' WHERE id=%s AND version=0
                       AND state='PENDING'""", (task,)).rowcount == 1, "stale")
    audit(db,batch,"cache_rejected",task=task,number=number,artifact=target,
          version=version,error="cache_capacity")


def reject_duplicate(db, batch, reason, safety):
    """Pre-claim only. Unknown ownership, earlier work or missing isolation aborts the transaction."""
    ensure(reason in ("duplicate_visual", "duplicate_capture"), "invalid")
    ensure(type(safety) is Isolation and safety.safe(), "isolation_unknown")
    ensure(head(db) == (batch, "QUEUED"), "stale")
    ensure(not occupied(db, batch), "resource_held")
    fresh = db.execute("""SELECT b.quantity + 2 * count(DISTINCT t.voice)
        FROM studio.batches b JOIN studio.targets t ON t.batch_id=b.id
        WHERE b.id=%s AND b.cancel_id IS NULL AND b.closed IS NULL
          AND NOT EXISTS (SELECT FROM studio.candidates WHERE batch_id=b.id)
          AND NOT EXISTS (SELECT FROM studio.stages s JOIN studio.attempts a ON a.task_id=s.id
                          WHERE s.batch_id=b.id)
        GROUP BY b.id HAVING count(*)=b.quantity AND bool_and(t.state='WAITING'
          AND t.registration IS NULL AND t.pending_boot IS NULL AND t.original_expiry IS NULL)""",
                       (batch,)).fetchone()
    ensure(fresh and not db.execute("""SELECT FROM studio.stages WHERE batch_id=%s
        AND (state<>'PENDING' OR version<>0 OR progress<>0 OR retry_at IS NOT NULL)""",
                                    (batch,)).fetchone(), "stale")
    changed = db.execute("""UPDATE studio.stages SET state='REVOKED'
                            WHERE batch_id=%s AND state='PENDING'""", (batch,))
    ensure(changed.rowcount == fresh[0], "stale")
    audit(db, batch, "input_rejected", error=reason)
    ensure(finalize(db, batch, safety) == "FAILED" and not occupied(db, batch), "resource_held")


def cancel(core, token, batch, request):
    bid, key = identifier(batch), identifier(request)
    with core.transaction() as (db, mode):
        uid = session_owner(db, token)
        db.execute("SELECT epoch FROM studio.queue_runtime WHERE singleton FOR SHARE")
        row = db.execute("""SELECT state,cancel_id,closed FROM studio.batches
            WHERE id=%s AND owner_id=%s FOR UPDATE""", (bid, uid)).fetchone()
        ensure(row, "forbidden")
        session_owner(db, token)
        old = db.execute("SELECT id FROM studio.batches WHERE owner_id=%s AND cancel_id=%s",
                         (uid, key)).fetchone()
        ensure(not old or old[0] == bid, "conflict")
        if not row[1]:
            core.gate(db, mode)
            ensure(not row[2] and mode.mode in ("NORMAL", "DRAINING"), "closed")
            db.execute("UPDATE studio.batches SET state='CANCELLING',cancel_id=%s WHERE id=%s",
                       (key, bid))
            revoke(db, bid, "cancel_stop")
            audit(db, bid, "cancel_requested")
            record_activity(db, uid)
            if row[0] == "QUEUED" and not occupied(db, bid):
                # Never dispatched, so no external result or surviving worker exists.
                finalize(db, bid, Isolation(True, True, True, True, True))
        else:
            ensure(row[1] == key, "conflict")
        return {"batch": batch, "cancel_requested": True}


def status(core, token, batch):
    bid = identifier(batch)
    with core.transaction() as (db, mode):
        uid = session_owner(db, token)
        row = db.execute("""SELECT number,state,closed FROM studio.batches
            WHERE owner_id=%s AND id=%s FOR SHARE""", (uid, bid)).fetchone()
        ensure(row, "forbidden")
        session_owner(db, token)
        number, state, closed = row
        ahead = db.execute("""SELECT count(*) FROM studio.batches WHERE closed IS NULL AND number<%s""",
                           (number,)).fetchone()[0]
        items = db.execute("""SELECT t.ordinal,t.state,s.progress,s.state,
                 EXISTS(SELECT FROM studio.stages q WHERE q.batch_id=t.batch_id AND q.voice=t.voice
                    AND (q.ordinal=t.ordinal OR q.ordinal IS NULL) AND q.state='RETRY'),
                 (SELECT jsonb_object_agg(q.role,jsonb_build_object('state',q.state,'progress',q.progress))
                  FROM studio.stages q WHERE q.batch_id=t.batch_id AND q.voice=t.voice
                     AND (q.ordinal=t.ordinal OR q.ordinal IS NULL))
                 FROM studio.targets t JOIN studio.stages s USING(batch_id,ordinal)
                 WHERE t.batch_id=%s ORDER BY t.ordinal""", (bid,)).fetchall()
        held = occupied(db, bid)
        reason = ("none" if closed else "verification" if state == "VERIFY" else
                  "stopping" if state == "CANCELLING" else "mode" if mode.mode not in ("NORMAL","DRAINING")
                  else "earlier_batch" if ahead else "retry" if any(r[4] for r in items)
                  else "resource" if held else "none")
        failure = None
        if state == "FAILED" and closed:
            record = db.execute("""SELECT error_code FROM studio.queue_events
                WHERE batch_id=%s AND event='input_rejected'
                  AND error_code IN ('duplicate_visual','duplicate_capture')""", (bid,)).fetchone()
            failure = record[0] if record else None
        return dict(batch=batch, state=state, number=number, position=None if closed else ahead+1,
                    **({"input_error": failure} if failure else {}),
                    waiting=reason, targets=[dict(number=n, state=t, render_progress=p, render=s, stages=stages)
                                             for n,t,p,s,_,stages in items])


def overview(core, token):
    with core.transaction() as (db, mode):
        administrator(db, token)
        rows = db.execute("""SELECT b.id,b.state,s.role,s.state,s.progress,
            EXISTS(SELECT FROM studio.attempts a WHERE a.task_id=s.id AND NOT a.released)
            FROM studio.batches b JOIN studio.stages s ON b.id=s.batch_id
            WHERE b.closed IS NULL ORDER BY b.number,s.id""").fetchall()
        return dict(mode=str(mode.mode), tasks=[dict(group=digest(str(b))[:16], batch_state=bs,
                    stage=role, state=state, progress=p, occupied=busy) for b,bs,role,state,p,busy in rows])
