"""Core-side analysis channel. Engines receive raw mono samples and no database configuration."""
import os,sys,json,re
from uuid import UUID,uuid4
from barlink_studio import cut_contract as cc
from barlink_studio.cut_contract import pack
from barlink_studio.cut_bridge import IsolatedAnalysis, occupied_before, check_contributions
from barlink_studio.cut_review import consume
from barlink_studio.execution import Execution, Limits as Plan, ExitProof
from barlink_studio.visual_a import VisualA
from barlink_studio.finecut import compile_cut
from barlink_studio.technical import prepare_menu
from barlink_studio.process_tree import run
from barlink_studio.volume import read_pin
from barlink_studio.speech import Source,decode,Analysis
from live_io import note,read,sha,hashfile,write,add,TOOLS

def build(E,scope,transcript,inputs,current,slot,used=frozenset()):
    raw,readings=prepare_menu(scope,transcript,inputs,occupied=used)
    write(E/(slot+'-menu.json'),raw)
    gate=VisualA(scope,raw,readings,current)
    ref,body=compile_cut(scope,raw,visual=gate)
    write(E/(slot+'-body.json'),body)
    plan=cc.unpack(body)
    assert plan['k1']=='pending',plan['unresolved']
    other=VisualA(scope,raw,readings,current)
    receipt,timeline=consume(scope,raw,ref,body,visual=other)
    check_contributions(scope,timeline,used)
    ranges={}
    for frame in timeline:
        for v,n in frame:
            lo,hi=ranges.get(v,(n,n+1))
            ranges[v]=(min(lo,n),max(hi,n+1))
    note(E/'selected.json',dict(spans=ranges,occupied=[list(k) for k in sorted(used)]))
    assert set(receipt['pairs'])<=set(gate.log)
    assert not receipt['production'] and receipt['k2']=='pending' and len(timeline)==plan['frames']
    note(E/(slot+'-K1.json'),dict(receipt=receipt,ref=ref,risks=[dict(d.receipt(),ranges=other.ranges[k]) for k,d in other.log.items()]))
    add(E/(slot+'.steps'),dict(event='K1',shots=len(plan['shots']),sources=len({s['version'] for s in plan['shots']}),
        frames=len(timeline),pages=len(plan['captions']),pairs=len(receipt['pairs']),rechecked=len(other.log),
        status=receipt['status'],K2='pending',production=False))
    return raw,ref,body,other


