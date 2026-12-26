"""Operator-triggered Core lifecycle. No service installation, self-restart or mode escalation."""

from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from .admission import Core, audit
from .closure import Isolation, finalize
from .execution import ExitProof, revoke
from .host_checks import Boot, inventory, require, verify_files
from .recovery import fence, reconcile, settle_pending
from .storage_db import HOST_LOCK, host_lock


@dataclass(frozen=True)
class ManagedCore(Core):
    backend: int

    @contextmanager
    def transaction(self):
        with super().transaction() as (db, mode):
            self.check_lock(db)
            yield db, mode
            self.check_lock(db)

    def check_lock(self, db):
        require(db.execute("""SELECT 1 FROM pg_locks WHERE locktype='advisory'
            AND granted AND mode='ExclusiveLock' AND objsubid=2 AND classid=%s::oid
            AND objid=%s::oid AND pid=%s AND database=(SELECT oid FROM pg_database
                WHERE datname=current_database())""", (*HOST_LOCK, self.backend)).fetchone(), "宿主互斥已失效")


def settle(db, safety, proofs, recovering, *, keep_queue=False, day_end=False, boot=None):
    """Called only under the epoch lock before readiness. Unknowns roll back this transaction."""
    require(type(safety) is Isolation and safety.safe(), "执行树或写入端未确认释放")
    live = db.execute("""SELECT id,state FROM studio.batches WHERE closed IS NULL
                         ORDER BY number FOR UPDATE""").fetchall()
    held = db.execute("""SELECT a.id,a.version,s.batch_id,s.id FROM studio.attempts a
        JOIN studio.stages s ON s.id=a.task_id WHERE NOT a.released FOR UPDATE OF a,s""").fetchall()
    require(type(day_end) is bool, "未核实停止类型")
    queued_only = not day_end and keep_queue is True and not held and all(state == "QUEUED" for _, state in live)
    boot_only = type(boot) is UUID and not held and keep_queue is True and all(state == "VERIFY" for _, state in live)
    require(not (live or held) or recovering or queued_only or boot_only or (day_end and not held), "存在未结批次，请执行恢复")
    require({k for k, *_ in held} == set(proofs) and all(
        type(proofs[k]) is ExitProof and proofs[k].attempt == k and type(proofs[k].version) is int
        and proofs[k].version == version and proofs[k].proven()
        for k, version, _, _ in held), "旧执行退出证据缺失或版本不符")
    require(all(batch in dict(live) for _, _, batch, _ in held), "已结批次仍占用资源")
    for batch, state in live:
        if not day_end and state == "QUEUED" and (recovering or queued_only):
            require(not db.execute("""SELECT 1 FROM studio.stages s WHERE s.batch_id=%s AND
                (s.state<>'PENDING' OR s.version<>0 OR EXISTS (
                  SELECT 1 FROM studio.attempts a WHERE a.task_id=s.id))""",(batch,)).fetchone()
                and not db.execute("""SELECT 1 FROM studio.targets WHERE batch_id=%s
                  AND (state<>'WAITING' OR registration IS NOT NULL OR pending_boot IS NOT NULL)""",
                  (batch,)).fetchone(), "等待批次存在旧领取或注册")
            continue
        pending = state == "VERIFY"
        if pending:
            require(type(boot) is UUID and (recovering or boot_only) and db.execute("""SELECT 1 FROM studio.targets t
                JOIN studio.queue_runtime q ON q.singleton AND q.boot=t.pending_boot
                WHERE t.batch_id=%s AND q.boot=%s AND NOT q.ready""", (batch, str(boot))).fetchone(),
                    "未核实本次启动取消")
        else:
            require(not db.execute("""SELECT 1 FROM studio.targets WHERE batch_id=%s
                AND (pending_boot IS NOT NULL OR state='REVIEW')""",
                (batch,)).fetchone(), "原批次仍需复核")
        revoke(db, batch, "manual_recovery")
        for attempt, version, owner, task in held:
            if owner == batch:
                require(db.execute("""UPDATE studio.attempts SET released=true WHERE id=%s
                    AND version=%s AND NOT released AND state<>'ACTIVE' RETURNING id""",
                    (attempt, version)).fetchone() == (attempt,), "资源释放冲突")
                audit(db, batch, "released", task=task, attempt=attempt, version=version)
        # Boot cancellation starts its own clock only after old resources were released.
        result = (settle_pending(db, batch, safety) if pending else
                  finalize(db, batch, safety, day_end=day_end))
        require(result in ("FAILED", "CANCELLED", "COMPLETE", "PARTIAL"),
                "原批次尚不能安全结单")


