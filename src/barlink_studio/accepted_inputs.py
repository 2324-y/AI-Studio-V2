"""Physical copies for an accepted job. Keep snapshots, references and history immutable."""

import json
from uuid import UUID

from .admission import ensure
from .delivery import event, now, pinned, input_fence
from .reclaim import protection
from .recovery import source_hold


def _facts(db, svc, key, origin):
    # One immutable upload version, one closed batch. A claim cannot be
    # manufactured from an object's name or the upload digest alone.
    row = db.execute("""SELECT b.id,b.closed,s.revision,o.file_id,o.bytes,o.checksum,o.position,
            u.total,u.expected,b.quantity FROM studio.objects o
        JOIN studio.uploads u ON u.id=o.upload_id AND o.exited AND o.state='VALID'
        JOIN studio.input_refs r ON u.draft_id=r.draft_id AND u.asset_id=r.asset_id AND r.version=u.id
        JOIN studio.snapshots s ON s.draft_id=r.draft_id AND s.owner_id=u.owner_id
        JOIN studio.drafts d ON d.id=s.draft_id AND d.owner_id=s.owner_id
        JOIN studio.batches b ON b.draft_id=d.id AND b.owner_id=d.owner_id
        JOIN studio.delivery_root l ON l.run=%s AND l.volume=u.volume_id
        WHERE o.key=%s AND o.ticket IS NULL AND u.id=%s AND u.volume_id=%s AND u.state='VALID'
          AND u.confirmed=u.total AND u.reserved=0 AND d.state='ACCEPTED'
          AND b.closed IS NOT NULL AND b.accepted>=l.opened
          AND NOT EXISTS (SELECT FROM studio.objects x WHERE x.upload_id=u.id
              AND (NOT x.exited OR x.state IN ('WRITING','DELETING')))
          AND NOT EXISTS (SELECT FROM studio.candidates c WHERE c.id=o.key)
          AND NOT EXISTS (SELECT FROM studio.stages s1 JOIN studio.attempts a ON a.task_id=s1.id
              WHERE s1.batch_id=b.id AND NOT a.released)
          AND NOT EXISTS (SELECT FROM studio.stages s2 WHERE s2.batch_id=b.id
              AND s2.state IN ('ACTIVE','RETRY'))
          AND NOT EXISTS (SELECT FROM studio.transfers f JOIN studio.targets t ON t.registration=f.film
              WHERE t.batch_id=b.id AND f.state IN ('INTENT','ACTIVE','SENT','UNCERTAIN'))
          AND NOT EXISTS (SELECT FROM studio.targets t WHERE t.batch_id=b.id AND
              (t.pending_boot IS NOT NULL OR t.state NOT IN ('VERIFIED','CANCELLED','BOOT_CANCELLED','ISOLATED','FAILED')
               OR (t.state='VERIFIED' AND NOT EXISTS (SELECT FROM studio.publications p WHERE p.id=t.registration
                  AND p.run=l.run AND p.target=t.plan_id AND p.generation=t.registered_version
                  AND p.expiry=t.original_expiry AND p.owner_id=b.owner_id))))
          AND (SELECT count(*) FROM studio.targets t WHERE t.batch_id=b.id)=b.quantity
          AND NOT EXISTS (SELECT FROM studio.candidates c WHERE c.batch_id=b.id AND
              (c.state='WRITING' OR c.reserved<>0))
          AND NOT EXISTS (SELECT FROM studio.targets t WHERE t.batch_id<>b.id AND
              (u.id=t.voice OR u.id=ANY(t.allowed)))
          FOR UPDATE OF o""", (svc.run, key, origin, svc.volume.volume_id)).fetchone()
    if not row:
        return None
    batch, terminal, version, identity, size, digest, position, total, checksum, _ = row
    until, busy = source_hold(db, origin)
    if (busy is not False or (until is not None and now(db) < until)
            or not identity or not digest or size <= 0
            or (position == -1 and (size, digest) != (total, checksum))):
        return None
    return batch, terminal, version, dict(id=identity, size=size, sha=digest), position


