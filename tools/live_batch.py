"""Frozen ordered targets on a single lane. Shared facts and scratch are batch scoped."""
from pathlib import Path
from uuid import UUID, uuid4
from barlink_studio.host_checks import require
from barlink_studio.execution import Execution, ExitProof, grant_valid
from barlink_studio.closure import Isolation,finalize,reject_duplicate
from live_sources import DuplicateSource,freeze,clocks
from live_plan import plan_one
from live_picture import make_movie
from cache_plan import InsufficientFrames, demand, FRAME_BYTES
from live_guard import require_returned
from barlink_studio.closure import reject_cache_demand
from live_cleanup import retire_cache
from live_io import note,write,idle,hashfile,sha,read


def view(frozen, target):
    expected = set(target['pool']) | {target['voice']}
    versions = [x for x in frozen['versions'] if x['id'] in expected]
    require(len(versions)==len(expected) and sum(x['i']==0 for x in versions)==1,
            '目标没有唯一旁白或授权素材不齐')
    return dict(frozen,versions=versions,target=target['plan'],**target)


def refuse(core,instance,grant,limits,ticket,log,folder,number,barrier,*,oversize=None):
    """Only a known local refusal with no writer or registered candidate can release the target."""
    task,attempt,bid=map(UUID,(grant['task'],grant['attempt'],grant['batch']))
    version=grant['version']
    proof=uuid4()
    op=uuid4()
    reason='output_denied'
    if oversize is None:
        require(not (folder/'render-intent.json').exists(), '无法确认编码器状态')
    else:
        from live_io import read
        intent=read(folder/'render-intent.json')
        completed=read(folder/'render-video.json')
        require(completed['attempt']==intent['attempt'] and completed['attempt']['attempt']==str(attempt)
                and completed['file']==intent['name'] and completed['obj']==oversize['entity']
                and 0<oversize['limit']<oversize['entity']['size'], '编码失败归属不明')
        reason='encoded_limit'
    require(barrier(), '尚有输出写入者')
    def denied(db,k,a,v,action,value,evidence):
        return ((task,attempt,version,'finish','failed',proof)==(k,a,v,action,value,evidence)
                and grant_valid(db,attempt) and db.execute("""SELECT 1 FROM studio.stages s
                    WHERE s.id=%s AND s.batch_id=%s AND s.ordinal=%s AND s.role='render'
                    AND NOT EXISTS(SELECT 1 FROM studio.candidates c WHERE c.task=s.id)""",
                    (task,bid,number)).fetchone()==(1,))
    note(folder/'refusal.json',dict(attempt=str(attempt),reason=reason,physical=oversize,ordinal=number,
        op=str(op),receipt=str(proof),version=version))
    queue=Execution(core,limits,denied)
    ack=queue.request(instance,'render','finish',dict(request=str(op),result='failed',evidence=str(proof),
        **{k:grant[k] for k in ('task','attempt','lease','version')}))
    require(ack['recorded']=='FAILED' and barrier() and
            queue.retire(bid,ExitProof(attempt,version,True,True,True))=='released','目标隔离失败')
    ticket(None)
    log('target_failed',number=number,attempt=str(attempt),op=str(op),released=True)