class Manual:
    """Trusted Core entry. Caller owns the local monitor and supplies fresh observations."""

    def __init__(self, config, connect, volume, limits, anchor, observe, *, keep_queue=False, after_close=None):
        self.after_close = after_close
        self.keep_queue = keep_queue
        self.day_end = False
        self.config, self.connect = config, connect
        self.volume, self.limits = volume, limits
        self.anchor, self.observe = anchor, observe
        self.core = None

    def identity(self):
        current = self.observe()
        require(type(current) is Boot, "缺少启动监护")
        return current.check(self.anchor)

    def snapshot(self):
        with self.core.transaction() as (db, mode):
            require(db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton")
                    .fetchone() == (self.core.epoch, False), "执行代际不符")
            result = inventory(db, self.volume, self.limits)
        verify_files(self.volume, result[1])
        return mode, result

    def pause(self):
        self.core = ManagedCore(self.config, self.connect, fence(self.core), self.core.backend)

    def start(self, action, observe_exit, allow_normal, before_inventory=None):
        # The registered branch remains a restricted acceptance instance.
        if self.volume.purpose=="media":
            with self.core.transaction() as (db,_):
                self.volume.check_service(db,self.core,self.volume.authority().run)
        require(self.volume.purpose in ("test","media") and action in ("start", "recover")
                and type(allow_normal) is bool, "卷或操作未经授权")
        boot = self.identity()
        if action=="recover" and before_inventory is not None:
            before_inventory(self.core)
        safety, proofs = observe_exit()
        require(type(safety) is Isolation and safety.safe() and type(proofs) is dict,
                "旧处理器或写入端未确认退出")
        mode, before = self.snapshot()
        require(mode.mode == "STOP" or (allow_normal and mode.mode == "NORMAL"),
                "运行开关未授权")

        def check(db, current):
            require(self.identity() == boot and mode == current, "启动代际或模式改变")
            require(inventory(db, self.volume, self.limits) == before, "文件或容量账本改变")
            settle(db, safety, proofs, action == "recover", keep_queue=self.keep_queue,
                   day_end=self.day_end, boot=boot)
            return True

        result = reconcile(self.core, boot, self.anchor.kernel, {}, before_ready=check)
        require(result.get("ready") is True, "启动代际校验失败")
        return result

    def stopped(self, observe_exit):
        epoch = self.core.epoch
        self.pause()
        safety, proofs = observe_exit()
        require(type(safety) is Isolation and safety.safe(), "传输或服务退出未确认")
        if self.after_close is not None:
            self.after_close(self.core, epoch)
        _, info = self.snapshot()
        self.identity()
        with self.core.transaction() as (db, _):
            require(inventory(db, self.volume, self.limits) == info, "停机对账发生变化")
            settle(db, safety, proofs, False, keep_queue=self.keep_queue, day_end=self.day_end)
            require(inventory(db, self.volume, self.limits) == info, "结单期间容量账本改变")

    @contextmanager
    def open(self, action, observe_exit, *, allow_normal=False, before_inventory=None, previous_stop=False):
        require(self.core is None, "宿主已启动")
        require(type(previous_stop) is bool and (not previous_stop or action == "recover"),
                "上次停机意图不符")
        self.day_end = previous_stop
        with host_lock(self.config, self.connect) as backend:
            try:
                initial = ManagedCore(self.config, self.connect, None, backend)
                with initial.transaction() as (db, _):
                    epoch, = db.execute("SELECT epoch FROM studio.queue_runtime WHERE singleton").fetchone()
                require(epoch is None or type(epoch) is UUID, "执行代际无效")
                self.core = ManagedCore(self.config, self.connect, epoch, backend)
                self.pause()
                result = self.start(action, observe_exit, allow_normal, before_inventory)
                self.day_end = False
                try:
                    yield self.core, result
                except BaseException:
                    self.pause()
                    raise
                else:
                    self.stopped(observe_exit)
            finally:
                self.core = None
