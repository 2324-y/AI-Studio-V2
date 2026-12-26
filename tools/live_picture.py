"""Version-bound camera cache and trusted review at the encoder boundary."""
from pathlib import Path
import sys,os,math,re,threading
from contextlib import contextmanager,ExitStack
from uuid import UUID,uuid4
from barlink_studio import k2_media as km, cut_contract as cc, cut_render as cr, k2_trace as kt
from barlink_studio.volume import read_pin,plain,file_id
from barlink_studio.real_frames import Readback,replay
from barlink_studio.real_candidate import clock,reference_for
from live_io import M,now,add,note,sha,hashfile,read,write,idle
from barlink_studio.visual_a import Reading,VisualA
from barlink_studio import caption_layer as cp, candidate_worker as cw, candidate_qc as qc, speech,media_probe as mp
from dataclasses import asdict
from barlink_studio.cut_bridge import verify_voice_target
from barlink_studio.execution import Execution,Limits as QueueLimits,ExitProof,grant_valid
from barlink_studio.candidate_store import Registry,lookup
from barlink_studio.real_candidate import Inspection,binding_fields
from barlink_studio import real_review as rr
from barlink_studio.real_frames import replay
from barlink_studio.closure import finalize,Isolation
from barlink_studio.admission import frame_keys

def engines(base):
    pil=Path(base['pil'])
    assert all((pil/k).parent==pil and hashfile(pil/k)==v for k,v in base['modules'].items())
    assert {p.name for p in pil.iterdir() if p.suffix in ('.py','.pyd','.dll')}==set(base['modules'])
    if str(pil.parent) not in sys.path:sys.path.append(str(pil.parent))
    from PIL import Image, ImageDraw, ImageFont
    assert Path(Image.__file__).parent==pil
    face=Path(base['font']).read_bytes()

    assert sha(face)==base["face"]
    def numerical():
        import base64,csv,hashlib
        sp=Path(sys.executable).parent/'Lib/site-packages'
        pkg=sp/'numpy-2.5.4.dist-info'
        assert hashfile(pkg/'METADATA')=='e2b909d6a37d76c2bc130f528d7fed0c517322bce16dc7846b6a6df30e200403'
        assert hashfile(pkg/'RECORD')=='21aa40b083b5bc00638126be61a51d7d26243173feddc4adfa1d959ff5ef7d0b'
        fixed=set()
        for name,d,l in csv.reader((pkg/'RECORD').read_text().splitlines()):
            if not name.startswith(('numpy/','numpy.libs/')) or not name.endswith(('.py','.dll','.pyd')):continue
            path=sp/name
            assert path.resolve()==path and path.is_relative_to(sp) and path.stat().st_size==int(l)
            assert d=='sha256='+base64.urlsafe_b64encode(bytes.fromhex(hashfile(path))).decode().rstrip('=')
            fixed.add(path)
        assert fixed=={x for folder in ('numpy','numpy.libs')for x in (sp/folder).rglob('*') if x.suffix in ('.py','.pyd','.dll')}
        import importlib.util
        sys.path.remove(str(pil.parent))
        sys.path.append(str(sp))
        assert Path(importlib.util.find_spec('numpy').origin) in fixed
        import numpy as np
        assert np.__version__=='2.5.4' and Path(np.__file__) in fixed

        return np

    return (Image,ImageDraw,ImageFont,face,numerical())


def caption_masks(plan, record, modules, face, digest):
    """Warm actual rendered line tuples, never the unwrapped plan fragments."""
    slots = cp.schedule(plan, record["pages"], record["source"]["rate"])
    layer = cp.Layer(modules, face, digest, slots)
    for lines in dict.fromkeys(layer.slots):
        if lines:
            layer.masks(lines)
    return layer