def registered_input(db, svc, key, version, entity, origin):
    """None means an external materialization. Never fall through on an actual upload."""
    if not db.execute("SELECT 1 FROM studio.objects WHERE key=%s", (key,)).fetchone():
        return None
    row = _facts(db, svc, key, origin)
    return bool(row and row[2:4] == (version, entity) and db.execute(
        """SELECT 1 FROM studio.disposals d WHERE d.run=%s AND d.id=%s AND d.origin=%s
           AND d.kind='source' AND d.terminal=%s AND d.generation=%s AND d.entity=%s::jsonb
           AND EXISTS (SELECT 1 FROM studio.delivery_events e WHERE e.run=d.run AND e.object_id=d.id
           AND e.event='input_listed' AND e.facts->>'batch'=%s AND e.facts->>'position'=%s)""",
        (svc.run, key, origin, row[1], version, json.dumps(entity), str(row[0]), str(row[4]))).fetchone())


def schedule_inputs(svc, batch, *, limit=64):
    """Bounded idempotent sweep. Eligibility is rechecked at claim, arm and completion."""
    ensure(type(batch) is UUID and type(limit) is int and 0 < limit <= 100)
    with svc.core.transaction() as (db, mode):
        svc.gate(db, mode, normal=True)
        rows = db.execute("""SELECT o.key,u.id FROM studio.batches b
            JOIN studio.input_refs r ON r.draft_id=b.draft_id JOIN studio.uploads u ON r.version=u.id
            JOIN studio.objects o ON o.upload_id=u.id
            WHERE b.id=%s AND u.volume_id=%s AND b.closed IS NOT NULL AND o.state='VALID'
              AND NOT EXISTS (SELECT FROM studio.disposals WHERE id=o.key)
            ORDER BY o.key LIMIT %s""", (batch, svc.volume.volume_id, limit)).fetchall()
    listed = []
    for key, origin in rows:
        with svc.core.transaction() as (db, mode):
            svc.gate(db, mode, normal=True)
            first = _facts(db, svc, key, origin)
        if not first:
            continue
        _, terminal, version, entity, position = first
        with pinned(svc.volume, key, entity), svc.core.transaction() as (db, mode):
            svc.gate(db, mode, normal=True)
            ensure(first[0] == batch, "protected")
            draft, = db.execute("SELECT draft_id FROM studio.batches WHERE id=%s",(batch,)).fetchone()
            input_fence(db, draft)
            # A new download intent can arrive between the two independent reads.
            if db.execute("""SELECT 1 FROM studio.transfers f JOIN studio.targets t ON t.registration=f.film
                    WHERE t.batch_id=%s AND f.state IN ('INTENT','ACTIVE','SENT','UNCERTAIN')
                    LIMIT 1""",(batch,)).fetchone():
                continue
            ensure(first == _facts(db, svc, key, origin), "protected")
            at = now(db)
            ensure(at >= terminal, "early")
            deadline = protection(at, terminal)[1]
            added = db.execute("""INSERT INTO studio.disposals
                (id,run,kind,entity,generation,origin,terminal,deadline,blockers,state)
                VALUES (%s,%s,'source',%s,%s,%s,%s,%s,'{}','QUEUED') ON CONFLICT(id) DO NOTHING RETURNING id""",
                (key, svc.run, json.dumps(entity), version, origin, terminal, deadline)).fetchone()
            if added:
                event(db, svc.run, key, None, "input_listed", at, batch=batch, version=version,
                      origin=origin, position=position, terminal=terminal, deadline=deadline)
                listed.append(key)
    return listed


def finish_input(db, svc, key, version, entity, origin, lease):
    # Called only by the issuer after it has seen the entity absent under the
    # armed, versioned lease. One transaction covers both ledgers.
    owned = registered_input(db, svc, key, version, entity, origin)
    if owned is None:
        return
    ensure(owned and db.execute("""UPDATE studio.objects o SET state='DELETED',ticket=%s
        WHERE o.key=%s AND o.state='VALID' AND o.exited AND o.ticket IS NULL AND o.upload_id=%s
        AND EXISTS (SELECT FROM studio.disposals WHERE id=o.key AND run=%s AND state='DELETING'
            AND lease=%s AND armed IS NOT NULL) RETURNING o.key""",
        (lease, key, origin, svc.run, lease)).fetchone() == (key,), "stale")
