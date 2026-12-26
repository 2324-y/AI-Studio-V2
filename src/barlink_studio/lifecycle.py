"""Core eligibility checks independent of the untrusted cleanup process."""
from .admission import ensure
from .accepted_inputs import registered_input
from datetime import timedelta
import json
from uuid import UUID

from .delivery import now, pinned, event
from .reclaim import Ticket, claim, complete, expire, protection
from .recovery import source_hold
from .transfer import enqueue, expire_confirmation


def queue_drafts(service, limit=12):
    """Take one expired draft. Resume its unclaimed objects on subsequent passes."""
    ensure(type(limit) is int and 1 <= limit <= 52)
    with service.core.transaction() as (db, mode):
        service.gate(db, mode, normal=True)
        row = db.execute("""SELECT d.id,d.owner_id,d.state FROM studio.drafts d
            WHERE d.state IN ('OPEN','DELETING')
              AND d.activity + interval '12 hours' <= clock_timestamp()
              AND NOT EXISTS (SELECT FROM studio.input_refs WHERE draft_id=d.id)
              AND NOT EXISTS (SELECT FROM studio.snapshots WHERE draft_id=d.id)
              AND NOT EXISTS (SELECT FROM studio.uploads u WHERE u.draft_id=d.id
                AND (u.volume_id<>%s OR u.reserved<>0 OR u.state IN ('RECEIVING','PREPARED')))
              AND NOT EXISTS (SELECT FROM studio.uploads u JOIN studio.objects o ON o.upload_id=u.id
                WHERE u.draft_id=d.id AND (NOT o.exited OR o.lease_until>clock_timestamp()
                  OR o.state='WRITING' OR (d.state='OPEN' AND o.state='DELETING')))
              AND (d.state='OPEN' OR EXISTS (
                SELECT FROM studio.uploads u JOIN studio.objects o ON o.upload_id=u.id
                WHERE u.draft_id=d.id AND o.state IN ('VALID','INVALID')))
            ORDER BY d.activity,d.id LIMIT 1 FOR UPDATE OF d SKIP LOCKED""",
            (service.volume.volume_id,)).fetchone()
        if not row:
            return 0
        draft, owner, state = row
        if state == 'OPEN':
            expire(db, owner, draft)
        pieces = db.execute("""SELECT o.key,o.file_id,o.bytes,o.checksum
            FROM studio.uploads u JOIN studio.objects o ON o.upload_id=u.id
            WHERE u.draft_id=%s AND u.volume_id=%s AND o.state IN ('VALID','INVALID')
            ORDER BY u.id,o.position,o.key LIMIT %s""", (draft,service.volume.volume_id,limit)).fetchall()
        if not pieces:
            db.execute("""UPDATE studio.drafts SET state='DELETED' WHERE id=%s AND state='DELETING'
                AND NOT EXISTS (SELECT FROM studio.uploads u JOIN studio.objects o ON o.upload_id=u.id
                    WHERE u.draft_id=%s AND o.state<>'DELETED')""", (draft,draft))
        event(db,service.run,draft,None,"draft_expiry",now(db),count=len(pieces))
    # No PG lock held while opening and hashing a potentially large source.
    for key, identity, size, checksum in pieces:
        schedule(service, key, "draft", 1, draft, dict(id=identity,size=size,sha=checksum), blockers=set())
    return len(pieces)


def queue_expired(service, key):
    with service.core.transaction() as (db, mode):
        service.gate(db, mode, normal=True)
        p = db.execute("""SELECT delivered,expiry,entity,generation FROM studio.publications
            WHERE id=%s AND run=%s FOR UPDATE""", (key,service.run)).fetchone()
        if p:
            expire_confirmation(db, service.run, key, now(db))
        ensure(p and not p[0] and not db.execute("""SELECT 1 FROM studio.transfers WHERE film=%s
            AND state IN ('ACTIVE','UNCERTAIN','SENT','SETTLED')""", (key,)).fetchone(), "busy")
        at = now(db)
        ensure(at >= p[1], "stale")
        if not db.execute("SELECT 1 FROM studio.disposals WHERE id=%s", (key,)).fetchone():
            enqueue(db,service.run,key,None,p[2],p[3],at)