def make_movie(delivery,capacity,config,sources,opened,frozen_doc,lane,ticket,log,engine,E,root,store):
    core,vol=delivery.core,delivery.volume
    folder=E.parent
    number=frozen_doc['number']
    base=config["bindings"]
    Image,ImageDraw,ImageFont,face,numpy=engine
    voice_ext,=[v['suffix'] for v in frozen_doc['versions'] if v['i']==0]
    tag='render'
    scratch_id=file_id(plain(root,True))
    free=vol.free
    alive=lane.valid
    result=read(E/'analysis.json')
    stage=result['slot']
    assert hashfile(E/'frozen.bin')==result['scope']
    assert all(hashfile(E/f'{stage}-{k}.json')==d for k,d in result['inputs'].items())
    ff,fp=[config['tools'][n][0]for n in ('ffmpeg','ffprobe')]
    scope=read(E/f'{stage}-scope.json')
    size=(1080,1920)
    from live_guard import RenderWindow, bounded, require_returned, same_prefix
    from cache_plan import FRAME_BYTES, demand, fit
    framebytes=FRAME_BYTES
    index={v['i']:next(a for a in scope['pool']if a['version']==v['id']) for v in frozen_doc['versions']if v['i']}
    @contextmanager
    def get(i,a):
        with opened(core,vol,delivery,i,frozen_doc["target"]) as (p,asset):
            assert a==asset
            yield p
    def paths(key):
        assert re.fullmatch('[a-f0-9]{32}',key) and alive()
        assert file_id(plain(root,True))==scratch_id
        return root/key
    def register(p,role):
        ident=file_id(plain(p))
        assert p==paths(p.name)
        add(folder/'owned.jsonl',dict(file=p.name,role=role,id=ident,job=tag,number=number))
        return ident
    def ledger(i):
        record=read(folder/f'clip-{store[i]}.json')
        path=paths(record['file'])
        assert record['index']==i and file_id(plain(path))==record['id'] and path.stat().st_size==len(record['frames'])*framebytes
        return record,path

    def cache_event(action,rec,**extra):
        add(E/'cache-events.jsonl',dict(action=action,number=number,epoch=str(core.epoch),
            volume=str(vol.volume_id),batch=folder.name,key=rec['file'],entity=rec['id'],
            index=rec['index'],version=rec['source']['version'],content=rec['source']['sha256'],
            display=rec['display'],extent=rec['range'],manifest=hashfile(folder/f"clip-{rec['file']}.json"),**extra))
    selected=read(E/'selected.json')
    spans=selected['spans']
    choice=[i for i,a in index.items() if a['version'] in spans]
    assert choice and set(spans)=={index[i]['version'] for i in choice}
    quota=bounded(config.get('cache_mib',6144),6144)*M
    cap=quota//framebytes
    log('cache_limit',number=number,bytes=quota)
    needs={i:spans[index[i]['version']][1]for i in choice}
    log('cache_demand',number=number,required=sum(needs.values()),capacity=cap,streams=len(needs))
    assert demand(spans, {v:len(source.clock.pts) for v,source in sources.items()})==sum(needs.values())
    assert free()>(10240+6144+512)*M
    assert hashfile(E/'selected.json')==result['selection']
    from live_cleanup import retire_cache
    with read_pin(root,True):
        current_sizes={j:len(ledger(j)[0]['frames']) for j in store}
        for j in fit(needs,current_sizes,cap):
            with lane.take(57,cleanup=True):
                require_returned(folder,read,store[j])
                verified,_=ledger(j)
                assert verified['complete'] and verified['file']==store[j]
                why='extend' if current_sizes[j]<needs.get(j,0) else 'quota'
                cache_event('evict_begin',verified,reason=why)
                retire_cache(vol,root,scratch_id,folder,alive,only=store[j])
                cache_event('evicted',verified)
                log('cache_evict',key=store.pop(j),index=j,number=number,bytes=len(verified['frames'])*framebytes)
        for i in choice:
            with lane.take(70):
                assert alive()
                a=index[i];clock=sources[a['version']].clock
                stop=needs[i]
                if i in store:
                    rec,path=ledger(i)
                    assert rec['source']==a and rec['display']==clock.clock_fields()['display']
                    assert rec['decoder']==[hashfile(Path(ff)),4,*size] and rec['complete']
                    if len(rec['frames'])>=stop:
                        cache_event('hit',rec,need=stop)
                        log('cache_hit',index=i,number=number,need=stop,key=path.name)
                        continue
                assert i not in store
                def reserved():
                    return sum(len(ledger(j)[0]['frames'])for j in store)+sum(
                        need for j,need in needs.items() if j not in store)
                room=cap-reserved()
                assert room>=0
                # Don't decode speculative frames when there is no subsequent target.
                ahead=min(250,room) if number<len(frozen_doc['targets']) else 0
                total=min(len(clock.pts),stop+ahead)
                path=paths(uuid4().hex)
                assert sum(plain(p).st_size for p in root.iterdir() if p.is_file())+total*framebytes<=6144*M and total+sum(len(ledger(j)[0]["frames"]) for j in store)<=cap
                entries=[]
                with path.open('xb')as out:
                    fid=register(path,'cache')
                    started=now()
                    def current():return alive() and now()-started<25
                    with get(i,a) as src,km.decode_source(ff,src,clock,size,total,current,threads=4) as (measured,d,rows):
                        assert measured==clock and d==a['sha256']
                        for n,pts,image in rows:
                            assert len(entries)==n and pts==clock.pts[n] and len(image)==framebytes
                            assert out.write(image)==framebytes
                            entries.append([n,pts,sha(image)])
                            if n%120==0:log('frames',index=i,count=n+1)
                        assert len(entries)==total
                    out.flush();os.fsync(out.fileno())
                assert file_id(plain(path))==fid and path.stat().st_size==len(entries)*framebytes
                note(folder/f'clip-{path.name}.json',dict(file=path.name,id=fid,index=i,source=a,display=clock.clock_fields()['display'],
                        decoder=[hashfile(Path(ff)),4,*size],complete=True,range=[0,total],frames=entries))
                fresh=read(folder/f"clip-{path.name}.json")
                cache_event("read",fresh)
                for previous in folder.glob("clip-*.json"):
                    if previous.name==f"clip-{path.name}.json":continue
                    old=read(previous)
                    if old['index']!=i:continue
                    assert old['source']==a and old['display']==clock.clock_fields()['display'] and old['complete']
                    assert old['decoder']==[hashfile(Path(ff)),4,*size]
                    matched=same_prefix(old['frames'],entries)
                    cache_event('reread',fresh,prior=old['file'],prior_entity=old['id'],shared=matched)
                    log('cache_reread',index=i,prior=old['file'],key=path.name,matched=matched,seconds=now()-started)
                store[i]=path.name
                used=sum(ledger(j)[1].stat().st_size for j in store)
                assert used<=quota
                log('cached',index=i,count=len(entries),bytes=path.stat().st_size,resident=used,key=path.name,seconds=now()-started)

    lease=dict(number=number,keys=[store[i]for i in choice],spans=spans)
    note(E/'cache-lease.json',lease)
    with lane.take(90):
        observation=None
        existing=set(threading.enumerate())
        review=read(E/f'{stage}-K1.json')
        inputs=(cc.pack(scope),(E/f'{stage}-menu.json').read_bytes(),cc.pack(review['ref']),(E/f'{stage}-body.json').read_bytes())
        plan=cc.unpack(inputs[3])
        readings=[Reading(v,f.clock.sha256,f.clock.clock_fields()['display'],f.capture,f.rasters,True)for v,f in sources.items()]
        def gate():return VisualA(scope,inputs[1],readings,alive)
        def permit(attempt,version):
            return cr.RenderPermit(scope['context']['batch'],scope['snapshot'],sha(inputs[0]),sha(inputs[3]),cc.fingerprint(review['receipt']),attempt,version)
        def audio():
            v=scope['voice']
            with core.transaction() as (db,mode):
                delivery.gate(db,mode)
                key,fid=db.execute("""SELECT o.key,o.file_id FROM studio.objects o JOIN studio.uploads u ON u.id=o.upload_id
                    JOIN studio.input_refs r ON r.version=u.id AND r.draft_id=u.draft_id
                    WHERE u.id=%s AND u.state='VALID' AND o.position=-1 AND o.state='VALID' AND o.exited
                    AND u.role='NARRATION' AND u.expected=o.checksum AND o.checksum=%s AND u.volume_id=%s""",
                    (UUID(v['version']),v['sha256'],vol.volume_id)).fetchone()
            with vol.target(key)as p,read_pin(p,False),vol.read(key,fid):
                assert hashfile(p)==v['sha256']
                pcm=speech.decode(mp.Probe(config['tools']),p,voice_ext,speech.Source(UUID(v['version']),v['sha256'],v['samples'],v['rate']))[48000]
            assert sha(pcm)==record['pcm48'] and len(pcm)==2*samples
            return pcm
        record=read(E/f'{stage}-transcript.json')
        samples=(scope['voice']['samples']*48000+scope['voice']['rate']-1)//scope['voice']['rate']
        assert record['source']==scope['voice']==plan['audio']['narration'] and 0<plan['frames']<=1800
        assert plan['style']==cc.PROFILE and plan['audio']['reference']=='excluded'
        def bind(p,ident):
            assert file_id(plain(p))==ident
            data=dict(id=ident,sha=hashfile(p),size=p.stat().st_size)
            note(folder/(p.name+'.binding'),data)
            return data
        def prepare():
            p=caption_masks(plan,record,(Image,ImageDraw,ImageFont),face,base["face"])
            r=Readback(Image,ImageFont,face,base['face'],record['pages'],record['source']['rate'],plan['frames'])
            assert p.identity==r.identity and list(p.slots)==r.slots
            facts=cc.unpack(inputs[1])
            assert record['pages']==[{k: c[k] for k in ("text", "start", "end")} for c in facts["cues"]]
            assert cc.fingerprint(review['receipt'])==sha(cc.pack(review['receipt']))
            for text in set(r.slots):
                n=r.slots.index(text)
                raw=bytes([n%253+1])*framebytes
                proposed=p.apply(n,raw,size)
                expected=r.rebuild(n,raw,size)
                if proposed!=expected:
                    log('mismatch',slot=n,offset=next(i for i,(x,y)in enumerate(zip(proposed,expected))if x!=y))
                    raise AssertionError
                add(E/(tag+'.masks'),dict(slot=n,frame=sha(expected)))
            note(E/'layout.json',[dict(text=page['text'],target=cue['target'],lines=list(p.slots[cue['target'][0]]),
                   size=p.sizes[p.slots[cue['target'][0]]])for cue,page in zip(plan['captions'],record['pages'],strict=True)])
            return p,r
        paint,reader=prepare()
        pcm=audio()
        np=numpy
        byversion={a['version']:i for i,a in index.items()}
        @contextmanager
        def source(v,digest,shape,stop):
            i=byversion[v]
            rec,path=ledger(i)
            clock=sources[v].clock
            assert shape==size and rec['display']==clock.clock_fields()['display'] and rec['source']==index[i]
            assert digest==rec['source']['sha256'] and stop<=len(rec['frames'])<=len(clock.pts)
            with read_pin(path,False),path.open('rb') as fh:
                assert file_id(os.fstat(fh.fileno()))==rec['id']
                def observed():
                    for n in range(stop):
                        raw=fh.read(framebytes)
                        k,ts,d=rec['frames'][n]
                        assert n==k and ts==clock.pts[n] and sha(raw)==d
                        yield k,ts,raw
                yield clock,digest,observed()

        def inspect_movie(final,challenge):
            nonlocal observation
            from PIL import ImageChops
            from contextlib import ExitStack
            assert final.name==key.hex and plain(final).st_size==entity['size'] and file_id(plain(final))==entity['id']
            packet_digest=km.stream_identity(fp,final,entity['sha'],len(trace.frames))
            assert packet_digest==vid
            info,decoded,clock=qc.probe(ff,fp,final,bound_clock=True,threads=4)
            assert clock.sha256==entity['sha']
            timing=qc.timing(info,samples)
            log('clock',**timing)
            note(E/(tag+'-probe.json'),info)
            silence=bytes(len(pcm))
            revalidate(config,delivery,scope,mix)
            metrics=qc.measure(np,decoded,output,pcm,mix.bed if mix else silence,mix.fx if mix else silence,[])
            peaks=(qc.true_peak(ff,raw=output),qc.true_peak(ff,final))
            note(E/(tag+'-sound.json'),dict(pcm=sha(decoded),peaks=peaks,metrics=metrics,voice=sha(pcm),**({'opening':mix.stamp()} if mix else {})))
            active=(rr.opening_only(samples,sha(pcm),metrics,peaks,mix,scope,own) if mix else
                    rr.voice_only(samples,sha(pcm),metrics,peaks))
            log('measured',windows=active,lag=metrics['lag'],peaks=peaks)
            results=[]
            reconstructed=[]
            observed=[]
            reads={}
            faults=[]
            def plane(data):return Image.frombytes('L',(1080,2880),data)
            def avg(image,mask=None):
                hist=image.histogram(mask=mask)
                return math.sumprod(hist,range(256))/sum(hist)
            with ExitStack()as pins:
                cache={}
                for i in choice:
                    a=index[i]
                    rec,p=ledger(i)
                    v=a['version']
                    assert rec['source']==a and rec['display']==sources[v].clock.clock_fields()['display']
                    pins.enter_context(read_pin(p,False))
                    f=pins.enter_context(p.open('rb'))
                    assert file_id(os.fstat(f.fileno()))==rec['id']
                    cache[v]=rec,f,sources[v].clock.clock_fields()['ticks']
                def fetch(pick):
                    v=pick.version
                    r,f,ticks=cache[v]
                    k,pts,d=r['frames'][pick.index]
                    assert k==pick.index and pts==sources[v].clock.pts[k]
                    f.seek(k*framebytes)
                    src=f.read(framebytes)
                    assert len(src)==framebytes and sha(src)==d
                    reads[v,k]=(r['source']['sha256'],pts,ticks,d)
                    return src
                with km.decode_source(ff,final,clock,size,len(trace.frames),live,threads=4)as (_,digest,frames):
                    assert digest==entity['sha']
                    for n,ts,out in frames:
                        assert n==len(results) and ts==clock.pts[n]
                        source_frame=replay(trace.frames[n],fetch)
                        ref=reader.rebuild(n,source_frame,size)
                        reconstructed.append(sha(ref))
                        assert reconstructed[-1]==trace.writes[n]
                        observed.append((n,ts,sha(out)))
                        expected,seen=plane(ref),plane(out)
                        diff=ImageChops.difference(expected,seen)
                        y=avg(diff.crop((0,0,1080,1920)))
                        chroma=avg(diff.crop((0,1920,1080,2880)))
                        layer_error=None
                        if reader.slots[n]:
                            band=(0,1320,1080,1560)
                            mask=reader.masks(reader.slots[n])[0][0].point(lambda k:255 if k>=204 else 0)
                            cnt=mask.histogram()[255]
                            assert cnt>0
                            err=avg(diff.crop(band),mask)
                            unpainted=avg(ImageChops.difference(plane(source_frame).crop(band),seen.crop(band)),mask)
                            layer_error=[cnt,err,unpainted]
                            if cnt<10 or err>16 or unpainted<=err:faults.append([n,'caption'])
                        if max(y,chroma)>8:faults.append([n,'image'])
                        results.append([n,ts,y,chroma,layer_error])
                        if n%250==0:log('picture',slot=n)
            assert hashfile(final)==entity['sha'] and live()
            note(E/(tag+'-pictures.json'),dict(entity=entity,video=packet_digest,frames=results,decoded=observed,
                 sha=reconstructed,faults=faults,trace=trace.chain,layer=reader.identity,challenge=challenge))
            frozen=rr.Frozen(entity,vid,sha(pcm),base['face'],proof,mix)
            actual=rr.DecoderFacts(entity.copy(),packet_digest,info,tuple(results),sha(decoded),metrics,peaks)
            detail=Inspection(inputs,own,gate(),frozen,reads,trace,report,actual,tuple(reconstructed),
                              base['face'],tuple(record['pages']),tuple(observed))
            log('frames_verified',max_y=max(t[2]for t in results),max_uv=max(t[3]for t in results),faults=len(faults))
            observation=dict(file=entity['sha'],challenge=challenge,inspection=detail)
            return observation

        def idle_tree():
            assert alive()
            return idle(log)
        starting=idle_tree()
        durations=QueueLimits(1,bounded(config.get('render_lease',75),75),78,80,1,1)
        inst=uuid4()
        q=Execution(core,durations,lambda *a:False)
        request=uuid4()
        log('render_claim_request',op=str(request),instance=str(inst),epoch=str(core.epoch))
        assert not lane.stopping.is_set() and alive()
        requested=now()
        grant=q.request(inst,'render','claim',dict(request=str(request)))
        window=RenderWindow(grant,requested,alive,clock=now)
        assert grant['batch']==scope['context']['batch']
        bid=UUID(grant['batch'])
        log('render_granted',task=grant['task'],attempt=grant['attempt'],version=grant['version'],lease_sha256=sha(grant['lease'].encode()),until=grant['until'])
        ticket(grant,inst)
        used_before=verify_voice_target(core,inst,grant,scope,inputs[1])
        assert set(map(tuple,selected['occupied']))==used_before
        if config.get("deny_output")==number:
            from live_batch import refuse
            refuse(core,inst,grant,durations,ticket,log,E,number,idle_tree)
            note(E/'cache-return.json',lease)
            return
        own=permit(grant['attempt'],grant['version'])
        last=0
        def live(*args):
            nonlocal last
            if not window.valid():return False
            if now()-last>.55:
                with core.transaction()as(db,mode):
                    delivery.gate(db,mode)
                    assert grant_valid(db,UUID(own.attempt))
                last=now()
            return True
        def current(a):return a==own and live()
        assert cr.prepare(*inputs,own,current,visual=gate())
        from live_fx import stems,revalidate
        mix=stems(config,delivery,E,scope,record,pcm,own,current,result)
        output=mix.output if mix else pcm
        log('live_k1',pages=len(record['pages']),binding=reader.identity)
        def rebuild(n,image,shape):return reader.rebuild(n,image,shape)
        path=paths(uuid4().hex)
        assert not path.exists() and free()>(10240+512)*M
        note(E/(tag+'-intent.json'),dict(name=path.name,attempt=asdict(own),layer=paint.identity))
        tracked=[]
        def capture():
            if not tracked and path.exists():tracked.append(register(path,'intermediate'))
        def render(pipe):
            lane=kt.Feed(inputs,own,current,size,source,pipe,overlay=reader.identity,rebuild=rebuild,occupied=used_before,visual=gate())
            def proposed(n,raw):
                capture()
                if n%50==0:log('emit',slot=n,number=number)
                if n==40 and config.get("pause_encoder")==number and tracked:
                    # Isolated exercise barrier. Only a timeout or the observed process exit is allowed.
                    note(E/'writing.json',dict(number=number,file=path.name,id=tracked[0],frames=n,
                         attempt=grant['attempt'],epoch=str(core.epoch),host=os.getpid()))
                    limit=now()+15
                    while now()<limit and live():threading.Event().wait(.08)
                    raise RuntimeError("exercise_timeout")
                written=lane.emit(n,paint.apply(n,raw,size))
                window.progress(lane,plan['frames'],core,inst,durations,log)
                return written
            cr.stream(*inputs,own,current,lane.open_range,proposed,size,visual=gate())
            return lane.finish()
        def anchor(stage, files=()):
            # Snapshot boundaries are comparable to transaction IDs, not to wall clocks.
            with core.transaction() as (db,mode):
                delivery.gate(db,mode)
                snap=db.execute("SELECT pg_current_snapshot()::text").fetchone()[0]
            add(E/'ranges.jsonl',dict(stage=stage,snapshot=snap,epoch=str(core.epoch),
                batch=str(bid),attempt=grant['attempt'],task=grant['task'],version=grant['version'],
                scope=own.plan_digest,records={p.name:[p.stat().st_size,hashfile(p)]for p in files}))
        anchor('encode_open')
        with read_pin(root,True):
            try:trace,proof,report=km.encode_video(ff,path,size,render)
            finally:
                capture()
                if tracked:obj=bind(path,tracked[0])
            assert len(trace.frames)==plan['frames'] and proof==sha(report)
            used=kt.reviewed_claims(inputs,own,current,size,reader.identity,trace,occupied=used_before,visual=gate())
            note(E/(tag+'-execution.json'),trace.evidence())
            write(E/(tag+'-ingress.txt'),report)
            vid=km.stream_identity(fp,path,obj['sha'],plan['frames'])
            note(E/(tag+'-video.json'),dict(file=path.name,obj=obj,attempt=asdict(own),ingress=proof,layer=reader.identity,trace=trace.chain,video=vid,claims=used))
            anchor('encode_closed',[E/(tag+s) for s in ('-execution.json','-ingress.txt','-video.json')])
            log('video',size=obj['size'],slots=len(trace.frames),continuous=len(used))

        assert frame_keys(frozen_doc['doc'],number,used).isdisjoint(used_before)
        cap_bytes=bounded(config.get("video_limits",{}).get(str(number),256*M),256*M)
        if obj["size"]>cap_bytes:
            from live_batch import refuse
            assert window.valid() and idle_tree()>starting
            with read_pin(path,False):
                assert file_id(plain(path))==obj['id'] and hashfile(path)==obj['sha']
            refuse(core,inst,grant,durations,ticket,log,E,number,idle_tree,
                   oversize=dict(entity=obj,limit=cap_bytes))
            note(E/'cache-return.json',lease)
            return
        reference=reference_for(inputs,used,sha(pcm),base['face'],vid,trace.chain,mix)
        spec=dict(binding_fields(reference,own.k1_digest),ceiling=256*M)
        note(E/(tag+'-reference.json'),dict(reference=reference,spec=spec))
        registry=Registry(core,vol,capacity,durations,inst,grant,spec,reference,inspect_movie)
        key=registry.reserve()
        log('reserved',key=key.hex,bytes=spec['ceiling'])
        def bind_direct_writer(k,identity):
            vol.start_file(k,identity,dict(kind="render",attempt=grant["attempt"],task=grant["task"],
                generation=grant["version"],epoch=str(core.epoch),owner=spec["owner"],target=spec["target"],
                batch=str(bid),instance=str(inst),ceiling=spec["ceiling"]))
        entity=cw.encode(ff,path,obj['sha'],vol.root,vol.root_id,key,output,samples,spec['ceiling'],live,
                         opened=bind_direct_writer if vol.purpose=="media" else None,
                         closed=vol.confirm_writer if vol.purpose=="media" else None)
        vol.register_file(key,entity['id'],entity['size'],entity['sha'])
        written=idle_tree()
        assert written>starting
        expiry=registry.written(key,entity)
        log('written',entity=entity,key=key.hex,expiry=expiry.isoformat())
        from live_capture import observe_candidate
        boundary=dict(namespace=str(vol.volume_id),owner=spec['owner'], batch=str(bid), target=spec['target'],
                      epoch=str(core.epoch), candidate=str(key), instance=str(inst),
                      task=grant['task'], attempt=grant['attempt'], execution=grant['version'],
                      lease_sha256=sha(str(grant['lease']).encode('ascii')),
                      plan=own.plan_digest, snapshot=own.snapshot, trace=trace.chain,
                      ingress=proof, format='yuv420p', extent=[1080,1920],
                      linesizes=[1080,540,540], time_base=[1,30], frames=len(trace.writes))
        with vol.target(key) as subject, observe_candidate(
                subject,entity,E/(tag+'-continuity.jsonl'),boundary) as measure:
            anchor('review_open')
            receipt=registry.review(key)
            owner,target=UUID(spec['owner']),UUID(spec['target'])
            item=lookup(core,owner,bid,target)
            assert item['state']=='VALID' and item['proof']['isolated_k2']=='PASS' and item['proof']['production'] is False
            note(E/(tag+'-review.json'),dict(candidate=key.hex,entity=entity,receipt=str(receipt),proof=item['proof'],expiry=expiry.isoformat()))
            anchor('review_closed',sorted(E.glob(tag+'-*.json')))
            measure('qc_returned', receipt=str(receipt), qc=item['proof']['qc'],
                    report=item['proof']['report'], checker=item['proof']['checker'])
            log('reviewed',candidate=key.hex,receipt=str(receipt))
            queue=Execution(core,durations,registry.verify)
            op=uuid4()
            measure('finish_call',request=str(op))
            log('finish_request',op=str(op),attempt=grant['attempt'])
            ack=queue.request(inst,'render','finish',dict(request=str(op),result='ok',evidence=str(receipt),
                   **{k:grant[k]for k in ('task','attempt','lease','version')}))
            assert ack['recorded']=='DONE'
            stopped=idle_tree()
            with vol.target(key)as p,read_pin(p,False):
                assert file_id(plain(p))==entity['id'] and hashfile(p)==entity['sha']
            proof_exit=ExitProof(UUID(grant['attempt']),grant['version'],stopped>written,written>starting,
                                not any(t.is_alive() and t not in existing for t in threading.enumerate() if t.name!='studio-client') and alive())
            assert proof_exit.proven()
            assert queue.retire(bid,proof_exit)=='released'
            measure('render_released',attempt=grant['attempt'],execution=grant['version'])
            ticket(None)
            note(E/'cache-return.json',lease)
            publish=uuid4()
            log('released',op=str(publish),attempt=grant['attempt'])
            revalidate(config,delivery,scope,mix)
            anchor('publication_open')
            measure('publish_call',request=str(publish),receipt=str(receipt))
            result=delivery.publish(owner,bid,target,grant['version'],receipt,publish,reference,observation,inputs[3],cc.pack(review['receipt']))
            assert result==key
            measure('publish_returned',request=str(publish),candidate=str(result))
            # A separate transaction observes the committed publication while
            # the continuous file handle is still open. It never grants rights.
            with core.transaction() as (db,m):
                delivery.gate(db,m)
                row=db.execute("""SELECT xmin::text,id,request,target,generation,entity,generated,expiry
                      FROM studio.publications WHERE run=%s AND request=%s""",
                      (delivery.run,publish)).fetchone()
            if row:
                anchor('publication_visible')
                measure('visible_commit',insert_xid=row[0],candidate=str(row[1]),
                        request=str(row[2]),target=str(row[3]),execution=row[4],
                        entity=row[5],generated=row[6].isoformat(),expiry=row[7].isoformat())
            else:
                measure('missing_commit',request=str(publish))
        with core.transaction()as (db,m):
            delivery.gate(db,m)
            assert not db.execute("SELECT 1 FROM studio.attempts WHERE NOT released").fetchone()
            assert db.execute("SELECT entity,expiry FROM studio.publications WHERE id=%s AND run=%s",(key,delivery.run)).fetchone()==(entity,expiry)
            state=finalize(db,bid,Isolation(proof_exit.tree,proof_exit.writer,proof_exit.released,result==key,alive()))
            assert state in ('work_pending','COMPLETE','PARTIAL')
        note(E/'published.json',dict(slot=tag,number=number,id=str(key),run=str(delivery.run),epoch=str(core.epoch),batch=str(bid),
            entity=entity,owner=str(owner),target=str(target),expiry=expiry.isoformat(),request=str(publish),state=state))
        log('complete',id=key.hex,state=state)

