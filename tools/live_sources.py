"""Read only owner-bound, committed versions at the head of the queue."""
from pathlib import Path
from contextlib import contextmanager
from uuid import UUID
from fractions import Fraction
import json
import subprocess

from barlink_studio import candidate_qc as qc,frame_clock as fc,video_probe as vp
from barlink_studio.k2_media import decode_source
from barlink_studio.cut_contract import fingerprint,unpack
from barlink_studio.technical import Footage
from barlink_studio.volume import read_pin
from barlink_studio.host_checks import require
from live_io import add, write, note, sha, now, elapsed, hashfile


class DuplicateSource(Exception):
    """Only produced after the entire frozen registration and authorization check."""


def freeze(service, batch, records, directory, *, declared=False):
    with service.core.transaction() as (db, mode):
        service.gate(db,mode,normal=True)
        owner,draft,op,payload,digest,quantity=db.execute("""SELECT b.owner_id,b.draft_id,b.request_id,
            s.payload,s.checksum,b.quantity FROM studio.batches b JOIN studio.snapshots s ON s.draft_id=b.draft_id
            AND s.owner_id=b.owner_id WHERE b.id=%s AND b.quantity BETWEEN 1 AND 20
            AND b.cancel_id IS NULL AND b.closed IS NULL""",(batch,)).fetchone()
        if declared:
            from barlink_studio.admission import declaration, submission_id
            claim = declaration(str(draft), digest)
            bound = submission_id(str(draft), digest, claim)
            require(records is None and db.execute("""SELECT fingerprint FROM studio.batches
                WHERE id=%s AND owner_id=%s AND request_id=%s""",(batch,owner,op)).fetchone()==(bound,),
                "本批原片声明与授权快照不符")
        goals=db.execute("""SELECT ordinal,plan_id,voice,samples,rate,allowed FROM studio.targets
            WHERE batch_id=%s AND state='WAITING' AND pending_boot IS NULL ORDER BY ordinal""",(batch,)).fetchall()
        rows=db.execute("""SELECT u.id,u.expected,u.total,u.role,u.suffix FROM studio.uploads u
            JOIN studio.input_refs r ON r.version=u.id AND r.asset_id=u.asset_id AND r.draft_id=u.draft_id
            WHERE u.draft_id=%s AND u.owner_id=%s AND u.state='VALID' AND u.reserved=0
              AND u.confirmed=u.total AND u.volume_id=%s ORDER BY u.id""",(draft,owner,service.volume.volume_id)).fetchall()
    doc=unpack(payload)
    require(sha(payload)==digest and str(draft)==doc["draft"],"冻结快照不匹配")
    from barlink_studio.cut_bridge import goal_for
    require(len(doc['targets']) == len(goals) == quantity and doc["owner"] == str(owner),"目标分母不符")
    targets=[]
    voices=set()
    allowed=set()
    for no,(ordinal,plan,voice,samples,rate,pool) in enumerate(goals,1):
        goal=goal_for(doc,no,str(voice))
        require(ordinal==no and (samples,rate)==(goal['samples'],goal['rate']) and
                list(map(str,pool))==[a['version'] for a in goal['allowed']],"目标或授权错绑")
        targets.append(dict(number=no,plan=str(plan),voice=str(voice),pool=list(map(str,pool))))
        voices.add(str(voice))
        allowed.update(map(str,pool))
    items={a["version"]:a for a in doc["assets"]}
    require(len(items)==len(rows) and set(items)==voices|allowed and not voices & allowed,"仅允许已核准的原声和原片")
    if declared:
        # This is the account's scoped declaration, not an inferred camera ID.
        records = {h:dict(role=role, size=size, capture=fingerprint([claim,str(uid)]))
                   for uid,h,size,role,_ in rows}
        note(directory/"declaration.json",dict(claim=claim,method="independent-originals/1",
             snapshot=digest,request=str(op),owner=str(owner),batch=str(batch),fingerprint=bound))
    versions=[]
    inputs={}
    for uid,h,size,role,suffix in rows:
        a=items[str(uid)]
        require((a["sha256"],a["size"],a["role"])==(h,size,role)
                and h in records and records[h]["role"]==role and records[h]["size"]==size,"输入版本未登记")
        if role=="NARRATION":
            require(str(uid) in voices,"原声授权不匹配")
            i=0
        else:
            require(role=="VISUAL" and suffix in ("mp4","mov") and records[h]["capture"]
                    and str(uid) in allowed,"原片授权不匹配")
            i=len(inputs)+1
            inputs[i]=dict(sha=h,size=size,suffix=suffix,capture=records[h]["capture"])
        versions.append(dict(i=i,id=str(uid),sha=h,size=size,role=role,suffix=suffix))
    if len({x["sha"] for x in inputs.values()}) != len(inputs):
        raise DuplicateSource("duplicate_visual")
    if len({x["capture"] for x in inputs.values()}) != len(inputs):
        raise DuplicateSource("duplicate_capture")
    f=dict(epoch=str(service.core.epoch),batch=str(batch),owner=str(owner),draft=str(draft),
           request=str(op),targets=targets,sha=digest,doc=doc,versions=versions)
    write(directory/"frozen.bin",bytes(payload))
    note(directory/"frozen.json",f)
    return f,inputs


