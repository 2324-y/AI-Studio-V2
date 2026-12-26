"""A positive peak violation can reject, never certify, a closed isolated candidate."""
import json, math
from uuid import uuid4, UUID
from barlink_studio.host_checks import require
from barlink_studio.delivery import pinned
from barlink_studio.candidate_qc import true_peak
from barlink_studio.admission import audit


def rejected(level):
    return type(level) in (float,int) and math.isfinite(level) and level > -1


def measure_failed(core,vol,prior,obs,lane,ff):
    require((vol.purpose=='test' or vol.authority().binding==vol.binding) and prior and prior['volume']==vol.binding and prior['closed']
        and prior['code'] and prior['active']==0 and prior['processes']>0 and prior['pid']!=obs.pid
        and prior['observed']>=prior['opened'], "旧写入树未核实")
    lease=prior['lease']
    if not lease:
        return
    attempt=UUID(lease['attempt'])
    def select(db):
        require(db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton").fetchone()
                ==(core.epoch,False),'旧资格尚未隔离')
        return db.execute("""SELECT c.id,c.entity,c.batch_id,c.ordinal,c.binding FROM studio.candidates c
            JOIN studio.attempts a ON a.id=c.attempt AND a.version=c.generation AND a.task_id=c.task
            JOIN studio.stages s ON s.id=c.task AND s.batch_id=c.batch_id AND s.version=c.generation
            JOIN studio.targets t ON t.plan_id=c.target AND t.batch_id=c.batch_id AND t.ordinal=c.ordinal
            WHERE c.attempt=%s AND c.task=%s AND a.instance=%s AND NOT a.released
              AND c.generation=%s AND c.state='WRITING' AND c.reserved=0 AND c.receipt IS NULL
              AND c.proof IS NULL AND c.generated IS NOT NULL AND c.expiry IS NOT NULL
              AND c.volume_id=%s AND t.registration IS NULL AND t.state='WAITING'
              AND NOT EXISTS(SELECT FROM studio.publications WHERE target=c.target)
            FOR UPDATE OF c,a""",(attempt,UUID(lease['task']),UUID(lease['instance']),lease['version'],vol.volume_id)).fetchone()
    with core.transaction() as (db,_):
        row=select(db)
    if row is None:
        return
    key,entity,batch,number,binding=row
    require(binding['source']==('isolated' if vol.purpose=='test' else 'registered-acceptance/1') and binding['volume']==vol.binding and
            binding['instance']==lease['instance'] and binding['epoch']!=str(core.epoch),'旧候选来源不明')
    with lane.take(28), pinned(vol,key,entity), vol.target(key) as path:
        peak=true_peak(ff,path)
        require(rejected(peak) and lane.valid(),'没有可独立复核的失败结论，保持停单')
        proof=dict(qc='FAIL',reason='true_peak',dbtp=peak,entity=entity['sha'],production=False)
        receipt=uuid4()
        with core.transaction() as (db,_):
            require(select(db)==row,'候选已改变')
            db.execute("""UPDATE studio.candidates SET state='INVALID',proof=%s,receipt=%s
                         WHERE id=%s""",(json.dumps(proof),receipt,key))
            audit(db,batch,'candidate_fail',task=UUID(lease['task']),attempt=attempt,number=number,
                  version=lease['version'],error='true_peak')
        obs.tick('rejected_closed',id=str(key),proof=proof,receipt=str(receipt))


def stale_return(core,prior,log):
    """Negative post-fence exercise, before admitting any new work. Never issue authority."""
    from barlink_studio.accounts import Rejected
    from barlink_studio.execution import Execution,Limits,grant_valid
    require(prior['forced'] and prior['active']==0 and prior['closed'],'故障归属未知')
    lease=prior['lease']
    key=UUID(lease['attempt'])
    with core.transaction()as (db,mode):
        core.gate(db,mode)
        row=db.execute("""SELECT a.lease,a.state,a.released,b.closed FROM studio.attempts a
            JOIN studio.stages s ON s.id=a.task_id JOIN studio.batches b ON b.id=s.batch_id
            WHERE a.id=%s AND a.version=%s AND s.role='render' AND a.instance=%s AND s.id=%s""",
            (key,lease['version'],UUID(lease['instance']),UUID(lease['task']))).fetchone()
        require(row and row[1]=='REVOKED' and row[2] and row[3] and not grant_valid(db,key),'旧执行资格仍有效')
    request=uuid4()
    queue=Execution(core,Limits(1,75,78,80,1,1),lambda *_:False)
    try:
        queue.request(UUID(lease['instance']),'render','finish',dict(request=str(request),task=lease['task'],
            attempt=str(key),version=lease['version'],lease=str(row[0]),result='failed',evidence=str(uuid4())))
    except Rejected as e:
        require(str(e)=='stale','旧回报拒绝原因未知')
    else:
        raise RuntimeError('旧请求生效')
    with core.transaction()as (db,mode):
        core.gate(db,mode)
        require(not grant_valid(db,key) and not db.execute("""SELECT 1 FROM studio.worker_receipts
            WHERE request_id=%s""",(request,)).fetchone(),'旧回报新增副作用')
    log('stale_rejected',attempt=str(key),op=str(request),epoch=str(core.epoch),reason='stale')