def eligible(db, svc, key, kind, version, entity, origin):
    if kind != "film":
        return auxiliary(db,svc,key,kind,version,entity,origin)
    row = db.execute("""SELECT p.entity,p.expiry,p.delivered FROM studio.publications p
        JOIN studio.candidates c ON p.id=c.id JOIN studio.attempts a ON a.id=c.attempt
        JOIN studio.stages s ON s.id=c.task JOIN studio.targets t ON t.plan_id=c.target
        WHERE p.id=%s AND p.run=%s AND p.generation=%s AND p.entity=c.entity AND c.volume_id=%s
        AND c.generation=s.version AND s.version=p.generation AND a.released AND p.expiry=c.expiry
        AND t.registration=p.id AND t.pending_boot IS NULL AND t.state='VERIFIED'
        AND NOT EXISTS(SELECT 1 FROM studio.transfers WHERE film=p.id AND state IN ('ACTIVE','SENT','UNCERTAIN'))
        FOR UPDATE OF p""", (key,svc.run,version,svc.volume.volume_id)).fetchone()
    if not row or row[0]!=entity or origin!=row[2]:
        return False
    if origin is None:
        return now(db)>=row[1]
    return bool(db.execute("""SELECT 1 FROM studio.transfers WHERE id=%s AND film=%s AND state='SETTLED'
         AND ended<until_at AND sent=%s AND EXISTS
         (SELECT 1 FROM studio.delivery_events e WHERE e.run=%s AND e.object_id=%s
          AND e.operation=%s AND e.event='readback' AND e.facts->>'policy'='saved-mp4-v1'
          AND e.observed=studio.transfers.settled AND e.observed<studio.transfers.until_at
          AND e.facts->>'version'=%s AND e.facts->>'length'=%s)""",(origin, key, entity["size"], svc.run, key, origin, str(version), str(entity["size"]))).fetchone())


# Trusted Core registration only. Never accept a classification from the cleanup worker.
def schedule(svc, key, kind, version, origin, entity, *, blockers):
    ensure(type(key) is UUID and type(origin) is UUID and type(version) is int and version > 0)
    ensure(kind in ("draft", "single", "shared", "source", "invalid"))
    ensure(type(blockers) is set and all(type(k) is str and k for k in blockers))
    ensure(set(entity) == {"id", "sha", "size"} and type(entity["size"]) is int and entity["size"] > 0)
    with pinned(svc.volume, key, entity), svc.core.transaction() as (db, mode):
        svc.gate(db, mode, normal=True)
        at = now(db)
        if kind == "draft":
            uid, activity = db.execute("""SELECT owner_id,activity FROM studio.drafts
                WHERE id=%s FOR UPDATE""", (origin,)).fetchone()
            ensure(version == 1 and at >= activity + timedelta(hours=12))
            ticket = claim(db, svc.volume, uid, origin, key)
            ensure(ticket.identity == entity["id"])
            terminal = activity + timedelta(hours=12)
        elif kind == "invalid":
            result = db.execute("""SELECT b.closed FROM studio.candidates c
                JOIN studio.batches b ON b.id=c.batch_id WHERE c.id=%s AND b.id=%s
                AND c.state='INVALID' AND c.generation=%s AND c.volume_id=%s
                AND c.entity=%s::jsonb AND b.closed IS NOT NULL FOR UPDATE OF c""",
                                (key,origin,version,svc.volume.volume_id,json.dumps(entity))).fetchone()
            ensure(result, "protected")
            terminal, = result
        else:
            ensure(not db.execute("""SELECT 1 FROM studio.objects WHERE key=%s UNION ALL
                SELECT 1 FROM studio.candidates WHERE id=%s""", (key,key)).fetchone(), "protected")
            if kind == "single":
                row = db.execute("""SELECT coalesce(p.published,b.closed) FROM studio.targets t
                    JOIN studio.batches b ON b.id=t.batch_id LEFT JOIN studio.publications p
                    ON p.target=t.plan_id AND p.run=%s WHERE t.plan_id=%s AND
                    t.state IN ('VERIFIED','BOOT_CANCELLED','CANCELLED','ISOLATED','FAILED')
                    FOR SHARE OF t,b""", (svc.run,origin)).fetchone()
            elif kind == "shared":
                row = db.execute("SELECT closed FROM studio.batches WHERE id=%s FOR SHARE",
                                 (origin,)).fetchone()
            else:
                # Materialized source copy. The immutable input/usage ledger is never deleted.
                row = db.execute("""SELECT max(b.closed) FROM studio.targets t
                    JOIN studio.batches b ON b.id=t.batch_id WHERE t.voice=%s OR %s=ANY(t.allowed)""",
                                 (origin,origin)).fetchone()
            ensure(row and row[0] and row[0]>=svc.gate(db, mode), "protected")
            terminal = row[0]
        ensure(at >= terminal, "early")
        deadline = protection(at, terminal)[1] if kind in ("single","shared","source") else None
        db.execute("""INSERT INTO studio.disposals
            (id,run,kind,entity,generation,origin,terminal,deadline,blockers,state)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'QUEUED')""",
                   (key,svc.run,kind,json.dumps(entity),version,origin,terminal,deadline,sorted(blockers)))
        ensure(auxiliary(db,svc,key,kind,version,entity,origin,register=True), "protected")
        event(db,svc.run,key,None,"listed",at,kind=kind,terminal=terminal,deadline=deadline,
              version=version,origin=origin,blockers=sorted(blockers))


