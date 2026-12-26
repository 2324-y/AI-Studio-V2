"""Short-lived disposal authority. No credentials or DB access in the cleanup child."""
import threading,sys,os,re,json,secrets
from live_io import TOOLS, J, add, note, sha, hashfile
from barlink_studio.janitor import Issuer, reconcile_unlink
from barlink_studio.process_tree import run
from barlink_studio.volume import file_id,plain,read_pin
from barlink_studio.capacity import pool
from http.server import HTTPServer,BaseHTTPRequestHandler
from uuid import UUID,uuid4

def cleanup_report(ack,pid,count,done,waits,pending):
    assert not pending and type(done) is int and type(count) is int and 0<=done<=count<=60
    assert ack["credentialsAbsent"] is True and ack["pid"]==pid
    assert ack["result"]==[{"state":"DELETED"}]*done
    assert ack["waiting"] is (done<count) and waits==([True] if done<count else [])
    return "waiting" if done<count else "complete"


def collect(svc,limits,known,count,mark,E):
    vol=svc.volume
    registered=vol.purpose=="media"
    root=vol.authority().cache if registered else vol.root.parent.parent
    worker=uuid4()
    bearer=secrets.token_hex(32)
    assert 0<count<=min(len(known),60)
    known={k:dict(v) for k,v in known.items()}
    issuer=Issuer(svc,worker,bearer,15,allowed=known)
    waits=[]
    calls=[]
    slot=worker.hex
    ledger=E/(slot+'.disposal')
    requested=set(known)
    pending={}
    issued={}
    def balance(db):
        reserved=pool(db,vol,limits)
        count,total=db.execute("""SELECT count(*),coalesce(sum(accounted),0) FROM studio.disposals
            WHERE run=%s AND state='DELETED'""",(svc.run,)).fetchone()
        return dict(reserved=reserved,removed=count,accounted=int(total),queued=len(requested))
    def state(key,when):
        with svc.core.transaction()as(db,mode):
            svc.gate(db,mode,normal=True)
            v,entity,kind,accounted,version,lease,who,epoch,origin=db.execute("""SELECT state,entity,kind,accounted,generation,lease,worker,epoch,origin
                FROM studio.disposals WHERE id=%s AND run=%s""",(key,svc.run)).fetchone()
            tally=balance(db)
        assert key in requested and known[key]==entity and who==worker and epoch==svc.core.epoch
        with vol.target(key)as path:
            if when=='before':
                assert v=='DELETING' and not accounted
                with read_pin(path,False):
                    measured=dict(id=file_id(plain(path)),size=plain(path).st_size,sha=hashfile(path))
                    assert measured==entity
                issued[key]=(lease,version)
                pending[key]=tally
            else:
                assert v=='DELETED' and accounted==entity['size']
                assert tally['accounted']==pending[key]['accounted']+entity['size'] and tally['removed']==pending[key]['removed']+1
                try:path.lstat()
                except FileNotFoundError:vol.verify()
                else:raise AssertionError
                measured=None
                del pending[key]
                requested.remove(key)
        add(ledger,dict(key=str(key),when=when,kind=kind,state=v,entity=entity,physical=measured,absent=not measured,
            bytes=accounted,capacity=tally,worker=str(who),epoch=str(epoch),version=version,origin=str(origin),lease_sha256=sha(str(lease).encode())))
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_POST(self):
            self.connection.settimeout(3)
            assert self.path=='/janitor' and self.client_address[0]=='127.0.0.1'
            size=int(self.headers['Content-Length'])
            assert 0<size<=4096
            body=self.rfile.read(size)
            code,reply=issuer.handle(self.client_address[0],self.headers['Authorization'],body)
            msg=json.loads(body)
            calls.append((msg["op"],msg["data"].get("key"),code))
            if code!=200:mark('denied',op=msg['op'],code=code)
            elif msg['op']=='claim':
                if reply=={'waiting':True} and reply['waiting'] is True:
                    waits.append(True)
                else:
                    state(UUID(reply['key']),'before')
            elif msg['op']=='removed':state(UUID(msg['data']['key']),'after')
            raw=J(reply).encode()
            self.send_response(code)
            self.send_header('Content-Length',str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    first=len(requested)
    with svc.core.transaction()as(db,mode):
        svc.gate(db,mode,normal=True)
        before=balance(db)

    with HTTPServer(('127.0.0.1',0),Handler)as server:
        t=threading.Thread(target=server.serve_forever,args=(.05,))
        t.start()
        try:
            if registered:
                auth=vol.authority()
                data=dict(purpose="media",root=str(auth.cache),media=str(vol.root),fs=vol.identity,
                    volume=str(vol.volume_id),id=vol.root_id,marker=vol.marker,mid=auth.marker_id,
                    binding=vol.binding,scratch=auth.cache_id,worker=str(worker),secret=bearer,
                    port=server.server_port,count=count)
            else:
                a=vol.anchor
                data=dict(root=str(root),fs=vol.identity,slot=a['slot'],home=vol.root.parent.stat().st_ino,directory=vol.root.name,volume=str(vol.volume_id),id=vol.root_id,
                    marker=vol.marker,mid=a['mid'],scratch=file_id(plain(root,True)),worker=str(worker),secret=bearer,port=server.server_port,count=count)
            env={k:v for k,v in os.environ.items() if k.upper()in ('SYSTEMROOT','WINDIR','TEMP','TMP','SYSTEMDRIVE','PROCESSOR_ARCHITECTURE')}
            result,out,err=run([sys._base_executable,'-I','-B','-S','-X','utf8',str(TOOLS/'cleanup_cpu.py')],J(data).encode(),env,cwd=TOOLS,seconds=45,memory_mib=180)
            mark('janitor_exit',**vars(result),stderr=len(err),stack=re.findall(r'([a-z0-9_]+\.py)", line (\d+)',err.decode('utf8','replace'))[-7:])
            server.shutdown()
            t.join(3)
            assert not t.is_alive()
            if (not result.clean() and not result.forced and result.active==0 and result.processes>0
                    and len(pending)<=1 and issued and calls and calls[-1][0] in ("removed","unlinked","failed")
                    and calls[-1][1]==str(next(reversed(issued))) and calls[-1][2] in (200,503)):
                # A failed unlink is retryable only after the entire child tree has exited.
                key=next(reversed(issued))
                assert not pending or key in pending
                with svc.core.transaction() as (db,mode):
                    svc.gate(db,mode,normal=True)
                    row=db.execute("""SELECT lease,generation FROM studio.disposals WHERE id=%s
                        AND run=%s AND worker=%s AND epoch=%s AND state='DELETING'
                        AND fault='unconfirmed'""",(key,svc.run,worker,svc.core.epoch)).fetchone()
                if row:
                    with vol.target(key) as path, read_pin(path,False):
                        assert dict(id=file_id(plain(path)),size=plain(path).st_size,sha=hashfile(path))==known[key]
                        retry=issuer.respond(key,row[0],"failed",exited=True,version=row[1])
                    assert retry=={"state":"RETRY"}
                    mark("janitor_retry",key=str(key),lease_sha256=sha(str(row[0]).encode()))
                    del pending[key]
                    status='retry'
                else:
                    lease,version=issued[key]
                    try:
                        with svc.core.transaction() as (db,mode):
                            svc.gate(db,mode,normal=True)
                            status=reconcile_unlink(db,svc,key,lease,worker,version,svc.core.epoch,known[key])
                        if key in pending:
                            state(key,"after")
                        mark("janitor_reconciled",key=str(key),outcome=status)
                    except Exception as exc:
                        raise RuntimeError("缺少原租约下的实删证明或唯一核销，暂停清理") from exc
            else:
                assert result.clean() and not pending
                ack=json.loads(out)
                status=cleanup_report(ack,result.pid,count,first-len(requested),waits,pending)
                note(E/(slot+'.cleanup'),ack)
        finally:server.shutdown();t.join(3);assert not t.is_alive()
    with svc.core.transaction()as(db,mode):
        svc.gate(db,mode)
        after=balance(db)
    removed=frozenset(known.keys()-requested)
    total=sum(known[k]['size'] for k in removed)
    assert not pending and len(removed)<=count
    assert after['removed']==before['removed']+len(removed) and after['accounted']==before['accounted']+total
    mark('accounted',before=before,after=after,status=status,completed=len(removed),bytes=total)
    return removed,total

def retire_cache(volume, root, root_id, folder, current, *, preencode=False, only=None):
    """Use the same exclusive NTFS handle check for a fully released render cache."""
    import hashlib
    from barlink_studio.volume import Volume
    from barlink_studio.host_checks import require
    from live_io import read

    class Cache(Volume):
        def verify(self):
            volume.verify()
            expected=volume.authority().cache if volume.purpose=="media" else volume.root.parents[1]/"scratch"
            require(current() and root == expected
                    and file_id(plain(root, True)) == root_id, "帧缓存身份变化")

    cache = Cache(volume.volume_id, root, volume.identity, volume.device, root_id, volume.marker, volume.purpose)
    items = list(map(json.loads, (folder/"owned.jsonl").read_bytes().splitlines()))
    clips = {r["file"]:r for r in map(read, folder.glob("clip-*.json"))}
    released = folder/'released.jsonl'
    retired = {r['key'] for r in map(json.loads,released.read_bytes().splitlines())} if released.exists() else set()
    require(len({i["file"] for i in items})==len(items) and retired <= {i["file"] for i in items}, "重复或未知缓存键")
    items=[i for i in items if i['file'] not in retired]
    clips={k:v for k,v in clips.items() if k not in retired}
    names = [i["file"] for i in items]
    if preencode:
        require(set(names)==set(clips) and all(i["role"]=="cache" and i["id"]==clips[i["file"]]["id"]
                for i in items), "未能确认旧缓存全部封口")
    require(len(set(names))==len(items) and {i["file"]for i in items if i["role"]=="cache"}==set(clips)
            and (only is None or only in clips or any(i['file']==only and i['role']=='intermediate' for i in items))
            and {x.name for x in root.iterdir()} ==
            {i["file"] for i in items}, "未知的缓存对象")
    with read_pin(root, True):
        for row in items:
            if only is not None and row['file']!=only:continue
            cache.verify()
            name, ident = row["file"], row["id"]
            require(re.fullmatch("[0-9a-f]{32}", name), "缓存键错误")
            key = UUID(name)
            with cache.read(key,ident) as f:
                if row["role"] == "cache":
                    record = clips[name]
                    require(record["id"] == ident, "缓存身份错误")
                    h = hashlib.sha256()
                    for i,(n,pts,digest) in enumerate(record["frames"]):
                        raw = f.read(3110400)
                        require(i == n and len(raw)==3110400 and sha(raw)==digest and current(),
                                "缓存帧核验异常")
                        h.update(raw)
                    require(not f.read(1), "缓存长度异常")
                    entity = dict(id=ident,size=f.tell(),sha=h.hexdigest())
                else:
                    require(row["role"] == "intermediate", "未知的缓存类型")
                    entity = read(folder/(name+".binding"))
                    require(entity["id"] == ident, "中间流身份异常")
            add(folder/"validated.jsonl",dict(key=name, entity=entity))
            cache.discard(key, ident, expected_content=entity, authorize=cache.verify)
            add(folder/"released.jsonl",dict(key=name, entity=entity))
        require(({p.name for p in root.iterdir()} == (set(names)-{only} if only else set())), "缓存尚未释放")

def recover_cache(core, volume, scratch, identity, obs, prior, lane):
    """After fencing, reclaim a completely catalogued pre-encoder cache only."""
    from barlink_studio.host_checks import require
    from live_io import read, idle
    require(prior["closed"] and not prior["active"] and prior["code"] and idle(obs.tick) and obs.live(),
            "旧缓存仍可能有写入者")
    controls = [p.parent for p in obs.dir.glob("service-*/exit.json") if read(p)==prior]
    require(len(controls)==1, "无法确认上次退出证明")
    events = list(map(json.loads, (controls[0]/"service.jsonl").read_bytes().splitlines()))
    require(all(e["host_pid"]==prior["pid"] for e in events), "旧进程记录错误")
    dispatch = [e for e in events if e["event"]=="freeze"]
    require(dispatch, "旧缓存缺少冻结记录")
    batch = UUID(dispatch[-1]["batch"])
    folder = (obs.dir/"work" if volume.purpose=="media" else obs.dir)/batch.hex
    frozen = read(folder/"frozen.json")
    origin = read(controls[0]/"ready.json")
    require(origin["pid"]==prior["pid"] and origin["epoch"]==frozen["epoch"]
            and frozen["batch"]==str(batch) and folder.resolve()==folder
            and frozen["sha"]==dispatch[-1]["digest"]==hashfile(folder/"frozen.bin"),
            "缓存与冻结版本无法绑定")
    lease=prior['lease']
    if lease:
        return recover_selected(core,volume,scratch,identity,obs,prior,lane,folder,frozen,controls[0])
    with core.transaction() as (db, _):
        require(db.execute("""SELECT s.checksum FROM studio.batches b
            JOIN studio.snapshots s ON b.owner_id=s.owner_id AND b.draft_id=s.draft_id
            WHERE b.id=%s AND b.closed IS NULL AND b.owner_id=%s AND b.draft_id=%s
            AND NOT EXISTS(SELECT 1 FROM studio.attempts WHERE NOT released)
            AND NOT EXISTS(SELECT 1 FROM studio.candidates WHERE batch_id=b.id)""",
            (batch,UUID(frozen["owner"]),UUID(frozen["draft"]))).fetchall()==[(frozen["sha"],)],
            "缓存卷、领取或批次记录不符")
    assets = {v["i"]:v for v in frozen["versions"] if v["i"]}
    done = {r["index"]:r for r in events[events.index(dispatch[-1]):] if r["event"]=="cached"}
    require(set(assets)==set(done), "存在未封口的原帧缓存")
    for i, asset in assets.items():
        clip = read(folder/f"clip-{i}.json")
        require(clip["index"]==i and clip["source"]["version"]==asset["id"]
                and clip["source"]["sha256"]==asset["sha"]
                and done[i]["count"]==len(clip["frames"]) and done[i]["bytes"]==len(clip["frames"])*3110400,
                "原帧缓存来源或长度不符")
    with lane.take(57):
        retire_cache(volume,scratch,identity,folder,lane.valid,preencode=True)
    obs.tick("cache_recovered",batch=str(batch),files=len(assets),bytes=sum(r["bytes"]for r in done.values()))

def recover_selected(core,volume,scratch,identity,obs,prior,lane,folder,frozen,where):
    """Revoke only scratch references tied to the observed, closed writer tree."""
    from live_io import read,idle
    from barlink_studio.host_checks import require
    lease=prior['lease']
    batch=UUID(frozen['batch'])
    with core.transaction()as (db,_):
        rows=db.execute("""SELECT s.ordinal,z.checksum FROM studio.stages s
            JOIN studio.batches b ON b.id=s.batch_id JOIN studio.snapshots z ON z.draft_id=b.draft_id
            JOIN studio.attempts a ON a.task_id=s.id AND a.version=s.version
            JOIN studio.targets t ON t.batch_id=b.id AND t.ordinal=s.ordinal
            WHERE s.role='render' AND b.id=%s AND b.owner_id=%s AND b.closed IS NULL AND t.registration IS NULL
            AND a.id=%s AND a.instance=%s AND a.version=%s AND s.id=%s AND NOT a.released
            AND NOT EXISTS(SELECT 1 FROM studio.candidates c WHERE c.attempt=a.id AND c.state<>'INVALID')
            AND NOT EXISTS(SELECT 1 FROM studio.attempts other WHERE other.id<>a.id AND NOT other.released)""",
            (batch,UUID(frozen['owner']),UUID(lease['attempt']),UUID(lease['instance']),
                lease['version'],UUID(lease['task']))).fetchall()
    require(len(rows)==1 and rows[0][1]==frozen['sha'],'旧缓存缺少唯一写入归属')
    number=rows[0][0]
    target=folder/f'target-{number:02d}'
    intent=read(target/'render-intent.json')
    require(intent['attempt']['attempt']==lease['attempt'] and
            read(target/'goal.json')==frozen['targets'][number-1],'旧渲染写入身份错误')
    holders=[f for f in folder.glob('target-*/cache-lease.json') if not (f.parent/'cache-return.json').exists()]
    require(holders==[target/'cache-lease.json'],'仍有其他缓存引用')
    assets={v['i']:v for v in frozen['versions'] if v['i']}
    active=read(holders[0])
    for key in active['keys']:
        clip=read(folder/f'clip-{key}.json')
        asset=assets[clip['index']]
        require(clip['file']==key and clip['complete'] and clip['source']['version']==asset['id']
                and clip['source']['sha256']==asset['sha'],'缓存来源不符')
    name=intent['name']
    spec=folder/(name+'.binding')
    if not spec.exists():
        point=read(target/'writing.json')
        cutoff=read(where/'encoding.cutoff')
        require(point['attempt']==lease['attempt'] and point['host']==prior['pid'] and
                point['file']==name and point['epoch']==frozen['epoch'] and
                cutoff['volume']==volume.binding and cutoff['host']==read(where/'ready.json')
                and cutoff['writer']==point and cutoff['stamp']<=prior['observed']
                and prior['forced'] and re.fullmatch('[0-9a-f]{32}',name),'未确认中断流归属')
        with read_pin(scratch/name,False):
            s=plain(scratch/name)
            require(file_id(s)==point['id'] and 0<s.st_size<=256*1024**2,'未确认写入实体')
            note(spec,dict(id=point['id'],size=s.st_size,sha=hashfile(scratch/name)))
    with lane.take(58):
        require((volume.purpose=='test' or volume.authority().cache==scratch)
                and idle(obs.tick) and lane.valid(),'旧写入者未隔离')
        note(obs.control/'revoked-cache.json',dict(lease=active,old=prior['pid'],epoch=str(core.epoch)))
        retire_cache(volume,scratch,identity,folder,lane.valid)
    obs.tick('cache_recovered',batch=str(batch),number=number,attempt=lease['attempt'])




def fenced_operations(core,volume,run,epoch):
    """Called after handler exit under the exclusive host lock, before first inventory."""
    from barlink_studio.delivery import Delivery
    from barlink_studio.host_checks import require,Stopped
    from barlink_studio.transfer import recover_operations
    svc=Delivery(core,volume,UUID(run))
    require(type(epoch) is UUID and core.epoch!=epoch,"旧执行资格未撤销")
    try:
        with core.transaction() as (db,_):
            svc.boundary(db,core.epoch)
            decisions=recover_operations(db,svc.run,epoch,core.epoch)
            pending=db.execute("""SELECT id,lease,worker,generation,entity,epoch FROM studio.disposals
                WHERE run=%s AND state='DELETING' FOR UPDATE""",(svc.run,)).fetchall()
            for key,lease,worker,version,entity,owner in pending:
                require(owner==epoch and type(lease) is UUID and type(worker) is UUID,
                        "旧清理代际或操作已改变")
                reconcile_unlink(db,svc,key,lease,worker,version,epoch,entity)
    except Exception as exc:
        raise Stopped("下载或清理记录与实体、旧代际或凭证不符，停单保全现场") from exc
    # Commit voids and uncertainty under the fence. Never start while uncertainty remains.
    require(not any(v=="UNCERTAIN" for _,v in decisions),"下载传输结果未知，请核对原操作，禁止补发")
    require(not any(v=="WAIT" for _,v in decisions),"原下载确认窗口尚未结束，保持停止")
    return decisions