def process_batch(delivery,bid,probe,limits,config,lane,ticket,log,engine,base,scratch,clean,*,safety=None,may_begin=None):
    directory=base/bid.hex
    directory.mkdir()
    require(directory.resolve()==directory and not list(scratch.iterdir()),'缓存或证据目录被占用')
    try:
        frozen,records=freeze(delivery,bid,config["approved"],directory,
                              declared=config.get("profile") in ("closed/1","registered-acceptance/1"))
    except DuplicateSource as error:
        # No claim, candidate or writer has been started. A frozen scale run must still stop.
        require(safety is not None and "run_cap" not in config and "pool_pin" not in config,
                "需核对隔离范围或专用测试清单")
        reason, = error.args
        with lane.take(40, cleanup=True):
            proof = safety()
            with delivery.core.transaction() as (db, mode):
                delivery.gate(db, mode, normal=True)
                require(lane.valid() and not lane.stopping.is_set(), "监护已失效或停机中")
                reject_duplicate(db, bid, reason, proof)
                require(lane.valid(), "监护已失效")
        log("batch_released", batch=str(bid), state="FAILED", reason=reason, analysis=0)
        return
    if "run_cap" in config or "pool_pin" in config:
        byid={v['id']:v['sha'] for v in frozen['versions']}
        scope=read(base/(config['group']+'.scope'))
        allowed={s for s,o in config['approved'].items() if o['role']=='VISUAL'}
        voices=[s for s in scope['sources'] if config['approved'][s]['role']=='NARRATION']
        wanted=voices*scope['quantity'] if len(voices)==1 else voices
        require(len(frozen['targets'])==len(wanted)==scope['quantity']
                and [byid[t['voice']] for t in frozen['targets']]==wanted
                and set(byid.values())==set(config['approved']) and len(byid)==len(config['approved'])
                and all({byid[v] for v in t['pool']}==allowed and len(t['pool'])==len(allowed)
                        for t in frozen['targets']),'冻结授权与长批输入不一致')
    log("freeze",batch=str(bid),digest=frozen["sha"],quantity=len(frozen['targets']))
    def pause(number):
        if may_begin is None or may_begin():
            return False
        require(lane.valid(), "失去监护，停止新目标")
        log("target_not_started",batch=str(bid),number=number)
        return True

    if pause(1):
        return
    sources,opened=clocks(delivery,frozen,records,directory,config["tools"],lane,log)
    shared,store={},{}
    stopped = False
    declined = 0
    for target in frozen['targets']:
        require(not lane.stopping.is_set() and lane.valid(),'停机中禁止新领取')
        number=target['number']
        if pause(number):
            stopped = True
            break
        if number>1:
            from barlink_studio.dispatcher import housekeeping
            with lane.take(65):
                housekeeping(delivery,clean)
        selected=view(frozen,target)
        pool={v:sources[v] for v in selected['pool']}
        dest=directory/f'target-{number:02d}'
        dest.mkdir()
        write(dest/'frozen.bin',(directory/'frozen.bin').read_bytes())
        note(dest/'goal.json',target)
        def begin():
            # The lane may have been occupied by another request since the last check.
            if pause(number):
                return False
            log('target',batch=str(bid),number=number,output=target['plan'],voice=target['voice'])
            return True

        if plan_one(delivery,probe,selected,pool,lane,log,ticket,config,(Path(config['asr_work']) if config.get("profile")=="registered-acceptance/1"
                    else scratch.parent/config['slot']),
                    dest,shared,begin=begin) is False:
            stopped = True
            break
        try:
            make_movie(delivery,limits,config,pool,opened,selected,lane,ticket,log,engine,dest,scratch,store)
        except InsufficientFrames as err:
            # The rejection has no render grant and writes no candidate. All
            # earlier target caches must be proven idle before recording it.
            required,cap=err.args
            require(config.get("profile")=="registered-acceptance/1" and
                    config["registration"]["access"]=="registered-staff/1" and safety is not None
                    and not (dest/"render-intent.json").exists() and not (dest/"cache-lease.json").exists()
                    and config["cache_mib"]*2**20//FRAME_BYTES==cap, "预检范围或写入状态未知")
            with lane.take(57,cleanup=True):
                require(hashfile(dest/'selected.json')==read(dest/'analysis.json')['selection']
                        and demand(read(dest/'selected.json')['spans'],
                            {k:len(v.clock.pts) for k,v in pool.items()})==required, "缓存需求已变化")
                if store:
                    for key in store.values():
                        require_returned(directory,read,key)
                    retire_cache(delivery.volume,scratch,config["scratch"],directory,lane.valid)
                    store.clear()
                proof=safety()
                with delivery.core.transaction() as (db,mode):
                    delivery.gate(db,mode,normal=True)
                    require(lane.valid() and not lane.stopping.is_set(), "失去监护")
                    reject_cache_demand(db,bid,number,UUID(target['plan']),required,cap,proof)
                    require(lane.valid(), "失去监护")
                declined += 1
                log("cache_rejected",batch=str(bid),number=number,required=required,capacity=cap,
                    message="本目标所需的原帧缓存超过授权容量，未领取渲染任务")
            continue

        require(hashfile(dest/'cache-lease.json')==hashfile(dest/'cache-return.json'),'缓存引用未归还')
        if (dest/'render-video.json').exists():
            with lane.take(40,cleanup=True):
                require(idle(log) and lane.valid(),'中间流尚未释放')
                video=read(dest/'render-video.json')
                key=video['file']
                require(read(directory/(key+'.binding'))==video['obj'] and key not in store.values()
                        and ((dest/'published.json').is_file() or (dest/'refusal.json').is_file()),
                        '中间流交付或拒绝证据不完整')
                retire_cache(delivery.volume,scratch,config["scratch"],directory,lane.valid,only=key)
                log("intermediate_retired",key=key,number=number,bytes=video['obj']['size'])
    with lane.take(57,cleanup=True):
        idle(log)
        if (directory/'owned.jsonl').exists():
            retire_cache(delivery.volume,scratch,config["scratch"],directory,lane.valid)
        else:
            require((declined==len(frozen["targets"]) or stopped) and not store and not list(scratch.iterdir()) and lane.valid()
                    and not list(directory.glob('clip-*.json')),'无登记但缓存未清')
    if stopped:
        # Final cancellation runs only after listener shutdown and the fenced inventory.
        return
    with delivery.core.transaction() as (db,mode):
        delivery.gate(db,mode)
        state=finalize(db,bid,Isolation(True,True,True,True,lane.valid()))
        require(state in ('COMPLETE','PARTIAL','FAILED'), '批次未安全收口')
    log("batch_released",batch=str(bid),state=state,analysis=len(shared))
