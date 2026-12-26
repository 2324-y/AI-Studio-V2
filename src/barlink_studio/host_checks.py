"""Fail-closed inventory at a fenced, idle Core boundary. No deletion or expiry writes."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from uuid import UUID, NAMESPACE_OID, uuid5

from .capacity import pool
from .delivery import pinned


class Stopped(Exception):
    """Fixed operator diagnostics only."""


def require(ok, reason):
    if not ok:
        raise Stopped(reason)


@dataclass(frozen=True)
class Boot:
    """Native observer facts, already checked by the independent BOOT-R2/1 monitor."""

    machine: str
    record: int
    kernel: datetime
    wmi: datetime
    digest: str

    def check(self, anchor):
        require(type(anchor) is Boot and self == anchor and type(self.machine) is str
                and re.fullmatch("[0-9a-f]{64}", self.machine) and type(self.digest) is str
                and re.fullmatch("[0-9a-f]{64}", self.digest)
                and type(self.record) is int and self.record > 0
                and all(type(d) is datetime and d.utcoffset() == timedelta(0)
                        for d in (self.kernel, self.wmi)), "启动身份不一致")
        # Keep the two clocks distinct. Never round WMI to the kernel timestamp.
        return uuid5(NAMESPACE_OID, "|".join(("BOOT-R2/1", self.machine, str(self.record),
                                             self.kernel.isoformat(), self.digest)))


def film(row):
    key, state, entity, stamp, expiry, generation, owner, target, publication, published, end, version, uid, goal, registered, original, number = row
    require(type(key) is UUID and state == "VALID" and type(entity) is dict
            and type(stamp) is datetime and expiry == stamp + timedelta(hours=72)
            and (entity, stamp, expiry, generation, owner, target) ==
            (publication, published, end, version, uid, goal)
            and (key, expiry, generation) == (registered, original, number),
            "成片登记、身份或原期限不一致")
    return key, entity


def inventory(db, volume, limits):
    reserved = pool(db, volume, limits)
    require(not db.execute("""SELECT 1 FROM studio.transfers
        WHERE state IN ('INTENT','ACTIVE','SENT','UNCERTAIN')
        UNION ALL SELECT 1 FROM studio.disposals WHERE state='DELETING'
        UNION ALL SELECT 1 FROM studio.music_beds WHERE state<>'INVALID' OR reserved<>0
        UNION ALL SELECT 1 FROM studio.objects o WHERE NOT o.exited OR o.state='WRITING'
          OR (o.state='DELETING' AND NOT EXISTS (
            SELECT FROM studio.disposals x JOIN studio.delivery_root r ON r.run=x.run
            JOIN studio.uploads u ON u.id=o.upload_id JOIN studio.drafts d ON d.id=u.draft_id
            WHERE x.id=o.key AND x.kind='draft' AND x.state IN ('QUEUED','RETRY')
              AND x.generation=1 AND x.origin=d.id AND d.state='DELETING' AND o.ticket IS NOT NULL
              AND o.lease_until<=clock_timestamp() AND d.activity+interval '12 hours'<=clock_timestamp()
              AND u.volume_id=r.volume AND r.database_name=current_database() AND r.binding=%s
              AND x.entity=jsonb_build_object('id',o.file_id,'size',o.bytes,'sha',o.checksum)
              AND x.accounted=0 AND NOT EXISTS(SELECT FROM studio.snapshots WHERE draft_id=d.id)))
        UNION ALL SELECT 1 FROM studio.uploads WHERE volume_id<>%s
        UNION ALL SELECT 1 FROM studio.candidates WHERE volume_id<>%s OR reserved<>0
        LIMIT 1""", (volume.binding,volume.volume_id, volume.volume_id)).fetchone(),
        "写入、结算、配乐、卷或清理状态待核实")
    require(not db.execute("""SELECT 1 FROM studio.publications p
        LEFT JOIN studio.transfers t ON p.delivered=t.id AND p.id=t.film AND t.state='SETTLED'
        WHERE p.delivered IS NOT NULL AND t.id IS NULL
        UNION ALL SELECT 1 FROM studio.transfers t JOIN studio.publications p ON t.film=p.id
        WHERE t.state='SETTLED' AND p.delivered IS DISTINCT FROM t.id
        UNION ALL SELECT 1 FROM studio.targets t LEFT JOIN studio.publications p ON p.id=t.registration
        WHERE (t.state='VERIFIED' AND p.id IS NULL) OR t.state='REVIEW' LIMIT 1""").fetchone(),
        "结算结果或成片登记待核实")
    # A closed invalid upload can still own its bytes. Include it in the physical
    # inventory without granting access or issuing any disposal.
    objects = db.execute("""SELECT o.key,o.file_id,o.bytes,o.checksum FROM studio.objects o
        JOIN studio.uploads u ON u.id=o.upload_id
        WHERE o.state IN ('VALID','DELETING') OR (o.state='INVALID' AND o.exited AND o.position=-1
              AND u.state='INVALID' AND o.file_id IS NOT NULL AND u.expected=o.checksum
              AND u.total=o.bytes AND u.reserved=0) ORDER BY o.key""").fetchall()
    files = {key: dict(id=identity, size=size, sha=sha) for key, identity, size, sha in objects}
    candidates = db.execute("""SELECT c.id,c.state,c.entity,c.generated,c.expiry,c.generation,
        c.owner_id,c.target,p.entity,p.generated,p.expiry,p.generation,p.owner_id,p.target,
        t.registration,t.original_expiry,t.registered_version
        FROM studio.candidates c LEFT JOIN studio.publications p ON p.id=c.id
        JOIN studio.targets t ON t.plan_id=c.target ORDER BY c.id""").fetchall()
    for row in candidates:
        if row[1]=='INVALID':
            key,entity=row[0],row[2]
            require((volume.purpose=='test' or volume.authority().binding==volume.binding) and all(x is None for x in row[8:]) and row[3]
                    and row[4]==row[3]+timedelta(hours=72) and type(entity) is dict
                    and db.execute("""SELECT 1 FROM studio.candidates c WHERE id=%s
                        AND (proof->>'qc'='FAIL' OR (c.proof->>'qc'='NOT_RUN' AND c.proof->>'K2'='NOT_RUN'
        AND c.proof->>'reason'='writer_exit_before_qc' AND c.proof->'production'='false'::jsonb
        AND c.proof->>'attempt'=c.attempt::text AND c.proof->>'generation'=c.generation::text
        AND c.proof->>'previous'=c.binding->>'epoch' AND c.proof->>'receipt'=c.receipt::text
        AND c.proof->>'exit' ~ '^[0-9a-f]{64}$' AND c.proof->>'writer' ~ '^[0-9a-f]{64}$'
        AND c.proof->>'frontier' ~ '^[0-9a-f]{64}$'
        AND EXISTS(SELECT FROM studio.queue_events e WHERE e.event='candidate_aborted'
          AND e.error_code='writer_exit_before_qc' AND e.artifact_id=c.id AND e.attempt_id=c.attempt
          AND e.ordinal=c.ordinal AND e.batch_id=c.batch_id AND e.task_id=c.task
          AND e.original_expiry=c.expiry AND e.execute_version=c.generation)
        AND NOT EXISTS(SELECT FROM studio.publications p0 WHERE p0.target=c.target OR p0.id=c.id)) IS TRUE) AND proof->>'entity'=%s AND receipt IS NOT NULL
                        AND NOT EXISTS (SELECT 1 FROM studio.publications WHERE target=c.target)""",
                        (key,entity["sha"])).fetchone(), "未能核实不合格候选")
        else:
            key, entity = film(row)
        require(key not in files, "文件键冲突")
        files[key] = entity
    retired = db.execute("""SELECT id,entity,accounted FROM studio.disposals
                            WHERE state='DELETED' ORDER BY id""").fetchall()
    for key, entity, accounted in retired:
        require(entity.get("size") == accounted and accounted > 0
                and files.get(key, entity) == entity, "清理容量未核销")
        files.pop(key, None)
    return reserved, files, candidates, retired


def verify_files(volume, files):
    """Outside the DB lock. A missing file or an unregistered file blocks opening."""
    volume.verify()
    required = {key.hex for key in files} | {volume.purpose + ".id"}
    require({p.name for p in volume.root.iterdir()} == required, "卷内存在未知文件或登记文件缺失")
    for key, entity in files.items():
        with pinned(volume, key, entity):
            pass
    volume.verify()
