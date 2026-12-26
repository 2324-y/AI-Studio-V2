"""One exclusive, explicitly approved staff window. Never issue a permit or a certificate."""
from contextlib import contextmanager
from pathlib import Path
import ctypes as ct
from ctypes import wintypes as wt
import json, os, secrets, struct, subprocess, sys, time
from live_io import hashfile, read, note
from staff_grant import decisions, protected, verify_report, DECISIONS, STAFF, limits_match
from staff_history import opening_reference
from office_group import routes

# Allow at most 90 seconds to obtain a fresh sample and 60 seconds to dismantle the guard.
SETUP, CLOSE = 90, 60

def settled(base):
    for p in base.glob("office-*.window"):
        charge=p.with_suffix(".charge")
        if not charge.is_file():
            raise RuntimeError("上次办公监护未退出，禁止新开")
        result=read(charge)
        end=p.with_suffix(".end")
        rollback=p.with_suffix(".rollback")
        if not end.is_file() or not rollback.is_file():
            raise RuntimeError("监护关闭或撤场回执缺失")
        activate=read(p)
        withdrawn=read(rollback)
        if (withdrawn.get('window')!=p.stem or withdrawn.get('pin')!=activate['site']
            or activate['permit']!=hashfile(base/'permit.json')
            or result['start']!=activate['start'] or not 0<=result['wall']<=activate['cap']
            or not result['start']<=read(end)['at']<=result['observed']
            or result["active"]!=0 or result["exit"]!=0 or result["peak"]>2048*2**20
            or result["window"]!=hashfile(p) or result["rollback"]!=hashfile(p.with_suffix(".rollback"))
            or read(p.with_suffix(".rollback"))["delta"]!=[]):
            raise RuntimeError("旧窗口或规则未核清")

def charge(wall,start,end,rows):
    # A receipt must belong to this window and is counted only once.
    if wall<0 or end<start or len(rows)>1:raise ValueError("监护时长或运行数异常")
    overlap=0.
    if rows:
        r=rows[0]
        if not (start<=r["start"]<=r["observed"]<=end and r["seconds"]>=0):
            raise ValueError("宿主与监护计时矛盾")
        overlap=min(r["seconds"],r["observed"]-r["start"],wall)
    return dict(seconds=round(wall-overlap,3),wall=round(wall,3),shared=round(overlap,3))

def verify(base, runtime, permit, rules, seconds, spent, stamp):
    settled(base)
    if any((base/k).exists()for k in ("office-stop","withdraw","SEALED")):
        raise RuntimeError("本轮已停用")
    pins=read(runtime/'admin/pins.json')
    assert hashfile(runtime/'admin/pins.json')==os.environ['STUDIO_HANDOFF_SHA256']
    assert permit['access']==STAFF and permit['staff_pins']==pins['staff_pins']
    assert permit['files']['release.json']==pins['release']==hashfile(runtime/'release.json')
    assert permit['production'] is False and permit['K2']=='pending'
    assert rules.host==seconds and rules.closing>=300 and spent+seconds+SETUP+CLOSE+rules.closing<=rules.ceiling
    end=stamp+seconds+SETUP+CLOSE
    assert rules.since<=stamp and end<rules.until
    staff=pins['staff_pins']
    verify_report(base,staff['technical'])
    registration=read(base/'registration.json')
    plan=registration['plan']
    assert plan['release']==pins['release'] and registration['access']==STAFF
    identity=pins['staff_history']
    assert identity['binding']==plan['media']['binding'] and identity['run']==read(base/'fixture.json')['uid']
    opening_reference(base,identity)
    docs=decisions({k:base/(k+'.json') for k in DECISIONS},{k:staff[k] for k in DECISIONS},
                   identity['run'],identity['binding'],pins['release'],staff['site'],stamp,end)
    assert all(doc['change']==permit['change'] for doc in docs.values())
    assert docs['k2_approval']['evidence_sha256']==staff['technical']
    assert limits_match(docs['opening_approval'],permit['staff_limits'])
    site=protected(base/'public/office.json',staff['site'])
    assert site['enabled'] is True and site['session']==base.name==permit['run']
    assert site['change']==permit['change'] and site['access']==STAFF and site['since']<=stamp<end<site['until']
    assert site['peers']==site['approved_peers']==list(routes(site)[1])
    assert hashfile(base/'public/server.crt')==site['cert_file']
    cert=read(base/'public/certificate.json')
    assert cert['before']<=stamp and cert['after']>site['until'] and cert['file_sha']==site['cert_file']
    assert cert['key_match'] is cert['chain_ok'] is cert['server_auth'] is True
    assert cert['ips']==[site['address']] and cert['leaf_der']==site['leaf_der'] and cert['issuer_der']==site['issuer_der']
    key=base/'protected/server.key'
    assert key.resolve(strict=True)==key and key.stat().st_nlink==1
    guard=runtime/'office-monitor.ps1'
    assert hashfile(guard)==read(runtime/'release.json')['files'][guard.name]
    return staff['site'],guard