def plan_one(delivery,probe,fixed,sources,lane,mark,ticket,config,scratch,E,cache,*,begin=None):
    """A completed analysis belongs to a voice version in this frozen batch, never to a filename."""
    core,vol=delivery.core,delivery.volume
    slot="analysis"
    status=dict(idle=True)
    report={}
    voice_ext,=[v['suffix'] for v in fixed['versions'] if v['i']==0]
    target=fixed['target']
    voice=fixed['voice']
    def used_now(scope):
        context=scope['context']
        assert context['output']==target and context['plan']==target
        with core.transaction()as (db,mode):
            delivery.gate(db,mode,normal=True)
            assert db.execute("""SELECT 1 FROM studio.targets WHERE batch_id=%s AND plan_id=%s AND
                ordinal=%s AND voice=%s AND state='WAITING' AND pending_boot IS NULL""",
                (UUID(fixed['batch']),UUID(target),fixed['number'],UUID(voice))).fetchone()
            return occupied_before(db,fixed['doc'],context)
    def seal(scope):
        extra={}
        if "listening" in config:
            from live_fx import freeze
            freeze(config,delivery,scope,read(E/f'{slot}-transcript.json'),E)
            extra["opening"]=cc.fingerprint(read(E/'opening.json'))
            mark("opening_choice",target=target,mode=read(E/'opening.json')["mode"],pin=extra["opening"])
        note(E/'analysis.json',dict(slot=slot,selection=hashfile(E/'selected.json'),**extra,inputs={k:hashfile(E/f'{slot}-{k}.json')for k in ['body','menu','scope','K1','transcript','recognition']},scope=scope['snapshot']))
    def emit(key,obj):
        note(E/(slot+'-'+key+'.json'),obj)

    def analyze(core,vol,probe,scope,channel,versions):
        v=scope['voice']
        source=Source(UUID(v['version']),v['sha256'],v['samples'],v['rate'])
        with core.transaction()as (db,mode):
            core.gate(db,mode)
            key,fid=db.execute("""SELECT key,file_id FROM studio.objects WHERE upload_id=%s AND position=-1
                AND state='VALID' AND exited AND checksum=%s""",(source.version,source.sha256)).fetchone()
        with vol.target(key)as path,read_pin(path,False),vol.read(key,fid):
            audio=decode(probe,path,voice_ext,source)
        mark('sample_clocks',original=source.samples,rate=source.rate,output=len(audio[48000])//2,asr=len(audio[16000])//2)
        def infer(pcm):
            env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','SYSTEMDRIVE','USERPROFILE','PROCESSOR_ARCHITECTURE','OMP_NUM_THREADS','MKL_NUM_THREADS','OPENBLAS_NUM_THREADS','CUDA_VISIBLE_DEVICES','CUDA_CACHE_DISABLE','HF_HUB_OFFLINE','NUMEXPR_NUM_THREADS')}
            env.update(HF_HOME=str(scratch/'hf'),TRANSFORMERS_OFFLINE='1',TOKENIZERS_PARALLELISM='false',KMP_DUPLICATE_LIB_OK='FALSE')
            status['idle']=False
            seconds=26
            exit_info,stdout,stderr=run([sys.executable,'-I','-B','-S','-X','utf8',str(TOOLS/'speech_cpu.py'),config['resources'],str(scratch.stat().st_ino),
                *([config['model_pin'],config['profile']] if config.get('profile')=='registered-acceptance/1'
                   else [config['model_pin']] if config.get('profile')=='closed/1' else [])],
                pcm,env,cwd=scratch,seconds=seconds,memory_mib=1430)
            status['idle']=exit_info.active==0 and exit_info.processes>0
            note(E/(slot+'-tree.json'),vars(exit_info))
            mark('asr_tree',**vars(exit_info),stderr=len(stderr))
            if not exit_info.clean():
                detail=stderr.decode('utf8','replace')
                mark('engine_failed',lines=re.findall(r'File "[^"]*?([a-zA-Z_0-9]+\.py)", line (\d+)',detail)[-7:],
                    types=re.findall(r'^([a-zA-Z]+(?:Error|Exception)):',detail,re.M)[-2:])
                raise RuntimeError('asr_child')
            result=json.loads(stdout)
            assert result['pcm']==sha(pcm) and not result['net'] and result['device']=='cpu'
            emit('recognition',result)
            return result['language'],result['confidence'],result['rows']
        assert channel.scope()==scope
        cache=Analysis()
        model_id=hashfile(TOOLS/'speech_cpu.py')
        result=cache.once(source,model_id,audio[16000],infer)
        assert cache.once(source,model_id,audio[16000],None) is result
        pages=result.pages()
        assert channel.scope()==scope
        emit("transcript",dict(source=v,model=model_id,language=result.language,confidence=result.confidence,
              pcm16=result.pcm16,pcm48=sha(audio[48000]),pages=pages))
        mark('transcript',words=len(result.words),pages=len(pages),language=result.language,reuse=True)
        current=lane.valid
        assert channel.scope()==scope
        report['transcript']=result
        raw,ref,body,visual=build(E,scope,result,sources,current,slot,used_now(scope))
        channel.prepare(raw,visual=visual)
        evidence=channel.receive(pack(ref),body)
        grant=channel.grant
        queue=Execution(core,Plan(1,60,65,75,1,1),channel.verify)
        command=uuid4()
        mark('analysis_return',op=str(command),proof=str(evidence),attempt=grant['attempt'])
        outcome=queue.request(channel.instance,'analysis','finish',dict(request=str(command),result='ok',
            evidence=evidence,**{k:grant[k] for k in ('task','attempt','lease','version')}))
        assert outcome['recorded']=='DONE'
        mark('analysis_ack',verified=True)
        return queue
    def active_analysis():
        from barlink_studio.music_bridge import MusicExecution
        assert hashfile(E/'frozen.bin')==fixed['sha']
        versions={r['i']:r['id']for r in fixed['versions']}
        instance=uuid4()
        queue=Execution(core,Plan(1,60,65,75,1,1),lambda *x:False)
        op=uuid4()
        mark('claim_request',op=str(op),role='analysis',instance=str(instance))
        grant=queue.request(instance,'analysis','claim',dict(request=str(op)))
        assert grant['batch']==fixed['batch']
        ticket(grant,instance)
        channel=IsolatedAnalysis(core,instance,grant)
        scope=channel.scope()
        assert scope['snapshot']==fixed['sha'] and scope['voice']['version']==versions[0]
        assert len(scope['pool'])==len(sources) and scope['context']['output']==fixed['target']
        emit('scope',scope)
        mark('analysis_claim',authorized=len(scope['pool']),lease_sha256=sha(grant['lease'].encode()),
            task=grant['task'],attempt=grant['attempt'],version=grant['version'])
        queue=analyze(core,vol,probe,scope,channel,versions)
        observed=read(E/(slot+'-tree.json'))
        assert not observed['active'] and not observed['code'] and not observed['forced'] and observed['processes']>0
        assert status['idle'] and all((E/f'{slot}-{name}.json').is_file() for name in ['transcript','recognition','K1','body','menu'])
        bid=UUID(grant['batch'])
        proof=ExitProof(UUID(grant['attempt']),grant['version'],status['idle'],not observed['active'],observed['code']==0)
        assert queue.retire(bid,proof)=='released'
        ticket(None)
        mark('analysis_released',attempt=grant['attempt'],version=grant['version'])
        with core.transaction()as (db,m):
            delivery.gate(db,m)
            task,=db.execute("SELECT id FROM studio.stages WHERE batch_id=%s AND role='music' AND voice=%s",(bid,UUID(versions[0]))).fetchone()
            assert not db.execute("SELECT 1 FROM studio.attempts WHERE NOT released").fetchone()
            assert not any(x['role']=='BGM'for x in fixed['doc']['assets'])
        music=MusicExecution(core,Plan(1,60,65,75,1,1),{task:'none'},fixed['sha'],None,vol.binding,None,None)
        route=music.route(task)
        assert route==dict(generate=False,style='none')
        mark('music',route=route,task=str(task))
        seal(scope)
        cache[voice]=(scope,report['transcript'],E,hashfile(E/'analysis.json'))

    with lane.take(65):
        if begin is not None and not begin():
            return False
        if voice not in cache:
            active_analysis()
            return
        original,transcript,base,pin=cache[voice]
        assert hashfile(base/'analysis.json')==pin and original['snapshot']==fixed['sha']==hashfile(E/'frozen.bin')
        assert original['voice']['version']==voice and original['context']['batch']==fixed['batch']
        assert [p['version']for p in original['pool']]==fixed['pool']
        scope=dict(original,context=dict(original['context'],output=target,plan=target))
        emit('scope',scope)
        for k in ('transcript','recognition'):
            raw=(base/f'{slot}-{k}.json').read_bytes()
            assert sha(raw)==read(base/'analysis.json')['inputs'][k]
            write(E/f'{slot}-{k}.json',raw)
        mark('analysis_reuse',voice=voice,output=target,analysis=pin)
        build(E,scope,transcript,sources,lane.valid,slot,used_now(scope))
        seal(scope)