def clocks(delivery, f, inputs, E, tools_config, lane, observe=None):
    core,vol=delivery.core,delivery.volume
    goals=f["doc"]["targets"]
    snap=(E/'frozen.bin').read_bytes()
    assert sha(snap)==f['sha'] and f['doc']==unpack(snap)
    sources={}
    @contextmanager
    def opened(core,vol,delivery,idx,plan=None):
        reg,=[r for r in f['versions']if r['i']==idx]
        assert idx in inputs and reg['sha']==inputs[idx]['sha'] and reg['size']==inputs[idx]['size']
        ref=next(a for goal in goals for a in goal['allowed'] if a['version']==reg['id'])
        output=plan or next(t['plan'] for t in f['targets'] if reg['id'] in t['pool'])
        def valid():
            with core.transaction() as (db,m):
                delivery.gate(db,m,normal=True)
                row,=db.execute("""SELECT s.payload,s.checksum,u.expected,o.key,o.file_id
                  FROM studio.batches b JOIN studio.snapshots s ON s.draft_id=b.draft_id AND s.owner_id=b.owner_id
                  JOIN studio.targets t ON t.batch_id=b.id JOIN studio.input_refs r ON r.draft_id=b.draft_id
                  JOIN studio.uploads u ON u.id=r.version AND u.asset_id=r.asset_id AND u.owner_id=b.owner_id
                  JOIN studio.objects o ON o.upload_id=u.id AND o.position=-1 AND o.state='VALID' AND o.exited
                    AND o.checksum=u.expected AND o.bytes=u.total
                  WHERE b.id=%s AND b.owner_id=%s AND b.closed IS NULL AND b.cancel_id IS NULL AND t.state='WAITING'
                    AND u.id=ANY(t.allowed) AND u.id=%s AND u.asset_id=%s AND u.role='VISUAL' AND u.state='VALID'
                    AND t.plan_id=%s AND u.volume_id=%s""",(UUID(f['batch']),UUID(f['owner']),UUID(reg['id']),
                    UUID(ref['asset']),UUID(output),vol.volume_id)).fetchall()
                assert row[:3]==(snap,f['sha'],reg['sha'])
                return row[3:]
        key,identity=valid()
        with vol.target(key)as p,read_pin(p,False),vol.read(key,identity):
            assert hashfile(p)==reg['sha']
            yield p,dict(asset=ref['asset'],version=reg['id'],sha256=reg['sha'])
            assert valid()==(key,identity)

    for i in inputs:
        with lane.take(85), opened(core,vol,delivery,i) as (path,asset):
            sources[asset['version']]=measure(path,asset,inputs[i]['capture'],inputs[i]['suffix'],
                                              tools_config,E,i,lane.valid)
            if observe:
                observe("source_measured",index=i)
    return sources,opened


def validate_movie(clock, record, packets, decoded):
    """Restrict direct QuickTime input to fully evidenced, unshifted camera edits."""
    meta=record['meta']
    end=record['stream']['duration_ts']
    require(meta['format']=='hvc1' and meta['cttsVersion']==0 and
            clock.unit==Fraction(1,600) and clock.pts[0]==0 and
            meta['movie'][0]==600 and meta['trackDuration']==end and
            meta['edits']==[[end,0,65536]] and clock.rotation==270 and
            (clock.width,clock.height)==(1920,1080), 'movie_edit')
    if getattr(clock.proof,'interior',False):
        clock.proof.binding(clock)
        return
    table=record['sampleClock']
    require(meta['media']==[600,end] and clock.tail==end and
            len(table)==len(packets)==len(decoded['frames'])==len(clock.pts), 'movie_tail')
    shift=-packets[0]['dts']
    elapsed=0
    for (dts,raw,delta),p in zip(table,packets,strict=True):
        require(dts==elapsed==p['dts']+shift and p['flags'] in ('___','K__') and delta>0
                and raw-(2**32 if raw-dts>=2**31 else 0)==p['pts'], 'movie_packet_clock')
        elapsed+=delta
    require(elapsed==end, 'movie_duration')
    for tick,frame,p in zip(clock.pts,decoded['frames'],sorted(packets,key=lambda p:p['pts']),strict=True):
        require(frame['pts']==p['pts']==tick and frame['pkt_pos']==p['pos']
                and frame['pkt_size']==p['size'] and frame['stream_index']==p['stream_index']==clock.stream,
                'movie_frame_identity')