def clear_hold(svc, key, version, reason):
    """Only on confirmed release of this specific reference or pending decision."""
    with svc.core.transaction() as (db, mode):
        svc.gate(db, mode, normal=True)
        ensure(db.execute("""UPDATE studio.disposals SET blockers=array_remove(blockers,%s)
               WHERE run=%s AND id=%s AND generation=%s AND %s=ANY(blockers)
               AND state IN ('QUEUED','RETRY')""",(reason,svc.run,key,version,reason)).rowcount == 1)
        event(db,svc.run,key,None,"released_hold",now(db),reason=reason)


def auxiliary(db,svc,key,kind,version,entity,origin,*,register=False):
    if kind == "draft":
        return bool(db.execute("""SELECT 1 FROM studio.objects o JOIN studio.uploads u ON u.id=o.upload_id
            JOIN studio.drafts d ON d.id=u.draft_id WHERE o.key=%s AND u.volume_id=%s AND d.id=%s
            AND d.state='DELETING' AND d.activity+interval '12 hours'<=clock_timestamp()
            AND o.state='DELETING' AND o.exited AND o.ticket IS NOT NULL
            AND o.lease_until<=clock_timestamp() AND u.owner_id=d.owner_id AND u.reserved=0
            AND NOT EXISTS (SELECT FROM studio.snapshots WHERE draft_id=d.id)
            AND NOT EXISTS (SELECT FROM studio.uploads v LEFT JOIN studio.objects w ON w.upload_id=v.id
              WHERE v.draft_id=d.id AND (v.state IN ('RECEIVING','PREPARED') OR v.reserved<>0
                 OR v.volume_id<>u.volume_id OR NOT w.exited OR w.state='WRITING'
                 OR w.lease_until>clock_timestamp()))
            AND o.file_id=%s AND o.bytes=%s AND o.checksum=%s AND NOT EXISTS
            (SELECT 1 FROM studio.input_refs WHERE draft_id=d.id) FOR UPDATE OF d,u,o""",
            (key,svc.volume.volume_id,origin,entity["id"],entity["size"],entity["sha"])).fetchone())
    if kind == "source":
        registered = registered_input(db, svc, key, version, entity, origin)
        if registered is not None:
            return registered
        until, busy = source_hold(db,origin)
        return busy is False and (register or until is None or now(db)>=until)
    if kind == "invalid":
        return bool(db.execute("""SELECT 1 FROM studio.candidates c JOIN studio.attempts a ON a.id=c.attempt
             JOIN studio.stages s ON s.id=c.task JOIN studio.targets t ON t.plan_id=c.target
             WHERE c.id=%s AND c.batch_id=%s AND c.generation=%s AND c.volume_id=%s AND a.released
             AND a.version=c.generation AND s.version=c.generation AND c.state='INVALID'
             AND c.entity=%s::jsonb AND t.pending_boot IS NULL AND t.registration IS NULL
             AND t.state NOT IN ('READY','REVIEW','VERIFIED')
             AND NOT EXISTS(SELECT 1 FROM studio.publications WHERE target=t.plan_id)""",
             (key,origin,version,svc.volume.volume_id,json.dumps(entity))).fetchone())
    if kind not in ("single","shared"):
        return False
    return bool(db.execute("""SELECT 1 FROM studio.targets t JOIN studio.batches b ON b.id=t.batch_id
        WHERE ((%s='single' AND t.plan_id=%s) OR (%s='shared' AND b.id=%s AND b.closed IS NOT NULL))
        AND NOT EXISTS (SELECT 1 FROM studio.targets u WHERE u.batch_id=b.id
             AND (%s='shared' OR u.plan_id=t.plan_id) AND
             (u.pending_boot IS NOT NULL OR u.state IN ('REVIEW','WAITING','READY')))
        AND NOT EXISTS (SELECT 1 FROM studio.stages s JOIN studio.attempts a ON s.id=a.task_id
             WHERE s.batch_id=b.id AND (%s='shared' OR s.ordinal=t.ordinal) AND NOT a.released)""",
             (kind,origin,kind,origin,kind,kind)).fetchone())


def reconcile_draft(db,volume,key):
    row = db.execute("""SELECT u.owner_id,u.draft_id,o.file_id,o.ticket FROM studio.objects o
         JOIN studio.uploads u ON u.id=o.upload_id WHERE o.key=%s AND o.state='DELETING'""",
                     (key,)).fetchone()
    ensure(row,"stale")
    complete(db,volume,Ticket(volume.volume_id,row[0],row[1],key,row[2],row[3]))
