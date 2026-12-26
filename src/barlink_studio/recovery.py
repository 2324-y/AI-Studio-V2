"""Trusted Core reconciliation. No HTTP control endpoint and no autonomous resume."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from .admission import audit, ensure
from .closure import Isolation, finalize
from .execution import grant_valid, revoke


def fence(core):
    """Persist the pause *before* reading external evidence. A crash leaves it closed."""
    epoch = uuid4()
    with core.transaction() as (db, _):
        row = db.execute("""UPDATE studio.queue_runtime SET ready=false,epoch=%s
            WHERE singleton AND epoch IS NOT DISTINCT FROM %s RETURNING epoch""",
                         (epoch, core.epoch)).fetchone()
        ensure(row, "stale")
    return epoch


def settle_pending(db, batch, safety):
    # Unknown claims and unrelated verified outputs are never treated as absent.
    rows = db.execute("""SELECT t.ordinal,t.state,t.registration,t.registered_version,s.version,
            t.original_expiry,t.pending_boot,b.cancel_id,
            EXISTS (SELECT FROM studio.stages q JOIN studio.attempts a ON a.task_id=q.id
              WHERE q.batch_id=t.batch_id AND q.voice=t.voice AND NOT a.released
                    AND (q.ordinal IS NULL OR q.ordinal=t.ordinal))
        FROM studio.targets t JOIN studio.stages s USING(batch_id,ordinal)
        JOIN studio.batches b ON b.id=t.batch_id
        WHERE t.batch_id=%s AND t.pending_boot IS NOT NULL ORDER BY t.ordinal FOR UPDATE OF t,s""",
                      (batch,)).fetchall()
    for n, state, artifact, registered, version, expiry, boot, cancelled, held in rows:
        if held or type(safety) is not Isolation or not safety.safe():
            continue
        candidate = db.execute("SELECT 1 FROM studio.candidates WHERE batch_id=%s AND ordinal=%s",
                               (batch, n)).fetchone()
        published = candidate and db.execute("""SELECT 1 FROM studio.publications
            WHERE id=%s AND generation=%s AND expiry=%s""", (artifact, version, expiry)).fetchone()
        if published and state == "VERIFIED" and registered == version:
            end = "VERIFIED"
        elif candidate:
            end = "CANCELLED" if cancelled else "REVIEW"
        elif artifact or state in ("READY", "VERIFIED", "REVIEW"):
            good = artifact and registered == version and expiry and state == "VERIFIED"
            end = "VERIFIED" if good else "REVIEW"
        elif cancelled or state == "CANCELLED":
            end = "CANCELLED"
        elif state == "WAITING":
            end = "BOOT_CANCELLED"
        else:
            end = state
        db.execute("""UPDATE studio.targets SET state=%s,pending_boot=NULL,
            review_reason=CASE WHEN %s='REVIEW' THEN 'registration_unknown' ELSE review_reason END,
            boot_cancelled=CASE WHEN %s='BOOT_CANCELLED' THEN coalesce(boot_cancelled,clock_timestamp())
                ELSE boot_cancelled END WHERE batch_id=%s AND ordinal=%s AND pending_boot=%s""",
                   (end, end, end, batch, n, boot))
        audit(db, batch, "boot_"+end.lower(), number=n, artifact=artifact, version=version, expiry=expiry)
    return finalize(db, batch, safety)


def recheck(core, batch, safety):
    """Resolve pending rows only. No new boot, panel reset, replay or grant."""
    with core.transaction() as (db, _):
        ensure(db.execute("SELECT epoch FROM studio.queue_runtime WHERE singleton FOR SHARE").fetchone()
               == (core.epoch,), "stale")
        row = db.execute("SELECT state,closed FROM studio.batches WHERE id=%s FOR UPDATE",
                         (batch,)).fetchone()
        ensure(row, "stale")
        if row[1]:
            return row[0]
        ensure(row[0] == "VERIFY", "invalid")
        return settle_pending(db, batch, safety)


def reconcile(core, boot, started, evidence, *, before_ready=None):
    """Boot facts come from an independent OS observer. No user-selectable identifiers."""
    with core.transaction() as (db, mode):
        previous, last, epoch, ready = db.execute("""SELECT boot,started,epoch,ready
            FROM studio.queue_runtime WHERE singleton FOR UPDATE""").fetchone()
        ensure(epoch == core.epoch and type(epoch) is UUID and not ready, "stale")
        if (type(boot) is not UUID or type(started) is not datetime or started.tzinfo is None
                or started > db.execute("SELECT clock_timestamp()").fetchone()[0]):
            return {"ready": False}
        changed = str(boot) != previous
        if ((not changed and started != last) or (changed and last and started <= last)
                or (changed and db.execute("SELECT 1 FROM studio.boot_log WHERE boot=%s",
                                           (str(boot),)).fetchone())):
            return {"ready": False}
        if changed:
            db.execute("INSERT INTO studio.boot_log(boot,started) VALUES (%s,%s)", (str(boot), started))
            db.execute("""UPDATE studio.queue_runtime SET boot=%s,started=%s,
                       panel_revision=panel_revision+1 WHERE singleton""", (str(boot), started))
        rows = db.execute("""SELECT id,number,accepted FROM studio.batches WHERE closed IS NULL
                             ORDER BY number FOR UPDATE""").fetchall()
        for batch, _, accepted in rows:
            if not changed or accepted >= started:
                continue
            # A permanently exhausted render remains a failure. No fabricated retry rights.
            db.execute("""UPDATE studio.targets t SET state='FAILED'
                FROM studio.stages s WHERE t.batch_id=%s AND s.batch_id=t.batch_id
                AND s.voice=t.voice AND (s.ordinal=t.ordinal OR s.ordinal IS NULL)
                AND t.state='WAITING' AND s.state='FAILED'
                AND NOT EXISTS(SELECT FROM studio.attempts WHERE task_id=s.id AND NOT released)""", (batch,))
            db.execute("UPDATE studio.batches SET state='VERIFY' WHERE id=%s", (batch,))
            revoke(db, batch, "boot_fence")
            db.execute("""UPDATE studio.targets SET pending_boot=%s WHERE batch_id=%s
                AND pending_boot IS NULL AND state NOT IN ('BOOT_CANCELLED','CANCELLED','ISOLATED')""",
                       (str(boot), batch))
            settle_pending(db, batch, evidence.get(batch))
        if before_ready is not None:
            ensure(before_ready(db, mode) is True, "closed")
        # A surviving attempt remains bound to its original instance and version.
        held = db.execute("""SELECT a.id,a.version,a.slot,a.state,s.batch_id FROM studio.attempts a
            JOIN studio.stages s ON s.id=a.task_id WHERE NOT a.released ORDER BY slot""").fetchall()
        live = db.execute("SELECT number FROM studio.batches WHERE closed IS NULL ORDER BY number").fetchall()
        receipts = db.execute("SELECT count(*) FROM studio.worker_receipts").fetchone()[0]
        db.execute("UPDATE studio.queue_runtime SET ready=true WHERE singleton")
        return dict(ready=True, changed=changed, mode=mode.mode, revision=mode.revision,
                    queue=[r[0] for r in live], receipts=receipts,
                    held=[dict(attempt=str(a),version=v,slot=k,state=t,batch=str(b))
                          for a,v,k,t,b in held])


def source_hold(db, source):
    """Protection facts only. Absence of protection does not issue deletion permission."""
    return db.execute("""SELECT max(t.boot_cancelled)+interval '12 hours',
          bool_or(b.closed IS NULL OR t.pending_boot IS NOT NULL OR t.state='REVIEW')
          FROM studio.targets t JOIN studio.batches b ON b.id=t.batch_id
          WHERE t.voice=%s OR %s=ANY(t.allowed)""", (source, source)).fetchone()


def effect_allowed(core, db, mode, effect, attempt=None):
    """A necessary condition only. No issuer of payments or file permissions in DEV-04."""
    core.gate(db, mode)
    if effect == "charge" and type(attempt) is UUID:
        row = db.execute("""SELECT b.id FROM studio.batches b JOIN studio.stages s ON b.id=s.batch_id
            JOIN studio.attempts a ON a.task_id=s.id WHERE a.id=%s FOR UPDATE OF b""", (attempt,)).fetchone()
        return bool(row and grant_valid(db, attempt))
    if effect != "delete" or mode.mode != "NORMAL" or type(attempt) is not UUID:
        return False
    return db.execute("""SELECT 1 FROM studio.attempts a JOIN studio.stages s ON s.id=a.task_id
        JOIN studio.batches b ON b.id=s.batch_id WHERE a.id=%s AND a.released AND b.closed IS NOT NULL
        AND NOT EXISTS(SELECT FROM studio.targets t WHERE t.batch_id=b.id AND
           (t.pending_boot IS NOT NULL OR t.state='REVIEW' OR
            t.boot_cancelled+interval '12 hours'>clock_timestamp())) FOR SHARE OF b""",
                      (attempt,)).fetchone() is not None


def transition(db, expected, target, proof=None):
    """Policy gate for a trusted operator transaction. Never grant mode writes to studio_auth."""
    current, rev = db.execute("SELECT mode,revision FROM studio.runtime WHERE singleton FOR UPDATE").fetchone()
    ensure(type(expected) is int and rev == expected, "stale")
    ensure(target in ("NORMAL","DRAINING","STOP","MAINTENANCE"))
    if current == target:
        return rev
    if target == "MAINTENANCE":
        ensure(current in ("STOP","DRAINING") and type(proof) is Isolation and proof.safe(), "busy")
        ensure(not db.execute("""SELECT 1 FROM studio.attempts WHERE NOT released
            UNION ALL SELECT 1 FROM studio.objects WHERE NOT exited
            UNION ALL SELECT 1 FROM studio.batches WHERE closed IS NULL AND
              (state IN ('VERIFY','CANCELLING') OR %s='DRAINING') LIMIT 1""", (current,)).fetchone(), "busy")
    if target == "DRAINING":
        ensure(current == "NORMAL", "closed")
    if target == "NORMAL":
        ensure(type(proof) is Isolation and proof.safe() and not db.execute(
            "SELECT 1 FROM studio.attempts WHERE NOT released LIMIT 1").fetchone(), "busy")
    if target == "STOP":
        active = db.execute("""UPDATE studio.attempts SET state='REVOKED' WHERE state='ACTIVE'
                               RETURNING id,task_id,version""").fetchall()
        for attempt, task, version in active:
            batch, = db.execute("""UPDATE studio.stages SET state='FAILED' WHERE id=%s
                                   RETURNING batch_id""", (task,)).fetchone()
            audit(db, batch, "stop_requested", task=task, attempt=attempt, version=version)
    return db.execute("""UPDATE studio.runtime SET mode=%s,revision=revision+1
                         WHERE singleton AND revision=%s RETURNING revision""", (target, rev)).fetchone()[0]


@dataclass(frozen=True)
class Candidate:
    before_close: bool
    same_owner_task_version: bool
    digest_qc: bool
    rights: bool
    exclusive_frames: bool
    not_cancelled: bool
    unique_unpublished: bool
    original_expiry: datetime
    delivery_origin: bool = True

    def reviewable(self, now):
        """Necessary evidence for future supplemental delivery. No publication route."""
        return all(x is True for k,x in vars(self).items() if k != "original_expiry") and (
            type(self.original_expiry) is datetime and self.original_expiry.tzinfo is not None
            and now < self.original_expiry)