def measure(path,asset,capture_id,suffix,tools_config,E,idx,alive):
    """Called inside the same pinned read by the live host and offline intake."""
    slot="root"
    t=now()
    ff,fp=[tools_config[name][0] for name in ('ffmpeg','ffprobe')]
    tools=tuple(hashfile(Path(exe)) for exe in (ff,fp))
    require(list(tools)==[tools_config[n][1] for n in ('ffmpeg','ffprobe')], 'tool_identity')
    def quality(luma):
        # Measured full-frame horizontal detail and near-black/white fraction. No tuning.
        mean=sum(luma)//len(luma)
        detail=sum(abs(a-b) for i,(a,b) in enumerate(zip(luma,luma[1:])) if i%36!=35)
        return dict(digest=sha(luma),mean=mean,detail=detail)
    v,d=asset['version'],asset['sha256']
    captured={}
    def capture(version,digest,index):
        assert (version,digest)==(v,d)
        if not captured:
            data=json.loads(qc.run([fp,*vp.packet_args(path)]))
            data['fields']=vp.parse_headers(qc.run([ff,*vp.header_args(path,index)],loud=True),clean_exit=True)
            captured[index]=data
        return captured[index]
    tags=json.loads(qc.run([fp,'-v','error','-protocol_whitelist','file','-format_whitelist','mov','-threads','1','-i',path,
        '-show_entries','format_tags=creation_time,com.apple.quicktime.creationdate,com.apple.quicktime.make,com.apple.quicktime.model:stream_tags=creation_time','-of','json']))
    meta=tags['format'].get('tags',{})
    creation=meta.get('creation_time')
    fields=[meta.get('com.apple.quicktime.'+n) for n in ('creationdate','make','model')]
    camera=all(fields) and creation and any(s.get('tags',{}).get('creation_time')==creation for s in tags.get('streams',[]))
    fact=dict(capture=fingerprint(fields) if camera else None,created=sha(creation.encode()) if creation else None,
        recorded=bool(camera),device=fingerprint(fields[1:]) if camera else None)
    args=fc.probe_interior(path)
    args[args.index('-threads')+1]='4'
    result=subprocess.run([fp,*args],capture_output=True,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW,check=True)
    assert not result.stderr
    payload=result.stdout
    note(E/(slot+'-'+str(idx)+'-time.json'),dict(source=asset,identity=fact,frames=json.loads(payload)))
    why=None
    with path.open('rb') as src:
        try:
            clock=fc.decode_clock(v,d,payload,clean_exit=True)
            clock,record,shape=vp.bind_display(clock,src,capture)
        except (fc.MappingUnknown,vp.DisplayUnknown) as exc:
            why=str(exc)
            clock,record,shape=vp.bind_interior(fc.DisplayClock,v,d,src,capture,payload,clean_exit=True,tools=tools)
    require(clock.aspect==Fraction(9,16), "画幅与目标不符")
    if suffix=="mov":
        validate_movie(clock, record, captured[clock.stream]['packets'], json.loads(payload))
    else:
        require(why is None, "原片时钟未核实")
    info=clock.clock_fields()
    seen=[]
    with decode_source(ff,path,clock,(36,64),len(clock.pts),alive,threads=4) as (_,ident,rows):
        assert ident==d
        for n,pts,image in rows:
            assert n==len(seen) and clock.pts[n]==pts
            seen.append(quality(image[:2304]))
    assert len(seen)==len(clock.pts)
    note(E/(slot+'-'+str(idx)+'-capture.json'),dict(source=asset,identity=fact,clock=info,
        digest=sha(payload),proof=record,shape=shape,frames=seen,interior=why is not None))
    result=Footage(clock,capture_id,tuple(r['digest']for r in seen),tuple(r['detail']for r in seen))
    add(E/(slot+'.steps'),dict(index=idx,count=len(seen),seconds=elapsed(t),mode='interior' if why else 'full',
        camera=bool(camera),creation=bool(creation),why=why,rotation=clock.rotation))
    return result
