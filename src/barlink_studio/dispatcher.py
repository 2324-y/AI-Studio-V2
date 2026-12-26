"""Single dispatch lane. Business progress comes only from committed Core state."""
from contextlib import ExitStack, contextmanager
from threading import Event, Lock, Thread
from time import monotonic
from uuid import UUID

from .accepted_inputs import schedule_inputs
from .accounts import Rejected
from .closure import finalize
from .execution import head
from .host_checks import Stopped, require
from .lifecycle import queue_drafts, queue_expired


class Draining(Stopped):
    """The monitor requested stop while a caller was waiting for the lane."""


class Lane:
    """Serialise full probes, CPU previews and individual compute units."""
    def __init__(self, check):
        self.lock = Lock()
        self.check = check
        self.stopping = Event()
        self.deadline = None

    @contextmanager
    def take(self, seconds, *, cleanup=False):
        require(type(seconds) is int and 0 < seconds <= 120, "计算时限无效")
        with self.lock:
            require(self.check(), "监护已失效，已停止派发")
            if cleanup is not True and self.stopping.is_set():
                raise Draining("已停止派发")
            self.deadline = monotonic() + seconds
            try:
                yield
                require(self.valid(), "计算超时或监护已失效")
            finally:
                self.deadline = None

    def valid(self):
        end = self.deadline
        return (end is None or monotonic() < end) and self.check()


def ready_head(service):
    with service.core.transaction() as (db, mode):
        service.gate(db, mode, normal=True)
        row = head(db)
        if row is None:
            return None
        key, state = row
        require(type(key) is UUID and state in ("QUEUED", "RUNNING", "CANCELLING"),
                "队首批次需要人工复核")
        return key, state


def housekeeping(service, collect):
    """The database owns deadlines and release conditions, including after a restart."""
    with service.core.transaction() as (db, mode):
        service.gate(db, mode, normal=True)
        closed = db.execute("""SELECT b.id FROM studio.batches b
            WHERE b.closed IS NOT NULL AND EXISTS(
              SELECT FROM studio.input_refs r JOIN studio.objects o ON o.upload_id=r.version
              WHERE r.draft_id=b.draft_id AND o.state='VALID'
                AND NOT EXISTS(SELECT FROM studio.disposals d WHERE d.id=o.key))
            ORDER BY b.number LIMIT 4""").fetchall()
        expired = db.execute("""SELECT p.id FROM studio.publications p
            WHERE p.run=%s AND p.delivered IS NULL AND p.expiry<=clock_timestamp()
              AND NOT EXISTS(SELECT FROM studio.disposals d WHERE d.id=p.id)
            ORDER BY p.expiry LIMIT 8""", (service.run,)).fetchall()
        invalid=db.execute("""SELECT c.id,c.generation,c.batch_id,c.entity FROM studio.candidates c
            JOIN studio.batches b ON b.id=c.batch_id WHERE c.state='INVALID' AND b.closed IS NOT NULL
            AND (c.proof->>'qc'='FAIL' OR (c.proof->>'qc'='NOT_RUN' AND c.proof->>'K2'='NOT_RUN'
        AND c.proof->>'reason'='writer_exit_before_qc' AND c.proof->'production'='false'::jsonb
        AND c.proof->>'attempt'=c.attempt::text AND c.proof->>'generation'=c.generation::text
        AND c.proof->>'previous'=c.binding->>'epoch' AND c.proof->>'receipt'=c.receipt::text
        AND c.proof->>'exit' ~ '^[0-9a-f]{64}$' AND c.proof->>'writer' ~ '^[0-9a-f]{64}$'
        AND c.proof->>'frontier' ~ '^[0-9a-f]{64}$'
        AND EXISTS(SELECT FROM studio.queue_events e WHERE e.event='candidate_aborted'
          AND e.error_code='writer_exit_before_qc' AND e.artifact_id=c.id AND e.attempt_id=c.attempt
          AND e.ordinal=c.ordinal AND e.batch_id=c.batch_id AND e.task_id=c.task
          AND e.original_expiry=c.expiry AND e.execute_version=c.generation)
        AND NOT EXISTS(SELECT FROM studio.publications p0 WHERE p0.target=c.target OR p0.id=c.id)) IS TRUE) AND c.proof->>'entity'=c.entity->>'sha'
            AND NOT EXISTS(SELECT 1 FROM studio.disposals WHERE id=c.id)
            ORDER BY b.number LIMIT 4""").fetchall()
    for key,generation,batch,entity in invalid:
        from .lifecycle import schedule
        schedule(service,key,'invalid',generation,batch,entity,blockers=set())
    for key, in expired:
        try:
            queue_expired(service, key)
        except Rejected as error:
            if str(error) not in ("busy", "stale"):
                raise
    queue_drafts(service)
    for key, in closed:
        schedule_inputs(service, key, limit=52)
    with service.core.transaction() as (db, mode):
        service.gate(db, mode, normal=True)
        rows = db.execute("""SELECT id,entity FROM studio.disposals
            WHERE run=%s AND state IN ('QUEUED','RETRY') AND blockers='{}'
              AND (hold_until IS NULL OR hold_until<=clock_timestamp())""", (service.run,)).fetchall()
    if not rows:
        return False
    limit = min(52, len(rows))
    allowed = dict(rows)
    removed, total = collect(allowed.copy(), limit)
    require(type(removed) is frozenset and len(removed) <= limit and removed <= allowed.keys()
            and type(total) is int and total == sum(allowed[k]["size"] for k in removed),
            "清理结果与本次授权或逐项核销不一致")
    return bool(removed)


def serve(service, lane, execute, collect, safety, stop, log, *, finish_active=False):
    """No fixture callbacks for dispatch. Idle polls include mode and epoch checks."""
    done = Event()
    draining = Event()

    def monitor():
        while not done.wait(.25):
            # Close admission immediately. A clean drain can finish the current batch
            # under the same hard deadline. Revocation is always immediate.
            if not lane.valid():
                lane.stopping.set()
                return
            if finish_active and stop():
                draining.set()
                return
            if not finish_active and stop():
                lane.stopping.set()
                return

    thread = Thread(target=monitor, name="studio-control")
    thread.start()
    try:
        while not lane.stopping.is_set() and not draining.is_set():
            with ExitStack() as poll:
                try:
                    poll.enter_context(lane.take(65))
                except Draining:
                    require(lane.stopping.is_set() and lane.valid(), "监护已失效")
                    log("drained_before_poll")
                    break
                cleaned = housekeeping(service, collect)
            if lane.stopping.is_set():
                break
            current = ready_head(service)
            if current is None:
                if not cleaned:
                    lane.stopping.wait(.8)
                continue
            batch, state = current
            if draining.is_set() or lane.stopping.is_set() or not lane.valid():
                break
            log("dispatch", batch=str(batch), state=state)
            if state == "CANCELLING":
                proof = safety()
                with service.core.transaction() as (db, mode):
                    service.gate(db, mode, normal=True)
                    require(finalize(db, batch, proof) == "CANCELLED", "取消任务仍有占用")
            else:
                execute(batch)
    finally:
        lane.stopping.set()
        done.set()
        thread.join()