def bounded_tree():
    # The enclosing Job also counts PowerShell. Inner Jobs keep all existing limits.
    api=ct.WinDLL('kernel32',use_last_error=True)
    api.CreateJobObjectW.restype=wt.HANDLE
    job=wt.HANDLE(api.CreateJobObjectW(None,None))
    data=ct.create_string_buffer(144)
    struct.pack_into('I',data,16,0x2200)
    struct.pack_into('Q',data,120,2048*2**20)
    assert job and api.SetInformationJobObject(job,9,data,144)
    assert api.AssignProcessToJobObject(job,wt.HANDLE(-1))
    def snapshot():
        acct=ct.create_string_buffer(48)
        assert api.QueryInformationJobObject(job,9,data,144,None)
        assert api.QueryInformationJobObject(job,1,acct,48,None)
        return struct.unpack_from('Q',data,136)[0],struct.unpack_from('I',acct,40)[0]-1
    return snapshot

@contextmanager
def window(base,runtime,permit,rules,seconds,spent):
    assert __debug__ and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
    pin,guard=verify(base,runtime,permit,rules,seconds,spent,time.time())
    tree=bounded_tree()
    token='office-'+secrets.token_hex(12)
    evidence=base/(token+'.window')
    earlier=sorted(p.stem for p in base.glob('pg*.cap'))
    assert all((base/(s+'.charge')).is_file() for s in earlier)
    tick=time.monotonic()
    start=time.time()
    note(evidence,dict(site=pin,permit=hashfile(base/'permit.json'),start=start,earlier=earlier,
                       cap=seconds+SETUP+CLOSE))
    process=None
    good=False
    try:
        ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        with evidence.with_suffix('.log').open('xb')as output:
            process=subprocess.Popen([ps,'-NoProfile','-NonInteractive','-File',guard,'-Action8','Guard','-Pin',pin,'-Shift',token],
                stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW)
            while time.monotonic()-tick<SETUP and process.poll() is None:
                feed=base/'public/policy.json'
                if feed.is_file() and read(feed).get('window')==token:
                    break
                time.sleep(.20)
            else:
                raise RuntimeError("未取得本次监护快照")
            assert start<=time.time()<start+SETUP and process.poll() is None
            yield token
            good=True
    finally:
        note(evidence.with_suffix('.end'),dict(at=time.time()))
        code=process.wait(timeout=CLOSE) if process else -1
        peak,active=tree()
        end=time.time()
        wall=time.monotonic()-tick
        rows=[read(p) for p in base.glob('pg*.charge') if p.stem not in earlier]
        result=charge(wall,start,end,rows)
        rollback=evidence.with_suffix('.rollback')
        ok=code==0 and rollback.is_file() and read(rollback).get('window')==token and read(rollback)['pin']==pin and read(rollback)['delta']==[]
        note(evidence.with_suffix('.charge'),dict(result,start=start,observed=end,active=active,
            peak=peak,window=hashfile(evidence),rollback=hashfile(rollback) if ok else None,
            exit=0 if ok and wall<=seconds+SETUP+CLOSE else 1,host_returned=good))
        settled(base)
