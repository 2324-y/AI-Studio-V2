"""Same database only. Reconciliation records are gathered before sealing a new handoff."""
from pathlib import Path
import json
from barlink_studio.host_checks import require
from manual_limits import compare_boundary
from live_io import hashfile,read
from office_group import pin

def opening_reference(base,authority):
    expected=authority['opening_inventory']
    prior=base/'opening.json'
    require(prior.resolve(strict=True)==prior and prior.stat().st_nlink==1 and
            pin(expected) and hashfile(prior)==expected,"缺少管理员固定的原库停机资料")
    initial=read(prior)
    require(initial['binding']==authority['binding'] and initial['instance']==authority['instance']
        and initial['run']==authority['run'] and initial['media']==authority['media']
        and initial['approved'] is True and initial['reference']['facts']['frontier']>0
        and initial['own_id']==hashfile(base/'own-id') and initial['fixture']==hashfile(base/'fixture.json'),
        "原实例、卷或冷核账基线不符")
    return prior,initial


def closed_reference(base,slot,authority,current,events,mode):
    prior,initial=opening_reference(base,authority)
    earlier=[p for p in base.glob('pg*.grant') if p.stem!=slot]
    if earlier:
        finished=[]
        for path in earlier:
            receipt=path.with_suffix('.receipt')
            grant=read(path)
            require(receipt.is_file() and path.with_suffix('.closed').is_file()
                and path.with_suffix('.charge').is_file() and grant['slot']==path.stem
                and grant['run']==initial['run'] and grant['instance']==initial['instance']
                and grant['binding']==initial['binding'] and grant['access']=='registered-staff/1',
                "旧作业未取得退出见证，需手动恢复")
            r=read(receipt)
            require(r['closed'] and not r['active'] and not r['forced']
                    and r['run']==initial['run'] and r['instance']==initial['instance']
                    and r['volume']==initial['binding'] and r['observed']>=r['opened'],
                    "旧宿主或作业树未释放")
            finished.append((r['observed'],r['code'],path))
        finished.sort()
        require(all(a[0]<b[0] for a,b in zip(finished,finished[1:])),"代际退出次序不确定")
        _,code,last=finished[-1]
        require(bool(code)==(mode=='recover'),"必须区分正常停启与异常恢复")
        prior=last.with_suffix('.exit')
        require(prior.resolve(strict=True)==prior and prior.stat().st_nlink==1,"尚未取得原库最终对账")
        previous=read(prior)
    else:
        require(mode=='start',"开启新一代之前必须完成上代恢复对账")
        previous=initial['reference']
    compare_boundary(previous,current)
    frontier=initial['reference']['facts']['frontier']
    import hashlib
    digest=hashlib.sha256()
    last=0
    with events.open('rb') as fp:
        for raw in fp:
            require(raw.endswith(b'\n'),"事务见证不完整")
            seq=json.loads(raw)['seq']
            require(type(seq)is int and seq>last,"事务见证重复或逆序")
            if seq<=frontier:digest.update(raw)
            last=seq
    require(last==current['facts']['frontier'] and last>=frontier and
            digest.hexdigest()==initial['witness_sha256'],"原库事务见证不符")
    return dict(reference=hashfile(prior),frontier=last,from_seq=frontier)