def match_writer(record, expected, limit):
    opened,entity=record["opened"],record["entity"]
    require(opened["origin"]==expected and type(entity["size"]) is int and 0<entity["size"]<=limit
            and opened["id"]==entity["id"] and len(entity["sha"])==64,
            "旧写入操作、文件大小或来源不符，保留预留")
    if expected["kind"]=="upload":
        require(entity["size"]==expected["size"] and entity["sha"]==expected["sha"],
                "未完整写入，保持预留")
    return entity


def recover_registered(core,vol,prior,obs,probe,limits):
    """No synthetic worker result, lease extension, expiry refresh, publication or retry."""
    from datetime import datetime,timezone
    from live_io import read
    from barlink_studio.volume import plain
    auth=vol.authority()
    controls=[p.parent for p in obs.dir.glob("service-*/exit.json") if read(p)==prior]
    require(len(controls)==1 and prior["instance"]==auth.database and prior["run"]==str(auth.run)
            and prior["volume"]==vol.binding and prior["closed"] is True and prior["active"]==0
            and prior["code"] and prior["processes"]>0 and prior["pid"]!=obs.pid
            and prior["observed"]>=prior["opened"],"未证实原写入者退出")
    ready=read(controls[0]/"ready.json")
    old=ready["epoch"]
    require(UUID(old)!=core.epoch and ready["pid"]==prior["pid"],"旧写入身份异常")

    def pending(db):
        vol.check_service(db,core,auth.run)
        require(db.execute("SELECT epoch,ready FROM studio.queue_runtime WHERE singleton FOR UPDATE")
                .fetchone()==(core.epoch,False),"旧写入尚未隔离")
        clips=db.execute("""SELECT c.id,c.owner_id,c.target,c.task,c.attempt,c.generation,c.batch_id,
            a.instance,c.reserved,c.binding,c.started,c.ordinal FROM studio.candidates c
            JOIN studio.attempts a ON a.id=c.attempt AND a.task_id=c.task AND a.version=c.generation
            JOIN studio.targets t ON t.plan_id=c.target AND t.batch_id=c.batch_id AND t.ordinal=c.ordinal
            WHERE c.state='WRITING' AND c.entity IS NULL AND c.reserved>0 AND c.volume_id=%s
            AND NOT a.released AND c.generated IS NULL AND c.expiry IS NULL AND c.receipt IS NULL
            AND t.registration IS NULL AND t.state='WAITING'
            AND NOT EXISTS(SELECT FROM studio.publications WHERE target=c.target)
            FOR UPDATE OF c,a,t""",(vol.volume_id,)).fetchall()
        # Retire only a proven never-entered writer after boot fencing. Expiry cannot
        # turn a partial file into a valid writer. Older dossiers have no such marker.
        from barlink_studio.drafts import close_unopened
        for entry in db.execute("""SELECT o.key,u.owner_id,u.id,o.position,o.bytes,o.checksum
                FROM studio.objects o JOIN studio.uploads u ON o.upload_id=u.id
                WHERE u.volume_id=%s AND o.state='WRITING' AND NOT o.exited AND o.file_id IS NULL
                AND o.ticket IS NULL AND u.state='RECEIVING' FOR UPDATE OF u,o""",
                (vol.volume_id,)).fetchall():
            key=entry[0]
            if (auth.journal/(key.hex+".intent")).is_file() and close_unopened(db,vol,*entry,UUID(old)):
                obs.tick("fenced_unopened",key=str(key),epoch=old)
        uploads=db.execute("""SELECT o.key,o.upload_id,u.owner_id,o.position,o.bytes,o.checksum,
            u.confirmed,u.reserved,u.total,u.expected,u.role,u.suffix FROM studio.objects o
            JOIN studio.uploads u ON u.id=o.upload_id JOIN studio.drafts d ON d.id=u.draft_id
            WHERE o.state='WRITING' AND o.file_id IS NULL AND NOT o.exited AND o.ticket IS NULL
              AND u.state='RECEIVING' AND u.volume_id=%s AND u.owner_id=d.owner_id AND d.state='OPEN'
              AND d.activity+interval '12 hours'>clock_timestamp() AND o.lease_until>clock_timestamp()
              AND NOT EXISTS(SELECT FROM studio.snapshots WHERE draft_id=d.id)
              FOR UPDATE OF u,o,d""",(vol.volume_id,)).fetchall()
        return {r[0]:(kind,r) for kind,rows in (("render",clips),("upload",uploads)) for r in rows}

    with core.transaction() as (db,_):
        entries=pending(db)
    for key,(kind,row) in entries.items():
        if kind=="render":
            _,owner,target,task,attempt,generation,batch,instance,limit,binding,started,number=row
            require(binding["source"]=="registered-acceptance/1" and binding["volume"]==vol.binding
                    and binding["epoch"]==old and binding["ceiling"]==limit
                    and prior["lease"]==dict(task=str(task),attempt=str(attempt),version=generation,
                                              instance=str(instance)),"候选写入缺少实际执行见证")
            expected=dict(kind=kind,attempt=str(attempt),task=str(task),generation=generation,epoch=old,
                owner=str(owner),target=str(target),batch=str(batch),instance=str(instance),ceiling=limit)
        else:
            _,upload,owner,pos,limit,checksum,confirmed,reserved,total,digest,role,suffix=row
            expected=dict(kind=kind,upload=str(upload),position=pos,owner=str(owner),epoch=old,size=limit,sha=checksum)
            require(reserved>=limit and (0<=pos==confirmed and pos+limit<=total
                or pos==-1 and limit==confirmed==total and digest==checksum),"上传预留不符")
        # Directory mode can retire a disabled account's existing signed write only.
        # pending() joins the owner to this exact volume. Never grant fresh write access.
        if owner not in auth.owners:
            require(getattr(auth, "directory", False) is True, "写入不属于当前验收范围")
            with core.transaction() as (db,_):
                require(db.execute("""SELECT user_id FROM studio.accounts WHERE user_id=%s
                        AND role='user' AND (NOT enabled OR cancelled_at IS NOT NULL) FOR SHARE""",
                        (owner,)).fetchall()==[(owner,)],"原归属无法复核")
        try:
            entity=match_writer(vol.writer_record(key),expected,limit)
            vol.register_file(key,entity["id"],entity["size"],entity["sha"])
        except Exception as exc:
            from barlink_studio.host_checks import Stopped
            raise Stopped("写入未取得完整关闭证据，保留原实体与预留，禁止重新编码") from exc
        with pinned(vol,key,entity),vol.target(key) as path:
            stamp=datetime.fromtimestamp(plain(path).st_mtime_ns/1e9,timezone.utc)
            timing=probe.inspect(path,role,suffix,limits.seconds) if kind=="upload" and pos==-1 else None
            with core.transaction() as (db,_):
                require(pending(db).get(key)==(kind,row),"写入登记发生变化")
                if kind=="render":
                    require(started<=stamp<=db.execute("SELECT clock_timestamp()").fetchone()[0],
                            "编码结束时钟不符")
                    expiry=db.execute("""UPDATE studio.candidates SET entity=%s,generated=%s,
                        expiry=%s::timestamptz+interval '72 hours',reserved=0 WHERE id=%s
                        AND reserved=%s AND entity IS NULL RETURNING expiry""",
                        (json.dumps(entity),stamp,stamp,key,limit)).fetchone()[0]
                    audit(db,batch,"candidate_closed",task=task,attempt=attempt,number=number,
                          artifact=key,version=generation,expiry=expiry)
                else:
                    require(db.execute("""UPDATE studio.objects SET file_id=%s,state='VALID',exited=true
                        WHERE key=%s AND state='WRITING' AND NOT exited AND lease_until>clock_timestamp()""",
                        (entity["id"],key)).rowcount==1,"上传登记资格到期")
                    if pos==-1:
                        db.execute("""UPDATE studio.uploads SET reserved=reserved-%s,state='PREPARED',
                            samples=%s,rate=%s WHERE id=%s""",(limit,*timing,upload))
                    else:
                        db.execute("""UPDATE studio.uploads SET reserved=reserved-%s,confirmed=confirmed+%s
                            WHERE id=%s""",(limit,limit,upload))
        obs.tick("recovered_closed_writer",key=str(key),kind=kind,entity=entity)
